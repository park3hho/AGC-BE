"""11번가 상품 등록 · 수정 준비 (2026-12-15) — 등록 XML 을 만들고 미리 본다. 실제 등록은 하지 않는다.

규칙
- 신규 등록은 '쿠팡에서 실제 판매 이력이 있는 검증 상품'만 (사용자 규칙 2026-11-30). verified 가 False 면 보내지 않는다.
- 판매가는 사람이 정한다 (11번가 가격 책정은 아직 없음). 미리보기의 가격은 쿠팡 판매가를 '참고'로만 보여 준다.
- 보내기는 elevenst_client.register_product (ELEVENST_WRITE=1 일 때만).
- 상세 = 승인된 상세페이지의 네이버용 이미지(PNG 860px)를 <img> 로. 이미지 주소는 https://api.eidofood.com/files/…
- 카테고리 = 해외직구 > 식품 (해외구매대행 셀러). 제품 분류·제목 낱말로 고른다."""

import math
import re
from decimal import Decimal
import asyncio
from xml.sax.saxutils import escape

from core.detail_page_config import ExportPlatform
from core.pricing_config import Platform, apply_card_fx_buffer
from models.order.order import MarketOrder
from models.product.detail_page import DetailPage, DetailPageExport
from models.product.listing import MarketListing
from models.product.price_survey import ProductOption
from models.product.pricing import OptionPrice, ProductPricing
from services.pricing.exchange_rate_service import ExchangeRateService
from services.pricing.shipping_service import option_shipping
from services.order.market_clients import _coupang_get
from services.product.listing_service import COUPANG_PRODUCTS_PATH, _ok
from services.product.product_service import alive_products

FILES_BASE = "https://api.eidofood.com"
# 해외직구 > 식품 (2026-12-15 /cateservice/category 에서 확인)
CATEGORIES = {
    "juice": (1148826, "해외직구 > 식품 > 커피/차/음료 > 주스/음료"),
    "coffee": (1148824, "해외직구 > 식품 > 커피/차/음료 > 커피/코코아"),
    "tea": (1148825, "해외직구 > 식품 > 커피/차/음료 > 허브티/차"),
    "snack": (1148819, "해외직구 > 식품 > 과자/간식 > 스낵/쿠키"),
    "candy": (1148820, "해외직구 > 식품 > 과자/간식 > 캔디/초콜릿/젤리"),
}
MAX_NAME = 100

# ── 가정값 (2026-12-15 Manager 전달, 사용자 최종 확정 전) — 미리보기 안에서만. Platform enum · 가격 책정 완료 기준과 무관
#   수수료: 셀러오피스 카테고리별 서비스이용료(2025-04 기준) 해외직구 > 식품 13% (VAT 포함). 결제수수료 별도 항목 없음 → 0.
#   선결제 배송비 3.3% · 제휴채널 2% 는 무료배송이라 제외.
#   판매가 = max(원가×1.1, 원가+2,000) ÷ (1 − 13%), 100원 올림 → 카드 환차 보정(×1.015, 쿠팡·네이버와 같음).
#   원가 = (상품가 위안 + 집운 배송비 위안) × 현재 환율 (가격 책정 화면과 같은 식).
#   반품 · 교환 배송비 = 쿠팡 설정과 같게: 반품(편도) 5,000원 · 교환(왕복) 10,000원, 옵션 실제 무게 8kg 넘으면 두 배 (cp_base.payload returnCharge).
ASSUMED_FEE_RATE_PCT = Decimal("13")
ASSUMED_PAYMENT_FEE_PCT = Decimal("0")
MIN_MARKUP = Decimal("1.1")
MIN_PROFIT = 2000
PRICE_UNIT = 100
RETURN_FEE, RETURN_FEE_HEAVY, HEAVY_G = 5000, 10000, 8000
ASSUMED_LABEL = "가정"


def assumed_price(cost_krw: Decimal) -> int:
    rate = (ASSUMED_FEE_RATE_PCT + ASSUMED_PAYMENT_FEE_PCT) / 100
    base = max(cost_krw * MIN_MARKUP, cost_krw + MIN_PROFIT) / (1 - rate)
    return apply_card_fx_buffer(int(math.ceil(base / PRICE_UNIT - Decimal("1e-9"))) * PRICE_UNIT, PRICE_UNIT)


