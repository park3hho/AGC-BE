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
#   반품 · 교환 배송비 = 쿠팡 설정과 같게: 5,000원, 옵션 실제 무게 8kg 넘으면 10,000원 (cp_base.payload returnCharge).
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
    # 가정 판매가 — 중국 상품만 (위안 원가 + 집운 배송비). 미국 · 일본은 원가 식이 달라 계산 안 함
    fx = Decimal(str(await ExchangeRateService.current_rate()))
    assumed, weights, costs = {}, {}, {}
    for o in opts:
        sh = option_shipping(o.option1, o.option2, p.category, spec=o)
        weights[o.id] = sh.get("weight_g") or 0
        if p.source_country == "CN" and o.price_cny is not None and sh.get("shipping_cny") is not None:
            costs[o.id] = (Decimal(str(o.price_cny)) + Decimal(str(sh["shipping_cny"]))) * fx
            assumed[o.id] = assumed_price(costs[o.id])
    use = {o.id: (prices or {}).get(o.id) or assumed.get(o.id) for o in opts}
    use = {k: v for k, v in use.items() if v}
    if not use:
        return {"ok": False, "reason": "옵션 원가·판매가 계산 불가 (중국 상품만 가정 판매가 계산)"}
    heavy = any(weights.get(k, 0) > HEAVY_G for k in use)
    fee = RETURN_FEE_HEAVY if heavy else RETURN_FEE
    base = min(use.values())
    options = [{"name": f"{o.option1}{' / ' + o.option2 if o.option2 else ''}"[:50], "add": use[o.id] - base, "stock": 99,
                "sku": f"{p.code}-{o.id}"} for o in opts if o.id in use]
    photos = [u if u.startswith("http") else FILES_BASE + u for u in ([p.photo_url] + list(p.photos or [])) if u]
    cat, cat_name = pick_category(p.category, p.title_ko or "")
    tags = list(dict.fromkeys(t for t in (p.search_tags or []) if t))[:MAX_TAGS] if hasattr(p, "search_tags") else []
    d = {"name": p.title_ko or p.title_cn, "category": cat, "price": base, "options": options if len(options) > 1 else [],
         "images": list(dict.fromkeys(photos)), "detail_images": await _detail_images(p.id), "tags": tags,
         "brand": getattr(p, "brand", None), "origin": {"US": "미국", "JP": "일본"}.get(p.source_country, "중국"),
         "seller_code": p.code, "addr_out": "", "addr_in": "", "ship_fee": 0, "return_fee": fee, "exchange_fee": fee}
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
                                 (f"판매가 · 수수료 13% · 반품/교환비 = {ASSUMED_LABEL}값 (사용자 확정 전)", not prices),
                                 ("승인된 상세 이미지 없음", not d["detail_images"]),
                                 ("출고지 · 반품지 주소 번호 미정", not d["xml_ready_addr"]),
                                 ("검색 태그 10개 미만 (AGENTS 규칙)", len(d["tags"]) < 10),
                                 ) if bad]
    rows = [{"option_id": o.id, "name": f"{o.option1}{' / ' + o.option2 if o.option2 else ''}", "cost": int(costs[o.id]) if o.id in costs else None,
             "price": use.get(o.id), "assumed": not (prices or {}).get(o.id), "coupang": ref.get(o.id)} for o in opts]
    return {"ok": True, "ready": not problems, "problems": problems, "category": cat_name, "data": d, "xml": build_xml(d),
            "pricing": {"label": ASSUMED_LABEL if not prices else "확정", "fee_rate_pct": str(ASSUMED_FEE_RATE_PCT),
                        "payment_fee_pct": str(ASSUMED_PAYMENT_FEE_PCT), "fx": str(fx), "return_fee": fee, "exchange_fee": fee,
                        "return_fee_label": ASSUMED_LABEL, "rows": rows}}
