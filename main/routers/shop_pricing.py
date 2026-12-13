"""가격 책정 › 자사몰 판매 — 자사몰 판매가 계산 (계산 · 표시만, 2026-11-27)."""

import logging

from fastapi import APIRouter, Depends, HTTPException

from core.auth_deps import require_feature
from core.permissions import Feature
from core.response_utils import success
from services.pricing.shop_calc import apply, burden_score, calc

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/shop-pricing", tags=["ShopPricing"])


@router.get("")
async def shop_pricing(auth=Depends(require_feature(Feature.RESEARCH))):
    try:
        return success(**await calc())
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"자사몰 판매가 계산 실패: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


# ── 자사몰 장바구니 운임 (2026-11-27) — SHOP BE 가 서버끼리 부른다 (API 키, research 권한) ──
from pydantic import BaseModel, Field   # noqa: E402

from services.pricing import jiyun_estimate as je   # noqa: E402
from services.pricing.exchange_rate_service import ExchangeRateService   # noqa: E402


class FreightItem(BaseModel):
    option_id: int
    units: int = Field(default=1, ge=1, le=100)     # 기본 단위 개수 (sku 묶음 × 수량)


class FreightBody(BaseModel):
    items: list[FreightItem] = Field(min_length=1, max_length=50)


def score_curve(fx: float) -> list[list[float]]:
    """운임점수별 비용 그래프 (2026-11-30 사용자) — [[점수, 1점당 배송비 원]], 1~30점 0.5점 간격 (한 묶음 안).
    1점 = 계산 무게 1kg 상당 · 배송비는 장바구니와 같은 규칙(100원 올림). 고객에게는 점수 · 원만 나간다."""
    import math
    out = []
    s = 1.0
    while s <= 30:
        krw = math.ceil(je.fee_cny(s * 1000) * fx / 100) * 100
        out.append([s, round(krw / s)])
        s += 0.5
    return out


@router.post("/freight")
async def freight(body: FreightBody, auth=Depends(require_feature(Feature.RESEARCH))):
    """장바구니 전체 → 가장 싼 상자 구성(je.pack)의 운임. 원화 = 위안 × 현재 환율, 원 단위 반올림.
    응답에는 고객에게 보여 줄 값만 (상자별 무게 · 운임 원화, 총 무게). 원가 · 요율 구조는 내보내지 않는다."""
    try:
        ctx = await je.load_context()
        # 미국(아마존) 상품 옵션은 운임 0 — 한국행 배송비가 원가에 들어 있다 (2026-12-13). 위안 기준 무게로 계산하지 않고 건너뛴다
        from tortoise import Tortoise
        us_ids = {row["id"] for row in await Tortoise.get_connection("default").execute_query_dict(
            """select o.id from product_option o join product p on p.id = o.product_id
               where o.id = any($1::int[]) and p.source_country = 'US'""", [[x.option_id for x in body.items]])}
        cn_items = [x for x in body.items if x.option_id not in us_ids]
        p = je.pack(ctx, [(x.option_id, x.units) for x in cn_items])
        fx = float(await ExchangeRateService.current_rate())
        boxes = [{"weight_g": b["weight_g"], "billable_kg": b["billable_kg"], "fee_krw": round(b["fee_cny"] * fx)}
                 for b in p["boxes"]]
        return success(fee_krw=sum(b["fee_krw"] for b in boxes), weight_g=p["weight_g"], boxes=boxes,
                       parts=p["parts"], units=sum(x.units for x in body.items),
                       # 사용자 11-27 "나누기 10" — 100g 단위 점수 ÷ 10, 소수 한 자리
                       score=round(sum(burden_score(ctx, x.option_id) * x.units for x in cn_items) / 10, 1),
                       curve=score_curve(fx))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"자사몰 운임 계산 실패: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.post("/apply")
async def apply_prices(auth=Depends(require_feature(Feature.RESEARCH))):
    """자사몰 판매가 저장 — 배송비 별도 가격 (shop_sale_price). 매일 환율 갱신 뒤에도 자동으로 돈다."""
    try:
        return success(**await apply())
    except Exception as e:
        logger.exception("자사몰 판매가 저장 실패")
        raise HTTPException(status_code=500, detail=f"자사몰 판매가 저장 실패: {type(e).__name__}")

@router.post("/cost-backfill")
async def cost_backfill(auth=Depends(require_feature(Feature.RESEARCH))):
    """매입가 차이 비교 · 이력만 — 지금까지 구매를 지금 매입가와 비교해 이슈 리포트에 남김 (매입가는 안 바꿈, 2026-11-27)."""
    from services.order.cost_sync import backfill
    try:
        d = await backfill()
        return success(**d)
    except Exception as e:
        logger.exception("매입가 백필 실패")
        raise HTTPException(status_code=500, detail=f"매입가 백필 실패: {type(e).__name__}")