def pick_category(category: str | None, title: str) -> tuple[int, str]:
    t = title or ""
    if category == "tea" or re.search(r"(^|\s)차(\s|$)|티백|녹차|홍차|보이차", t):
        return CATEGORIES["tea"]
    if re.search(r"커피|라테|아메리카노|코코아", t):
        return CATEGORIES["coffee"]
    if re.search(r"사탕|캔디|젤리|초콜릿|구미", t):
        return CATEGORIES["candy"]
    if category == "snack" or re.search(r"과자|쿠키|칩|스낵|팝콘|비스킷|크래커", t):
        return CATEGORIES["snack"]
    return CATEGORIES["juice"]


async def verified_on_coupang(product_id: int) -> bool:
    """쿠팡에 올라가 있고, 그 상품으로 취소 아닌 쿠팡 주문이 1건 이상 — 11번가 신규 등록 조건."""
    pids = [x.market_product_id for x in await MarketListing.filter(product_id=product_id, platform="coupang", deleted_at=None)]
    pids = [p for p in pids if p]
    if not pids:
        return False
    return await MarketOrder.filter(market="coupang", market_product_id__in=pids, is_test=False).exclude(stage="cancelled").exists()


async def _detail_images(product_id: int) -> list[str]:
    dp = await DetailPage.get_or_none(product_id=product_id)
    if not dp or getattr(dp.status, "value", dp.status) != "approved":
        return []
    e = await DetailPageExport.filter(page_id=dp.id, platform=ExportPlatform.NAVER).order_by("-version").first()
    return [FILES_BASE + f["url"] for f in (e.files if e else []) if f.get("url")]


HANJA = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
NOTI_TYPE = "891031"   # 가공식품
NOTI = [("176317774", "제품명"), ("23757000", "식품의 유형"), ("176400445", "생산자 및 소재지"),
        ("176398001", "제조연월일"), ("42155152", "포장단위별"), ("23757245", "원재료명"), ("23757095", "영양성분"),
        ("23757260", "유전자변형"), ("176312674", "소비자안전"), ("42154823", "수입식품"), ("23756754", "전화번호")]
