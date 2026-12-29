"""고객 주문 → 타오바오에서 살 것 (조사 옵션 × 묶음 수).

마켓 옵션은 판매 옵션이고, 판매 옵션 = 가격 조사 옵션 × 묶음 수 (models/product/pricing.OptionPrice).
찾는 순서:
  1) 판매자 코드(쿠팡 externalVendorSku · 네이버 판매자 상품/옵션 관리코드)가 `PR-…-{옵션 id}[x{묶음 수}]` 이면 그대로
  2) 마켓 등록 기록(MarketListing.items)에서 마켓 옵션 id(쿠팡 vendorItemId)가 같은 줄
  3) 판매자 코드가 제품 코드뿐이면 제품까지만 (옵션은 사람이 고른다)
타오바오에서 살 수량 = 주문 수량 × 묶음 수.
"""

from typing import Optional

from models.order.order import MarketOrder
from models.product.listing import MarketListing
from models.product.price_survey import PriceSurvey, PriceSurveyPrice, ProductOption
from models.product.product import Product
from services.product.listing_service import SKU_RE
from services.product.serializers import money_cny


def _parse(code: Optional[str]):
    m = SKU_RE.match((code or "").strip())
    if not m:
        return None
    return m.group(1).upper(), (int(m.group(2)) if m.group(2) else None), (int(m.group(3)) if m.group(3) else 1)


async def _market_url(o: MarketOrder, product_id: int) -> Optional[str]:
    """우리 마켓 상품 페이지 — 마켓 등록 기록(MarketListing.url)에서. 네이버: 원상품번호(memo originProductNo)로,
    쿠팡: 판매자상품 id 로 찾고 vendorItemId 는 이 주문 옵션으로 바꾼다. 못 찾으면 그 제품의 같은 마켓 첫 페이지."""
    rows = await MarketListing.filter(platform=o.market, product_id=product_id, deleted_at=None)
    if o.market == "shop":
        return f"https://www.eidofood.com/products/{(o.market_product_id or '').strip()}" if o.market_product_id else None
    pick = None
    for r in rows:
        if o.market == "naver" and o.market_product_id and f"originProductNo {o.market_product_id}" in (r.memo or ""):
            pick = r
        elif o.market == "coupang" and o.market_product_id and r.market_product_id == o.market_product_id:
            pick = r
        if pick:
            break
    pick = pick or next((r for r in rows if r.url), None)
    url = pick.url if pick else None
    if url and o.market == "coupang" and o.market_option_id and "vendorItemId=" in url:
        url = url.split("vendorItemId=")[0] + f"vendorItemId={o.market_option_id}"
    return url


async def _purchase_url(o: MarketOrder) -> Optional[str]:
    from models.order.purchase import TaobaoPurchase
    p = await TaobaoPurchase.filter(order_id=o.id, deleted_at=None).exclude(item_url=None).exclude(item_url="").order_by("-id").first()
    return p.item_url if p else None


async def _backup_links(product_id: int, option_id: Optional[int]) -> list[dict]:
    """대체 구매처 (2026-12-29 사용자 "다른 상점에서 구매하면 대체 구매 사이트로 저장") — 차순위 조사(priority 2 이상) 링크.
    이 주문 옵션의 가격이 있으면 같이 준다 (price_cny = 판매 1단위로 환산한 위안)."""
    rows = await PriceSurvey.filter(product_id=product_id, deleted_at=None, priority__gt=1).order_by("priority", "-survey_date", "-id")
    seen = {}
    if rows and option_id:
        seen = {p.survey_id: p.price_cny for p in await PriceSurveyPrice.filter(survey_id__in=[s.id for s in rows], option_id=option_id)}
    return [{"survey_id": s.id, "priority": s.priority, "url": s.taobao_url, "shop_name": s.shop_name,
             "date": s.survey_date.isoformat(), "price_cny": money_cny(seen[s.id]) if s.id in seen else None} for s in rows]


