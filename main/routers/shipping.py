import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from core.auth_deps import require_feature
from core.permissions import Feature
from core.response_utils import success
from services.pricing.shipping_service import ShippingService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/shipping-fees", tags=["Shipping"])


@router.get("/rule")
async def get_shipping_rule(auth=Depends(require_feature(Feature.RESEARCH))):
    try:
        return success(**await ShippingService.rule())
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"배송비 요금표 조회 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.get("")
async def list_shipping_fees(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    auth=Depends(require_feature(Feature.RESEARCH)),
):
    try:
        return success(**await ShippingService.list(page, size))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"배송비 목록 조회 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


from pydantic import BaseModel as _PB, Field as _F
from datetime import date as _date
from decimal import Decimal as _D
from typing import Optional as _Opt


class AmazonShipRuleUpdate(_PB):
    base_usd: _Opt[_D] = _F(default=None, ge=0, le=100, max_digits=8, decimal_places=2)
    duty_free_usd: _Opt[_D] = _F(default=None, ge=0, le=10000, max_digits=8, decimal_places=2)
    est_item_base_usd: _Opt[_D] = _F(default=None, ge=0, le=100, max_digits=8, decimal_places=2)
    est_per_lb_usd: _Opt[_D] = _F(default=None, ge=0, le=100, max_digits=8, decimal_places=2)
    measured_on: _Opt[_date] = None
    evidence: _Opt[str] = _F(default=None, max_length=4000)


def _rule_dict(r: dict) -> dict:
    return {"key": r.get("key"), "name": r.get("name"), "base_usd": f"{_D(str(r['base_usd'])):.2f}",
            "duty_free_usd": f"{_D(str(r['duty_free_usd'])):.2f}" if r.get("duty_free_usd") is not None else None,
            "measured_on": str(r["measured_on"]) if r.get("measured_on") else None, "evidence": r.get("evidence"),
            "est_item_base_usd": f"{_D(str(r['est_item_base_usd'])):.2f}" if r.get("est_item_base_usd") is not None else None,
            "est_per_lb_usd": f"{_D(str(r['est_per_lb_usd'])):.2f}" if r.get("est_per_lb_usd") is not None else None,
            "formula": "운임 = 주문당 기본료 + 수량 × (1개 주문 배송비 − 기본료). 세트 원가 = N × (개당 $ + 개당 운임) + 기본료",
            "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None}


@router.get("/amazon-rule")
async def get_amazon_rule(auth=Depends(require_feature(Feature.RESEARCH))):
    """아마존 글로벌(미국 → 한국) 운임 규칙 — 설정 › 배송 (2026-12-15 실측)."""
    from services.pricing import us_set
    return success(**_rule_dict(await us_set.rule()))


@router.put("/amazon-rule")
async def put_amazon_rule(body: AmazonShipRuleUpdate, auth=Depends(require_feature(Feature.RESEARCH))):
    """기본료 · 면세 한도 · 실측일 · 근거를 고친다. 가격은 바로 바뀌지 않는다 (다음 가격 재책정 때 반영)."""
    from tortoise import Tortoise
    from services.pricing import us_set
    d = body.model_dump(exclude_none=True)
    if d:
        sets = ", ".join(f"{k} = ${i + 1}" for i, k in enumerate(d))
        await Tortoise.get_connection("default").execute_query(
            f"update overseas_ship_rule set {sets}, updated_at = now() where key = ${len(d) + 1}", [*d.values(), us_set.RULE_KEY])
        await us_set.fill_item_ship(Tortoise.get_connection("default"))   # 기본료가 바뀌면 개당 운임 칸도 다시 맞춘다 (판매가는 다음 재책정 때)
    return success(**_rule_dict(await us_set.rule()))
