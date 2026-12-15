import logging

from fastapi import APIRouter, Depends, HTTPException

from core.auth_deps import require_feature
from core.permissions import Feature
from core.response_utils import success
from schemas.pricing import SalesChannelUpdate
from services.product import sales_channel_service as scs

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/sales-channels", tags=["Pricing"])


@router.get("")
async def list_channels(auth=Depends(require_feature(Feature.RESEARCH))):
    """판매처 설정 전체 (꺼진 것 포함) — 가격 책정 화면 열 · 완료 기준."""
    return success(items=[scs.channel_dict(c) for c in await scs.channels()])


@router.put("/{key}")
async def update_channel(key: str, body: SalesChannelUpdate, auth=Depends(require_feature(Feature.RESEARCH))):
    data = body.model_dump(exclude_unset=True)
    if "platform_fee_rate" in data and data["platform_fee_rate"] is not None:
        pay = data.get("payment_fee_rate")
        if pay is None:
            pay = (await scs.get_channel(key)).payment_fee_rate or 0
        if data["platform_fee_rate"] + pay >= 100:
            raise HTTPException(status_code=400, detail="수수료 합이 100% 이상입니다.")
    for k in ("label", "min_markup", "min_profit", "round_unit", "card_fx_buffer", "required", "enabled", "sort", "payment_fee_rate"):
        if k in data and data[k] is None:
            data.pop(k)          # 비울 수 있는 칸은 수수료 · 메모뿐
    return success(item=await scs.update(key, data))