async def order_sourcing(o: MarketOrder) -> Optional[dict]:
    product_code = option_id = None
    bundle, matched_by = 1, None
    for field, code in (("seller_code", o.seller_code), ("market_option_id", o.market_option_id)):
        got = _parse(code)
        if got and got[1]:
            product_code, option_id, bundle = got
            matched_by = "sku"
            break
        if got and not product_code:
            product_code = got[0]
    if option_id is None and o.market_option_id:
        for lst in await MarketListing.filter(platform=o.market, deleted_at=None):
            it = next((i for i in (lst.items or []) if str(i.get("market_item_id") or "") == o.market_option_id), None)
            if it and it.get("option_id"):
                option_id, bundle, matched_by = it["option_id"], int(it.get("bundle_qty") or 1), "listing"
                product_code = None
                break

    # 옵션 id 는 제품 옵션(product_option) — 지운 옵션도 찾는다 (옛 주문 SKU). 조사 = 그 제품의 최근 살아 있는 조사,
    # 없으면 이 옵션을 본 마지막 조사 (2026-11-18 옵션 구조 정규화)
    opt = await ProductOption.get_or_none(id=option_id) if option_id else None
    survey = None
    if opt:
        survey = await PriceSurvey.filter(product_id=opt.product_id, deleted_at=None).order_by("priority", "-survey_date", "-id").first()
        if not survey:
            ob = await PriceSurveyPrice.filter(option_id=opt.id).order_by("-survey__survey_date", "-survey_id").first()
            survey = await PriceSurvey.get_or_none(id=ob.survey_id) if ob else None
    if opt:
        product = await Product.get_or_none(id=opt.product_id)
    elif product_code:
        product = await Product.get_or_none(code=product_code, deleted_at=None)
        matched_by = matched_by or "product_code"
    else:
        product = None
    if not product:
        return None
    if product_code and product.code != product_code:   # SKU 의 제품 코드와 옵션의 제품이 다르면 옵션은 믿지 않는다
        opt, survey = None, None
    if not survey:
        survey = (
            await PriceSurvey.filter(product_id=product.id, deleted_at=None).order_by("priority", "-survey_date", "-id").first()
        )
    return {
        "product_id": product.id, "product_code": product.code, "product_title": product.title_ko,
        # 주문 상세 '상품 상세' 섹션 (2026-11-16) — 사진 · 우리 마켓 상품 페이지 · 실제로 산 타오바오 상품
        "photo_url": product.photo_url,
        "market_url": await _market_url(o, product.id),
        "purchase_url": await _purchase_url(o),
        "taobao_url": survey.taobao_url if survey else None,
        "survey_url": survey.taobao_url if survey else None,       # 중립 별칭 (2026-12-13) — 조사한 구매처 링크, taobao_url 과 같은 값
        "backup_links": await _backup_links(product.id, opt.id if opt else None),   # 대체 구매처 (차순위 조사)
        "source_country": product.source_country, "source_platform": product.source_platform,   # 구매 국가 · 플랫폼 (CN·taobao 기본)
        "option_id": opt.id if opt else None,
        "option1": opt.option1 if opt else None, "option2": opt.option2 if opt else None,
        "price_cny": money_cny(opt.price_cny) if opt else None,
        "bundle_qty": bundle if opt else None,
        "taobao_qty": (o.quantity or 1) * bundle if opt else None,   # 타오바오에서 살 개수
        "buy_qty": (o.quantity or 1) * bundle if opt else None,      # 중립 별칭 — 구매처에서 살 개수 (taobao_qty 와 같음)
        "matched_by": matched_by,                                    # sku · listing · product_code
        "actual": await _actual_purchase(o, (o.quantity or 1) * bundle if opt else None),
    }


async def _actual_purchase(o: MarketOrder, qty: Optional[int]) -> Optional[dict]:
    """실제로 산 가격 — 환불 성공한 구매(중복 구매 등)는 빼고, 합계 위안과 개당 위안 (2026-11-30 주문 상세 상품 칸에 기록 매입가와 나란히)."""
    from models.order.purchase import TaobaoPurchase
    ps = [p for p in await TaobaoPurchase.filter(order_id=o.id, deleted_at=None) if p.refund_status != "success" and "退款成功" not in (p.memo or "")]
    paid = sum(float(p.paid_cny or 0) for p in ps)
    if not ps or not paid:
        return None
    return {"paid_cny": round(paid, 2), "per_unit_cny": round(paid / qty, 2) if qty else None, "count": len(ps)}
