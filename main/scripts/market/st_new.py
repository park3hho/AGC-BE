"""11번가 신규 등록 (2026-12-15) — 쿠팡 판매 이력 있는 검증 상품만.

기본은 드라이런: XML 을 만들어 /private/market/st_dry/ 에 저장하고 점검 결과만 출력한다.
실제 등록은 --send 를 줄 때만. 사용자 확정(판매가·반품/교환비·등록 승인) 전에는 쓰지 않는다.

elevenst_listing.preview 의 가격(가정 산식)·옵션·사진·상세 이미지·주소를 쓰고, XML 은 11번가 공식 명세
(openapi.11st.co.kr 상품등록/신규상품등록, 2026-12-15 확인)에 맞춰 여기서 다시 만든다.
- 필수 추가: forAbrdBuyClf(02 해외판매대행) · rmaterialTypCd · suplDtyfrPrdClfCd · dlvClf(02 업체배송) · asDetail · rtngExchDetail
  · ProductNotification(가공식품 891031, 값은 쿠팡 라이브 상품의 고시정보 그대로)
- 옵션: 싱글옵션(optSelectYn · colTitle · ProductOption[useYn, colOptPrice, colValue0, colCount, colSellerStockCd]).
  옵션값 30자 · 특수문자 제한, 옵션가 기본가의 -50%~+100%.
- 사진: prdImage01~04 (05 없음). 검색 태그(ProductTag)는 로드샵·아울렛 셀러 전용이라 넣지 않는다.
- 카테고리: 과자·케이크·파이·라탸오 → 스낵/쿠키, 젤리 → 캔디/초콜릿/젤리 (preview 오분류 보정, 차파이는 음료).
- 배송: 무료, 제주/도서산간 제외(쿠팡 remoteAreaDeliverable=N 과 같게).

사용: PYTHONPATH=/app python scripts/market/st_new.py [pid ...] [--send]
"""
import asyncio, json, os, re, sys
from pathlib import Path
from xml.sax.saxutils import escape

from tortoise import Tortoise
from database import TORTOISE_ORM
from models.order.order import MarketOrder
from models.product.listing import MarketListing
from services.product import elevenst_listing as el
from services.product.listing_service import COUPANG_PRODUCTS_PATH, _ok
from services.order.market_clients import _coupang_get

OUT = Path("/private/market/st_dry")
HANJA = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
NOTI_TYPE = "891031"   # 가공식품
NOTI = [("176317774", "제품명"), ("23757000", "식품의 유형"), ("176400445", "생산자 및 소재지"),
        ("176398001", "제조연월일"), ("42155152", "포장단위별"), ("23757245", "원재료명"), ("23757095", "영양성분"),
        ("23757260", "유전자변형"), ("176312674", "소비자안전"), ("42154823", "수입식품"), ("23756754", "전화번호")]
AS_DETAIL = "해외구매대행 상품으로 국내 제조사 A/S 대상이 아닙니다. 상품 이상은 11번가 상품 Q&A로 남겨 주세요."
RTN_DETAIL = ("해외구매대행 상품으로 중국 현지에서 구매 후 해운으로 배송됩니다. "
              "단순 변심 반품은 수령 후 7일 이내 가능하며 반품 배송비 {rtn:,}원(교환 왕복 {exch:,}원)이 부과됩니다. "
              "상품 하자·오배송은 판매자가 배송비를 부담합니다. 반품 전 11번가 상품 Q&A로 먼저 문의해 주세요.")


def x(tag, v):
    return f"<{tag}>{escape(str(v))}</{tag}>"


def cdata(tag, v):
    return f"<{tag}><![CDATA[{v}]]></{tag}>"


def strip_cn(s):
    s = re.sub(r"\(([^)]*)\)", lambda m: "" if HANJA.search(m.group(1)) and not re.search(r"[가-힣]", m.group(1)) else m.group(0), s or "")
    return re.sub(r"\s+", " ", HANJA.sub("", s)).replace("()", "").strip()


