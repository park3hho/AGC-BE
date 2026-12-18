"""모델 → 응답 dict. 응답 모양은 docs/api-contract.md 기준."""

from decimal import Decimal
from typing import Optional


def money_cny(v) -> Optional[str]:
    """위안 가격은 소수 오차를 막으려고 문자열 "39.90" 으로 내려준다."""
    if v is None:
        return None
    return format(Decimal(str(v)), ".2f")


SPEC_KEYS = ("unit_amount", "unit", "unit_count", "count_word", "pack_count", "total_count",
             "spec_note", "spec_checked", "spec_source")


def option_spec_dict(o) -> dict:
    """옵션 규격 구조 칸 (2026-11-22, utils/option_spec). unit_amount 는 문자열 ("3" · "2.8") — 소수 오차 방지."""
    d = {k: getattr(o, k, None) for k in SPEC_KEYS}
    if d["unit_amount"] is not None:
        d["unit_amount"] = format(Decimal(str(d["unit_amount"])).normalize(), "f")
    d["spec_checked"] = bool(d["spec_checked"])
    return d


def product_dict(p) -> dict:
    return {
        "id": p.id,
        "code": p.code,
        "photo_url": p.photo_url,
        "photo_hover_url": p.photo_hover_url,
        "photos": p.photos or [],
        "title_cn": p.title_cn,
        "title_origin": p.title_cn,   # 중립 별칭 (2026-12-13) — 원어 제목, title_cn 과 같은 값
        "title_ko": p.title_ko,
        "manufacturer": p.manufacturer,
        "ingredients": p.ingredients,
        "allergens": p.allergens,
        "shelf_life": p.shelf_life,
        "storage": p.storage,
        "label_images": p.label_images or [],
        "nutrition": p.nutrition,
        "category": p.category,
        "subcategory": p.subcategory,
        "tea_form": p.tea_form,
        "shop_hidden": p.shop_hidden,                       # 자사몰 숨김 (2026-11-26)
        "source_country": p.source_country,                 # 구매 국가 CN · US · JP (2026-12-13)
        "source_platform": p.source_platform,               # 구매 플랫폼 taobao · amazon · rakuten · other
        "created_at": p.created_at.isoformat(),
        "updated_at": p.updated_at.isoformat(),
    }


def _survey_base(s) -> dict:
    return {
        "id": s.id,
        "code": s.code,
        "survey_date": s.survey_date.isoformat(),
        "product": {"id": s.product.id, "code": s.product.code, "title_ko": s.product.title_ko},
        "photo_url": s.photo_url,
        "taobao_url": s.taobao_url,
        "purchase_url": s.taobao_url,   # 중립 별칭 (2026-12-13) — 구매처 링크, taobao_url 과 같은 값
        "priority": s.priority, "source_platform": s.source_platform, "shop_name": s.shop_name,   # 매입 링크 우선순위 (2026-12-18)
        "coupang_min_price": s.coupang_min_price,
        "coupang_url": s.coupang_url,
        "naver_min_price": s.naver_min_price,
        "naver_url": s.naver_url,
        "created_at": s.created_at.isoformat(),
        "updated_at": s.updated_at.isoformat(),
    }


def survey_summary_dict(s) -> dict:
    """목록용 — s 에 option_count / min_price / max_price annotate 가 붙어 있어야 한다."""
    return {
        **_survey_base(s),
        "option_count": s.option_count,
        "min_price_cny": money_cny(s.min_price),
        "max_price_cny": money_cny(s.max_price),
        "min_price_usd": money_cny(getattr(s, "min_price_usd", None)),   # 미국 상품 (2026-12-13) — 달러도 소수 둘째 자리 문자열
        "max_price_usd": money_cny(getattr(s, "max_price_usd", None)),
    }


def survey_detail_dict(s, options) -> dict:
    return {
        **_survey_base(s),
        "option_count": len(options),
        "options": [
            {
                "id": o.id, "option1": o.option1, "option2": o.option2,
                "price_cny": money_cny(o.price_cny), "photo_url": o.photo_url, "barcode": o.barcode,
                "price_usd": money_cny(getattr(o, "price_usd", None)),   # 미국 상품 달러 상품가 · 한국행 배송비 (2026-12-13)
                "ship_usd": money_cny(getattr(o, "ship_usd", None)),
                "set_qty": getattr(o, "set_qty", None),   # 미국 상품 세트 수량 N (2026-12-15)
                "amazon_option2": getattr(o, "amazon_option2", None),   # 아마존 1개 기준 표기
                **option_spec_dict(o),
            }
            for o in options
        ],
    }
