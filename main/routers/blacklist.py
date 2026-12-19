"""블랙리스트 API (2026-12-01) — 권한 order (API 키 포함: 점검 루틴이 새 주문 확인 · 등록). 응답에 이름은 가려서만."""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.response_utils import success
from routers.ops import require_ops
from services.ops import blacklist as svc

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/blacklist", tags=["Blacklist"])


class BlacklistAdd(BaseModel):
    order_code: str = Field(max_length=30)
    reason: Optional[str] = Field(default=None, max_length=300)
    severity: Optional[str] = Field(default=None, max_length=2)   # 하·중·상, 없으면 하


class BlacklistPatch(BaseModel):
    status: Optional[str] = None
    severity: Optional[str] = Field(default=None, max_length=2)
    memo: Optional[str] = Field(default=None, max_length=2000)


@router.get("")
async def list_items(status: Optional[str] = None, page: int = Query(default=1, ge=1),
                     size: int = Query(default=30, ge=1, le=200), auth=Depends(require_ops)):
    return success(**await svc.list_items(status, page, size))


@router.post("")
async def add(body: BlacklistAdd, auth=Depends(require_ops)):
    return success(**await svc.add_from_order(body.order_code, body.reason, body.severity))


@router.post("/scan")
async def scan(auth=Depends(require_ops)):
    return success(**await svc.scan())


@router.get("/check")
async def check(order_code: str, auth=Depends(require_ops)):
    return success(**await svc.check(order_code))


@router.patch("/{bid}")
async def patch_item(bid: int, body: BlacklistPatch, auth=Depends(require_ops)):
    try:
        return success(**await svc.patch(bid, body.model_dump(exclude_unset=True)))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"블랙리스트 수정 실패: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")