def euckr(s):
    """EUC-KR 로 못 쓰는 글자(간체 한자 등) 빼기 — 11번가 API 는 EUC-KR 만 받는다."""
    out = "".join(ch for ch in (s or "") if _enc_ok(ch))
    return re.sub(r"\(\s*[,/·\s]*\)", "", re.sub(r"[ \t]+", " ", out)).strip(" ·,/")


def _enc_ok(ch):
    try:
        ch.encode("euc-kr"); return not HANJA.search(ch)
    except UnicodeEncodeError:
        return False


def fix_category(name, cur):
    if re.search(r"젤리|구미|사탕|캔디|초콜릿", name):
        return el.CATEGORIES["candy"][0]
    if re.search(r"과자|케이크|(?<!차)파이|라탸오|칩|쿠키|크래커|스낵|비스킷|감자튀김", name):
        return el.CATEGORIES["snack"][0]
    return cur


def opt_value(name):
    v = strip_cn(name)
    v = re.sub(r"\s*\([^)]*(상자|묶음).*$", "", v)          # 상자 크기 · 묶음 안내 빼기
    v = re.sub(r"[\[\]&#;\"%<>†|]", "", v).strip()
    if len(v) > 30:
        a, _, b = v.partition(" / ")
        v = (a[:18] + " / " + b)[:30] if b else v[:30]
    return v.strip()


async def coupang_info(pid):
    brand, notices = None, {}
    for l in await MarketListing.filter(product_id=pid, platform="coupang", deleted_at=None):
        try:
            d = _ok(await _coupang_get(f"{COUPANG_PRODUCTS_PATH}/{l.market_product_id}", "")).get("data") or {}
        except Exception as e:
            print("  coupang get fail", l.market_product_id, str(e)[:80]); continue
        brand = brand or d.get("brand")
        for it in d.get("items") or []:
            for n in it.get("notices") or []:
                notices.setdefault(n.get("noticeCategoryDetailName") or "", n.get("content") or "")
        await asyncio.sleep(0.3)
        if notices:
            break
    return brand, notices