AS_DETAIL = "해외구매대행 상품으로 국내 제조사 A/S 대상이 아닙니다. 상품 이상은 11번가 상품 Q&A로 남겨 주세요."
RTN_DETAIL = ("해외구매대행 상품으로 {where} 현지에서 구매 후 {ship}으로 배송됩니다. "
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


# 2026-12-17: 음료·과자 5개 카테고리에 맞지 않는 식품(소스·면·죽·분말·오트밀 등)은 주스로 보내지 않고 막는다
NO_CATEGORY = re.compile(r"간장|유고|두반장|소스|국수|미펀|라면|곤약 매듭|팔보죽|분말|오트밀|시리얼|식초(?!\s*음료)|조미|훠궈|오일(?!.*칩)|당면|면피|건면|두부간|두부피 롤|채식 스테이크|흑설탕|후리가케|라멘|우동")


def no_category(name):
    return bool(NO_CATEGORY.search(name or ""))


def fix_category(name, cur):
    # 2026-12-17: 음료(ml·음료·탄산 표기)는 사탕귤·사탕수수의 '사탕' 등 과자 키워드로 옮기지 않는다
    if re.search(r"\d+\s*ml|음료|탄산|주스", name):
        return cur
    if re.search(r"젤리|구미|사탕|캔디|초콜릿|스키틀즈|마시멜로|토피|(?<![가-힣])껌|롤리팝|감초|과일 롤|과일 스트립|프루트 크런치", name):
        return CATEGORIES["candy"][0]
    if re.search(r"과자|케이크|(?<!차)파이|라탸오|칩|쿠키|크래커|스낵|비스킷|감자튀김|완두콩|오레오|웨하스|고래밥|간식|라자오쑤|랑웨이셴|포키|페조이|비스코|글리코|사치마|에그롤|찹쌀떡|페이스트리|콩떡|말랭이|매실|과일롤|산사 롤|팝콘|라이스 케이크", name):
        return CATEGORIES["snack"][0]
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


def cut_bytes(s: str, limit: int = 100) -> str:
    """EUC-KR 바이트 기준으로 자르기 — 11번가 상품명 100Byte (한글 2바이트). 낱말 중간에서 자르지 않게 뒤 공백까지."""
    out = ""
    for ch in s:
        if len((out + ch).encode("euc-kr", "replace")) > limit:
            return out.rsplit(" ", 1)[0].strip() if " " in out else out
        out += ch
    return out


def _img_ok(url: str, min_side: int = 300) -> bool:
    """11번가 상품 이미지는 300×300 이상 — 우리 파일(/files/…)이면 크기를 읽어 본다. 못 읽으면 통과."""
    if "/files/" not in url:
        return True
    try:
        from services.product.detail_export_service import jpeg_size, png_size
        b = open("/uploads/" + url.split("/files/", 1)[1], "rb").read()
        sz = jpeg_size(b) or png_size(b)
        return not sz or (sz[0] >= min_side and sz[1] >= min_side)
    except Exception:
        return True


BANNED_MARKS = ("레드불",)          # 다른 회사 상표 — 상품명에 넣지 않는다
# 11번가 상품명 금칙어 → 바꿔 쓸 말 (2026-12-16 pid 299 '황산 우지쉐' 지명이 금칙어 [황산]으로 실패)
ST_NAME_SUBS = {"황산": "Huangshan"}


def st_name(s: str) -> str:
    for k, v in ST_NAME_SUBS.items():
        s = s.replace(k, v)
    return s
_SPEC_RE = re.compile(r"\d+(\.\d+)?\s*(ml|mL|ML|l|L|g|kg|KG|개입|병|캔|팩|봉|개|포|티백|통|알|입|스틱|매|박스)")


def _num(v) -> str:
    f = float(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


def spec_text(o) -> str | None:
    """옵션 규격 글자 — 500ml x 15병 · 3g x 80개입. 규격 칸(unit_amount · unit · total_count · count_word)이 없으면 None."""
    if not getattr(o, "unit_amount", None) or not getattr(o, "unit", None):
        return None
    amt, unit = float(o.unit_amount), o.unit
    if unit.lower() == "kg" and amt < 1:
        amt, unit = amt * 1000, "g"
    if unit == "L" and amt < 1:
        amt, unit = amt * 1000, "ml"
    t = f"{_num(amt)}{unit}"
    if getattr(o, "total_count", None) and o.total_count > 1:
        t += f" x {o.total_count}{o.count_word or '개'}"
    return t


def _join_specs(specs: list[str]) -> str:
    """같은 용량이면 개수만 이어 쓴다 (500ml x 12병 15병) — 같은 낱말 반복 금지 (11번가 상품명 원칙)."""
    by_amt: dict[str, list[str]] = {}
    for sp in specs:
        amt, _, cnt = sp.partition(" x ")
        by_amt.setdefault(amt, [])
        if cnt and cnt not in by_amt[amt]:
            by_amt[amt].append(cnt)
    parts = [f"{a} x {' '.join(c)}" if c else a for a, c in list(by_amt.items())[:2]]
    return " ".join(parts)


def _clean(s: str) -> str:
    s = strip_cn(s or "")
    s = re.sub(r"(?<=\d)\.(?=\d)", "DOT", s)
    s = re.sub(r"[^0-9A-Za-z가-힣()\-+% ]", " ", s).replace("DOT", ".")      # 11번가 상품명 특수문자는 ( ) - + % 만 (소수점은 둠)
    for b in BANNED_MARKS:
        s = s.replace(b, " ")
    return re.sub(r"\s+", " ", s).strip()


def title_11st(base: str, opts: list) -> str:
    """11번가 상품명 (2026-12-15 사용자 "제목에 500ml x 15병 같은 규격, 맛 설명") —
    {제품명} {규격} {맛 키워드}, EUC-KR 100바이트. 규격을 먼저 넣고 남는 자리에 맛(옵션1 낱말, 중복 없이)을 채운다.
    제품명에 이미 규격이 있으면 규격은 다시 넣지 않는다."""
    name = _clean(re.sub(r"^\s*\[[^\]]*\]\s*", "", base or ""))
    specs = list(dict.fromkeys(x for x in (spec_text(o) for o in opts) if x))
    out = name
    if specs and not _SPEC_RE.search(name):
        out = f"{name} {_join_specs(sorted(specs))}"
    out = cut_bytes(out, MAX_NAME)
    have = {w.strip("()") for w in out.split()}
    for o in opts:
        flavor = re.sub(r"\([^)]*\)", " ", strip_cn(o.option1 or ""))     # 괄호 설명은 빼고 맛 이름만
        for w in _clean(flavor).split():
            w = w.strip("()")
            if not w or w in have or len(w) < 2 or _SPEC_RE.fullmatch(w) or w[0].isdigit():
                continue
            cand = f"{out} {w}"
            if len(cand.encode("euc-kr", "replace")) > MAX_NAME:
                return out
            out, have = cand, have | {w}
    return out


def build_xml(d: dict, brand: str | None, notices: dict, cat: int) -> tuple[str, str, list[str]]:
    """11번가 공식 명세(상품등록, 2026-12-15 Developer 2 확인) 기준 등록 XML. 반환 (xml, 상품명, 문제 목록)."""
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
    imgs = "".join(x(f"prdImage0{i + 1}", u) for i, u in enumerate([u for u in d["images"] if _img_ok(u)][:4]))
    html = "".join(f'<img src="{u}" style="display:block;max-width:860px;width:100%">' for u in d["detail_images"])
    name = cut_bytes(st_name(strip_cn(d["name"])), 100)
    words = [w for w in re.sub(r"^\[[^\]]*\]\s*", "", name).split(" ") if w not in ("중국", "중국판")]
    brand_txt = euckr(brand if brand and brand.upper() != "GENERIC" else (words[0] if words else "")) or "알수없음"
    noti_items = []
    for code, key in NOTI:
        val = euckr(next((v for k, v in notices.items() if key in k.replace(" ", "") or key in k), "")) or "상품 상세페이지 참조"
        if key == "제품명":
            val = name
        if key == "생산자 및 소재지" and not re.search(r"[가-힣A-Za-z]{2}", val.replace("중국", "")):
            val = f"{brand_txt} 제조사 / {d['origin']}"
        noti_items.append("<item>" + x("code", code) + cdata("name", val[:500]) + "</item>")
    if not notices:
        probs.append("쿠팡 고시정보 없음 (상세 참조로 채움)")
    name = cut_bytes(st_name(strip_cn(d["name"])), 100)
    xml = ("<?xml version=\"1.0\" encoding=\"euc-kr\"?><Product>"
           + x("abrdBuyPlace", "D") + x("selMthdCd", "01") + x("dispCtgrNo", cat) + x("prdTypCd", "01")
           + cdata("prdNm", name) + x("brand", brand_txt)
           + x("rmaterialTypCd", "05") + x("orgnTypCd", "03") + x("orgnNmVal", d["origin"])
           + x("sellerPrdCd", d["seller_code"]) + x("suplDtyfrPrdClfCd", "01") + x("forAbrdBuyClf", "02")
           + x("prdStatCd", "01") + x("selTermUseYn", "N") + x("aplBgnDy", __import__("datetime").date.today().strftime("%Y/%m/%d")) + x("aplEndDy", "2999/12/31") + x("minorSelCnYn", "Y") + imgs + cdata("htmlDetail", html)
           + x("selPrc", base) + opts + x("prdSelQty", sum(o["stock"] for o in d["options"]) or 99)
           + x("dlvCnAreaCd", "02") + x("dlvWyCd", "01") + x("dlvCstInstBasiCd", "01") + x("bndlDlvCnYn", "N")
           + x("dlvCstPayTypCd", "03") + x("jejuDlvCst", 0) + x("islandDlvCst", 0)
           + x("addrSeqOut", d["addr_out"]) + x("outsideYnOut", "Y") + x("addrSeqIn", d["addr_in"]) + x("outsideYnIn", "Y")
           + x("rtngdDlvCst", d["return_fee"]) + x("exchDlvCst", d["exchange_fee"])
           + cdata("asDetail", AS_DETAIL) + cdata("rtngExchDetail", RTN_DETAIL.format(rtn=d["return_fee"], exch=d["exchange_fee"], where=d["origin"], ship="해운" if d["origin"] == "중국" else "국제 배송"))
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


async def preview(product_id: int, prices: dict[int, int] | None = None) -> dict:
    """등록 미리보기 (가격 · 점검) — 보내지 않는다. XML 은 full_preview / build_xml (쿠팡 고시정보 필요). prices: {옵션 id: 11번가 판매가}. 없으면 쿠팡 판매가를 참고로 넣고 ready=False."""
    p = await alive_products().get_or_none(id=product_id)
    if not p:
        return {"ok": False, "reason": "제품 없음"}
    opts = await ProductOption.filter(product_id=p.id, deleted_at=None).order_by("sort", "id")
    pr = await ProductPricing.get_or_none(product_id=p.id, platform=Platform.COUPANG)
    ref = {x.option_id: x.sale_price for x in await OptionPrice.filter(pricing_id=pr.id, bundle_qty=1)} if pr else {}
    # 가정 판매가 — 중국 상품만 (위안 원가 + 집운 배송비). 미국 · 일본은 원가 식이 달라 계산 안 함
    # 판매가 = 넘겨준 값 → 가격 책정에 저장한 11번가 판매가 → 판매처 설정(sales_channel 11st) 산식 (2026-12-15)
    from services.product import sales_channel_service as scs
    chan = await scs.get_channel(Platform.ELEVENST.value)
    spr = await ProductPricing.get_or_none(product_id=p.id, platform=Platform.ELEVENST)
    saved = {x.option_id: x.sale_price for x in await OptionPrice.filter(pricing_id=spr.id, bundle_qty=1)} if spr else {}
    prices = {**saved, **(prices or {})} or None
    fx = Decimal(str(await ExchangeRateService.current_rate()))
    # 배송비 = 가격 책정 화면과 같은 집운 운임 예측 (실측 우선 → jiyun_estimate, 2026-12-15 Manager 요청). 못 구하면 옵션 용량 계산
    from services.order.measure_service import measure_averages
    from services.pricing import jiyun_estimate as je
    from services.pricing.shipping_service import option_dict
    je_ship = {}
    if p.source_country == "CN":
        ctx = await je.load_context()
        measured = await measure_averages([o.id for o in opts])
        for o in opts:
            r = je.apply_to(option_dict(o, p.category, measured.get((o.id, 1))), ctx, o.id, 1)
            if r.get("shipping_cny") is not None:
                je_ship[o.id] = r["shipping_cny"]
    assumed, weights, costs = {}, {}, {}
    for o in opts:
        sh = option_shipping(o.option1, o.option2, p.category, spec=o)
        weights[o.id] = sh.get("weight_g") or 0
        if p.source_country == "CN" and o.price_cny is not None and sh.get("shipping_cny") is not None:
            costs[o.id] = (Decimal(str(o.price_cny)) + Decimal(str(je_ship.get(o.id, sh["shipping_cny"])))) * fx
            assumed[o.id] = scs.suggest_price(chan, costs[o.id])
    use = {o.id: (prices or {}).get(o.id) or assumed.get(o.id) for o in opts}
    use = {k: v for k, v in use.items() if v}
    import os
    _rng = os.environ.get("ST_PRICE_RANGE")   # 2026-12-17 사용자 지시: 옵션 판매가 3~5만원만 올림 (예: "30000,50000"). 범위 밖 옵션은 뺀다
    if _rng:
        _lo, _hi = (int(t) for t in _rng.split(","))
        use = {k: v for k, v in use.items() if _lo <= v <= _hi}
    if not use:
        return {"ok": False, "reason": "옵션 원가·판매가 계산 불가 (중국 상품만 가정 판매가 계산)" if not _rng else "범위 안 옵션 없음"}
    heavy = any(weights.get(k, 0) > HEAVY_G for k in use)
    fee = RETURN_FEE_HEAVY if heavy else RETURN_FEE
    base = min(use.values())
    options = [{"name": f"{o.option1}{' / ' + o.option2 if o.option2 else ''}"[:50], "add": use[o.id] - base, "stock": 99,
                "sku": f"{p.code}-{o.id}"} for o in opts if o.id in use]
    photos = [u if u.startswith("http") else FILES_BASE + u for u in ([p.photo_url] + list(p.photos or [])) if u]
    cat, cat_name = pick_category(p.category, p.title_ko or "")
    d = {"name": title_11st(p.title_ko or p.title_cn, [o for o in opts if o.id in use]), "category": cat, "price": base, "options": options if len(options) > 1 else [],
         "images": list(dict.fromkeys(photos)), "detail_images": await _detail_images(p.id),
         "brand": getattr(p, "brand", None), "origin": {"US": "미국", "JP": "일본"}.get(p.source_country, "중국"),
         "seller_code": p.code, "addr_out": "", "addr_in": "", "ship_fee": 0, "return_fee": fee, "exchange_fee": fee * 2}
    try:   # 출고지 · 반품지 = 셀러오피스 주소록 첫 번째 (지금 집운 웨이하이 1개씩)
        from services.order import elevenst_client as ec
        ad = await ec.addresses()
        d["addr_out"] = (ad["out"][:1] or [{}])[0].get("addrSeq", "")
        d["addr_in"] = (ad["in"][:1] or [{}])[0].get("addrSeq", "")
    except Exception:
        pass
    d["xml_ready_addr"] = bool(d["addr_out"] and d["addr_in"])
    verified = await verified_on_coupang(p.id)
    # 2026-12-18 사용자: 쿠팡 판매 이력 조건은 네이버만 — 11번가는 문제 항목에서 뺌
    problems = [m for m, bad in ((f"판매가 · 수수료 {chan.platform_fee_rate}% · 반품/교환비 = {ASSUMED_LABEL}값 (사용자 확정 전)", not prices),
                                 ("승인된 상세 이미지 없음", not d["detail_images"]),
                                 ("출고지 · 반품지 주소 번호 미정", not d["xml_ready_addr"]),
                                 ) if bad]
    rows = [{"option_id": o.id, "name": f"{o.option1}{' / ' + o.option2 if o.option2 else ''}", "cost": int(costs[o.id]) if o.id in costs else None,
             "price": use.get(o.id), "assumed": not (prices or {}).get(o.id), "coupang": ref.get(o.id)} for o in opts]
    return {"ok": True, "ready": not problems, "problems": problems, "category": cat_name, "data": d,
            "pricing": {"label": ASSUMED_LABEL if not prices else "확정", "fee_rate_pct": None if chan.platform_fee_rate is None else str(chan.platform_fee_rate),
                        "payment_fee_pct": str(chan.payment_fee_rate), "fx": str(fx), "return_fee": fee, "exchange_fee": fee * 2,
                        "return_fee_label": ASSUMED_LABEL, "rows": rows}}


async def full_preview(product_id: int, prices: dict[int, int] | None = None) -> dict:
    """미리보기 + 쿠팡 라이브 상품의 브랜드 · 고시정보로 공식 명세 XML 까지. 보내지 않는다 (scripts/market/st_new.py 가 씀)."""
    r = await preview(product_id, prices)
    if not r.get("ok"):
        return r
    d = r["data"]
    cat = fix_category(d["name"], d["category"])
    brand, notices = await coupang_info(product_id)
    xml, name, probs = build_xml(d, brand, notices, cat)
    if no_category(d["name"]):
        probs = probs + ["카테고리 없음: 음료·과자 외 식품 (11번가 식품 기타 카테고리 미정)"]
    return {**r, "xml": xml, "name": name, "brand": brand, "cat": cat, "notices": len(notices),
            "problems": r["problems"] + probs, "ready": r["ready"] and not probs}
