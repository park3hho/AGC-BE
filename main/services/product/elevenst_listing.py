"""11번가 상품 등록 · 수정 준비 (2026-12-15) — 등록 XML 을 만들고 미리 본다. 실제 등록은 하지 않는다.

규칙
- 신규 등록은 '쿠팡에서 실제 판매 이력이 있는 검증 상품'만 (사용자 규칙 2026-11-30). verified 가 False 면 보내지 않는다.
- 판매가는 사람이 정한다 (11번가 가격 책정은 아직 없음). 미리보기의 가격은 쿠팡 판매가를 '참고'로만 보여 준다.
- 보내기는 elevenst_client.register_product (ELEVENST_WRITE=1 일 때만).
- 상세 = 승인된 상세페이지의 네이버용 이미지(PNG 860px)를 <img> 로. 이미지 주소는 https://api.eidofood.com/files/…
- 카테고리 = 해외직구 > 식품 (해외구매대행 셀러). 제품 분류·제목 낱말로 고른다."""

import re
from xml.sax.saxutils import escape

from core.detail_page_config import ExportPlatform
from core.pricing_config import Platform
from models.order.order import MarketOrder
from models.product.detail_page import DetailPage, DetailPageExport
from models.product.listing import MarketListing
from models.product.price_survey import ProductOption
from models.product.pricing import OptionPrice, ProductPricing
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
MAX_TAGS = 10   # 11번가 검색 태그 — 쿠팡 태그 앞쪽에서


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


def _x(tag: str, v) -> str:
    return f"<{tag}>{escape(str(v))}</{tag}>"


def build_xml(d: dict) -> str:
    """등록 XML — d: name · category · price(대표가) · options[{name, add, stock, sku}] · images · detail_images · tags
    · brand · origin · seller_code · addr_out · addr_in · ship_fee · return_fee · exchange_fee."""
    imgs = "".join(_x(f"prdImage0{i + 1}", u) for i, u in enumerate(d["images"][:5]))
    html = "".join(f'<img src="{u}" style="display:block;max-width:860px;width:100%">' for u in d["detail_images"])
    tags = "".join(f"<ProductTag>{_x('tagName', t)}</ProductTag>" for t in d["tags"][:MAX_TAGS])
    opts = ""
    if d["options"]:
        items = "".join("<ProductOptionItem>" + _x("colOptPrice", o["add"]) + _x("colValue0", o["name"]) + _x("colCount", o["stock"])
                        + _x("colSellerStockCd", o["sku"]) + "</ProductOptionItem>" for o in d["options"])
        opts = "<ProductOption>" + _x("useOptYn", "Y") + _x("colTitle", "옵션") + items + "</ProductOption>"
    return ("<?xml version=\"1.0\" encoding=\"euc-kr\"?><Product>"
            + _x("abrdBuyPlace", "D") + _x("selMthdCd", "01") + _x("dispCtgrNo", d["category"]) + _x("prdTypCd", "01")
            + _x("prdNm", d["name"][:MAX_NAME]) + _x("brand", d["brand"] or "기타") + _x("orgnTypCd", "03") + _x("orgnNmVal", d["origin"])
            + _x("sellerPrdCd", d["seller_code"]) + _x("prdSelQty", sum(o["stock"] for o in d["options"]) or 999)
            + _x("prdStatCd", "01") + _x("minorSelCnYn", "Y") + imgs + tags
            + f"<htmlDetail><![CDATA[{html}]]></htmlDetail>"
            + _x("selPrc", d["price"]) + _x("dlvCnAreaCd", "01") + _x("dlvWyCd", "01")
            + _x("dlvCstInstBasiCd", "01" if not d["ship_fee"] else "02") + _x("dlvCst4", d["ship_fee"]) + _x("bndlDlvCnYn", "N")
            + _x("dlvCstPayTypCd", "01") + _x("addrSeqOut", d["addr_out"]) + _x("addrSeqIn", d["addr_in"])
            + _x("rtngdDlvCst", d["return_fee"]) + _x("exchDlvCst", d["exchange_fee"])
            + opts + "</Product>")


async def preview(product_id: int, prices: dict[int, int] | None = None) -> dict:
    """등록 미리보기 — 보내지 않는다. prices: {옵션 id: 11번가 판매가}. 없으면 쿠팡 판매가를 참고로 넣고 ready=False."""
    p = await alive_products().get_or_none(id=product_id)
    if not p:
        return {"ok": False, "reason": "제품 없음"}
    opts = await ProductOption.filter(product_id=p.id, deleted_at=None).order_by("sort", "id")
    pr = await ProductPricing.get_or_none(product_id=p.id, platform=Platform.COUPANG)
    ref = {x.option_id: x.sale_price for x in await OptionPrice.filter(pricing_id=pr.id, bundle_qty=1)} if pr else {}
    use = {o.id: (prices or {}).get(o.id) or ref.get(o.id) for o in opts}
    use = {k: v for k, v in use.items() if v}
    if not use:
        return {"ok": False, "reason": "옵션 판매가 없음"}
    base = min(use.values())
    options = [{"name": f"{o.option1}{' / ' + o.option2 if o.option2 else ''}"[:50], "add": use[o.id] - base, "stock": 99,
                "sku": f"{p.code}-{o.id}"} for o in opts if o.id in use]
    photos = [u if u.startswith("http") else FILES_BASE + u for u in ([p.photo_url] + list(p.photos or [])) if u]
    cat, cat_name = pick_category(p.category, p.title_ko or "")
    tags = list(dict.fromkeys(t for t in (p.search_tags or []) if t))[:MAX_TAGS] if hasattr(p, "search_tags") else []
    d = {"name": p.title_ko or p.title_cn, "category": cat, "price": base, "options": options if len(options) > 1 else [],
         "images": list(dict.fromkeys(photos)), "detail_images": await _detail_images(p.id), "tags": tags,
         "brand": getattr(p, "brand", None), "origin": {"US": "미국", "JP": "일본"}.get(p.source_country, "중국"),
         "seller_code": p.code, "addr_out": "", "addr_in": "", "ship_fee": 0, "return_fee": 0, "exchange_fee": 0}
    try:   # 출고지 · 반품지 = 셀러오피스 주소록 첫 번째 (지금 집운 웨이하이 1개씩)
        from services.order import elevenst_client as ec
        ad = await ec.addresses()
        d["addr_out"] = (ad["out"][:1] or [{}])[0].get("addrSeq", "")
        d["addr_in"] = (ad["in"][:1] or [{}])[0].get("addrSeq", "")
    except Exception:
        pass
    d["xml_ready_addr"] = bool(d["addr_out"] and d["addr_in"])
    verified = await verified_on_coupang(p.id)
    problems = [m for m, bad in (("쿠팡 판매 이력 없음 (11/30 규칙: 검증 상품만)", not verified),
                                 ("11번가 판매가 미정 — 쿠팡가 참고값", not prices),
                                 ("승인된 상세 이미지 없음", not d["detail_images"]),
                                 ("출고지 · 반품지 주소 번호 미정", not d["xml_ready_addr"]),
                                 ("검색 태그 10개 미만 (AGENTS 규칙)", len(d["tags"]) < 10),
                                 ("반품 · 교환 배송비 미정", True)) if bad]
    return {"ok": True, "ready": not problems, "problems": problems, "category": cat_name, "data": d, "xml": build_xml(d)}