def build(d, brand, notices, cat):
    probs = []
    base = d["price"]
    opts = ""
    if d["options"]:
        seen, items = set(), []
        for o in d["options"]:
            v = opt_value(o["name"])
            if v in seen:
                v = (v[:26] + f" {len(seen)}")
            seen.add(v)
            if not (-base * 0.5 <= o["add"] <= base * 1.0):
                probs.append(f"옵션가 범위 밖: {v} {o['add']:+}")
            items.append("<ProductOption>" + x("useYn", "Y") + x("colOptPrice", o["add"]) + x("colValue0", v)
                         + x("colCount", o["stock"]) + x("colSellerStockCd", o["sku"]) + "</ProductOption>")
        opts = x("optSelectYn", "Y") + x("txtColCnt", 1) + x("colTitle", "맛/구성") + x("prdExposeClfCd", "00") + "".join(items)
    imgs = "".join(x(f"prdImage0{i + 1}", u) for i, u in enumerate(d["images"][:4]))
    html = "".join(f'<img src="{u}" style="display:block;max-width:860px;width:100%">' for u in d["detail_images"])
    name = strip_cn(d["name"])[:100]
    words = [w for w in re.sub(r"^\[[^\]]*\]\s*", "", name).split(" ") if w not in ("중국", "중국판")]
    brand_txt = euckr(brand if brand and brand.upper() != "GENERIC" else (words[0] if words else "")) or "알수없음"
    noti_items = []
    for code, key in NOTI:
        val = euckr(next((v for k, v in notices.items() if key in k.replace(" ", "") or key in k), "")) or "상품 상세페이지 참조"
        if key == "제품명":
            val = name
        if key == "생산자 및 소재지" and not re.search(r"[가-힣A-Za-z]{2}", val.replace("중국", "")):
            val = f"{brand_txt} 제조사 / 중국"
        noti_items.append("<item>" + x("code", code) + cdata("name", val[:500]) + "</item>")
    if not notices:
        probs.append("쿠팡 고시정보 없음 (상세 참조로 채움)")
    name = strip_cn(d["name"])[:100]
    xml = ("<?xml version=\"1.0\" encoding=\"euc-kr\"?><Product>"
           + x("abrdBuyPlace", "D") + x("selMthdCd", "01") + x("dispCtgrNo", cat) + x("prdTypCd", "01")
           + cdata("prdNm", name) + x("brand", brand_txt)
           + x("rmaterialTypCd", "05") + x("orgnTypCd", "03") + x("orgnNmVal", d["origin"])
           + x("sellerPrdCd", d["seller_code"]) + x("suplDtyfrPrdClfCd", "01") + x("forAbrdBuyClf", "02")
           + x("prdStatCd", "01") + x("minorSelCnYn", "Y") + imgs + cdata("htmlDetail", html)
           + x("selPrc", base) + opts + x("prdSelQty", sum(o["stock"] for o in d["options"]) or 99)
           + x("dlvCnAreaCd", "02") + x("dlvWyCd", "01") + x("dlvCstInstBasiCd", "01") + x("bndlDlvCnYn", "N")
           + x("dlvCstPayTypCd", "03") + x("jejuDlvCst", 0) + x("islandDlvCst", 0)
           + x("addrSeqOut", d["addr_out"]) + x("addrSeqIn", d["addr_in"])
           + x("rtngdDlvCst", d["return_fee"]) + x("exchDlvCst", d["exchange_fee"] * 2)
           + cdata("asDetail", AS_DETAIL) + cdata("rtngExchDetail", RTN_DETAIL.format(rtn=d["return_fee"], exch=d["exchange_fee"] * 2))
           + x("dlvClf", "02")
           + "<ProductNotification>" + x("type", NOTI_TYPE) + "".join(noti_items) + "</ProductNotification>"
           + x("prcCmpExpYn", "Y") + "</Product>")
    if not d["detail_images"]:
        probs.append("상세 이미지 없음")
    if not (d["addr_out"] and d["addr_in"]):
        probs.append("주소 번호 없음")
    try:
        xml.encode("euc-kr")
    except UnicodeEncodeError as e:
        probs.append(f"EUC-KR 변환 불가 글자: {xml[e.start:e.end]!r}")
    return xml, name, probs


async def main(argv):
    send = "--send" in argv
    pids = [int(a) for a in argv if a.isdigit()]
    await Tortoise.init(config=TORTOISE_ORM)
    if not pids:
        spids = {o.market_product_id for o in await MarketOrder.filter(market="coupang", is_test=False).exclude(stage="cancelled") if o.market_product_id}
        pids = sorted({l.product_id for l in await MarketListing.filter(platform="coupang", deleted_at=None, market_product_id__in=list(spids))})
    OUT.mkdir(parents=True, exist_ok=True)
    summary = []
    for pid in pids:
        r = await el.preview(pid)
        if not r.get("ok"):
            summary.append({"pid": pid, "skip": r.get("reason")}); print(pid, "skip", r.get("reason")); continue
        d = r["data"]
        cat = fix_category(d["name"], d["category"])
        brand, notices = await coupang_info(pid)
        xml, name, probs = build(d, brand, notices, cat)
        (OUT / f"{pid}.xml").write_text(xml, encoding="utf-8")
        row = {"pid": pid, "name": name, "brand": brand, "cat": cat, "price": d["price"], "opts": len(d["options"]),
               "noti": len(notices), "problems": probs}
        if send:
            from services.order import elevenst_client as ec
            ec.WRITE_ENABLED = True
            ok, msg, no = await ec.register_product(xml)
            row.update({"sent": ok, "msg": msg, "prdNo": no})
        summary.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    await Tortoise.close_connections()


asyncio.run(main(sys.argv[1:]))



