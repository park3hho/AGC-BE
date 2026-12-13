import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from core.auth_deps import require_auth, require_feature
from core.permissions import Feature
from core.response_utils import success, success_only
from core.source_config import SOURCE_COUNTRIES, SOURCE_PLATFORMS
from schemas.product import ProductCreate, ProductUpdate
from services.product.product_service import ProductService
from utils.category import CATEGORIES

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/products", tags=["Product"])


@router.post("")
async def create_product(body: ProductCreate, auth=Depends(require_feature(Feature.RESEARCH))):
    try:
        return success(product=await ProductService.create(body))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"제품 등록 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.get("")
async def list_products(
    q: str | None = Query(default=None, max_length=100),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=500),   # 500 = FE requestAll 한 번에 (2026-11-09)
    category: str | None = Query(default=None, max_length=20),     # 대분류 (utils/category.py)
    subcategory: str | None = Query(default=None, max_length=20),  # 소분류 · none = 안 정한 것
    source_country: str | None = Query(default=None, max_length=2),     # 구매 국가 (core/source_config.py)
    source_platform: str | None = Query(default=None, max_length=20),   # 구매 플랫폼
    auth=Depends(require_auth),
):
    try:
        return success(**await ProductService.list(
            q.strip() if q else None, page, size, category, subcategory, source_country, source_platform,
        ))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"제품 목록 조회 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.get("/categories")    # ★ /{product_id} 보다 먼저 — 분류 코드와 화면 이름 (utils/category.py)
async def get_product_categories(auth=Depends(require_auth)):
    return success(categories=CATEGORIES)


@router.get("/sources")    # ★ /{product_id} 보다 먼저 — 구매 국가·플랫폼 코드와 화면 이름 (core/source_config.py)
async def get_product_sources(auth=Depends(require_auth)):
    # in_use — 살아 있는 제품이 쓰는 구매 국가 (위쪽 바 환율을 필요한 통화만 보여 주려고, 2026-12-13)
    from models.product.product import Product
    used = await Product.filter(deleted_at=None).distinct().values_list("source_country", flat=True)
    in_use = [c for c in SOURCE_COUNTRIES if c in set(used)]
    return success(countries=SOURCE_COUNTRIES, platforms=SOURCE_PLATFORMS, in_use=in_use)


@router.get("/next-code")    # ★ /{product_id} 보다 먼저 선언해야 한다
async def get_next_product_code(auth=Depends(require_auth)):
    try:
        return success(code=await ProductService.next_code())
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"다음 제품 코드 조회 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.get("/{product_id}")
async def get_product(product_id: int, auth=Depends(require_auth)):
    try:
        return success(**await ProductService.get(product_id))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"제품 상세 조회 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.patch("/{product_id}")
async def update_product(product_id: int, body: ProductUpdate, auth=Depends(require_feature(Feature.RESEARCH))):
    try:
        return success(product=await ProductService.update(product_id, body))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"제품 수정 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.delete("/{product_id}")
async def delete_product(product_id: int, auth=Depends(require_feature(Feature.RESEARCH))):
    try:
        await ProductService.delete(product_id)
        return success_only()
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"제품 삭제 실패: {e}")
        raise HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")
