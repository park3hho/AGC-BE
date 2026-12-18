import logging

from fastapi import APIRouter, Depends, HTTPException

from core.auth_deps import require_feature
from core.permissions import Feature
from core.response_utils import success
from services.product import product_db_sync
from services.product.product_db_service import ProductDbService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/product-db", tags=["ProductDb"])


@router.get("")
async def product_db_overview(auth=Depends(require_feature(Feature.RESEARCH))):
    """데이터베이스 — 제품 전체의 자료 유무 · 판매처별 등록 상태 (요건표 core/listing_requirement_config)."""
    try:
        return success(**await ProductDbService.overview())
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"데이터베이스 조회 실패: {type(e).__name__}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.post("/sync")
async def product_db_sync_all(auth=Depends(require_feature(Feature.RESEARCH))):
    """다시 맞추기 — 등록 장부 → DB · 상표 연결 · 최근 실매입가 · 매입 링크 빈 칸. 우리 DB 만 고친다 (마켓에는 아무것도 안 보냄)."""
    try:
        return success(result=await product_db_sync.sync_all())
    except Exception as e:
        logger.exception(f"데이터베이스 맞추기 실패: {type(e).__name__}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.get("/{product_id}")
async def product_db_detail(product_id: int, auth=Depends(require_feature(Feature.RESEARCH))):
    """제품 1개 — 옵션별 기록가 · 실매입가 · 바코드, 매입 링크, 판매처별 올린 상품 · 제외 사유."""
    try:
        return success(item=await ProductDbService.detail(product_id))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"데이터베이스 상세 실패: {type(e).__name__}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")
