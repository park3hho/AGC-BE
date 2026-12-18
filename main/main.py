import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from tortoise.contrib.fastapi import RegisterTortoise

from core.config import UPLOAD_DIR, UPLOAD_URL_PREFIX, setup_middlewares
from core.response_utils import success
from database import TORTOISE_ORM
from services.pricing.exchange_rate_service import fx_auto_loop
from services.order.order_service import order_poll_loop
from services.ops.auto_loop import ops_auto_loop
from routers import ops as ops_router   # 30분 점검 규칙화 (2026-11-19)
from routers import alipay as alipay_router   # 알리페이 잔액 장부 (2026-11-20)
from routers import shop_pricing as shop_pricing_router   # 자사몰 판매가 계산 (2026-11-27)
from routers import issues as issues_router   # 이슈 리포트 (2026-11-27)
from routers import blacklist as blacklist_router   # 블랙리스트 (2026-12-01)
from routers import sales_channel as sales_channel_router   # 판매처 설정 (2026-12-15)
from routers import invest_deck as invest_deck_router   # 설정 › 투자 설명 (2026-12-05)
from routers import product_db as product_db_router   # 데이터베이스 — 자료 유무 · 판매처별 등록 상태 (2026-12-18)
from routers import (
    import_decl,
    company_reminder,
    shipping_address,
    order,
    order_document,
    taobao_purchase,
    jiyun,
    jiyun_bundle,
    jiyun_stock,
    option_measure,
    jiyun_estimate,
    domestic,
    thumb,
    shop_analytics,
    auth,
    detail_page,
    exchange_rate,
    health,
    listing,
    competitor,
    sales,
    price_survey,
    pricing,
    product,
    shipping,
    upload,
    users,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Tortoise 1.x: Tortoise.init() 만 하면 요청 핸들러에서 연결이 안 보인다
    #   ("No TortoiseContext is currently active"). FastAPI 연동은 RegisterTortoise 로 한다.
    async with RegisterTortoise(app, config=TORTOISE_ORM):
        # 환율 자동 받기 — DB 연결이 살아 있는 동안만 돈다 (core/pricing_config.FX_AUTO_INTERVAL_SEC)
        fx_task = asyncio.create_task(fx_auto_loop())
        # 주문 자동 수집 — ORDER_POLL_MINUTES=0(기본)이면 바로 끝난다 (주기는 나중에 정함)
        order_task = asyncio.create_task(order_poll_loop())
        # 서버 자동 처리 (카드 대조 등) — OPS_AUTO_MINUTES(기본 10)마다, 0 이면 안 돎 (2026-11-19)
        ops_task = asyncio.create_task(ops_auto_loop())
        try:
            yield
        finally:
            for task in (fx_task, order_task, ops_task):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


# API 문서(Swagger·ReDoc·openapi.json)는 기본 비공개. dev 에서는 .env 에 ENABLE_DOCS=1.
#   ⚠️ .env 변경은 docker compose restart 로 반영되지 않는다 — up -d (재생성) 필요.
_DOCS_ON = os.getenv("ENABLE_DOCS", "").strip().lower() in ("1", "true", "yes")
app = FastAPI(
    title="AGC API",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ON else None,
    redoc_url="/redoc" if _DOCS_ON else None,
    openapi_url="/openapi.json" if _DOCS_ON else None,
)
setup_middlewares(app)

# 라우터는 각 파일의 APIRouter(prefix=..., tags=...) 에서 경로를 정한다 — 여기서는 등록만
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(company_reminder.router)   # 홈 할 일 — HQ 만료 날짜. 회사 계정·API 키·기본 정보 API 는 HQ 로 옮김 (2026-10-30)
app.include_router(shipping_address.router)
app.include_router(order_document.router)   # /orders/{id}/documents — /orders/{id} 보다 먼저
app.include_router(order.router)
app.include_router(taobao_purchase.router)
app.include_router(jiyun_bundle.router)   # 집운 묶음 PRE_LP… (2026-11-16) — /jiyun 보다 먼저
app.include_router(jiyun_stock.router)   # 집운 가용재고 (2026-11-18) — /jiyun 보다 먼저
app.include_router(option_measure.router)   # 옵션별 실측 — 보낸 상자 무게·크기, 비공개 (2026-11-18)
app.include_router(jiyun_estimate.router)   # 집운 운임 예측 — 실측 우선, 없으면 예측 · 묶음 추가 운임 (2026-11-26)
app.include_router(jiyun.router)
app.include_router(domestic.router)
app.include_router(shop_analytics.router)   # 자사몰 분석 (2026-11-15)
app.include_router(thumb.router)   # 목록용 작은 사진 (2026-11-09)
app.include_router(listing.router)
app.include_router(competitor.router)
app.include_router(sales.router)   # 매출 현황 (2026-11-10)
app.include_router(product.router)
app.include_router(price_survey.router)
app.include_router(pricing.router)
app.include_router(detail_page.router)
app.include_router(exchange_rate.router)
app.include_router(shipping.router)
app.include_router(import_decl.router)   # 수입식품 구매대행 수입신고 (2026-11-11)
app.include_router(ops_router.router)   # 30분 점검 할 일 · AI 알림 기록 (2026-11-19)
app.include_router(alipay_router.router)   # 알리페이 잔액 장부 — 선입선출 환율 (2026-11-20)
app.include_router(sales_channel_router.router)   # 판매처 설정 — 수수료 · 완료 필수 (2026-12-15)
app.include_router(shop_pricing_router.router)   # 가격 책정 › 자사몰 판매 계산 (2026-11-27)
app.include_router(issues_router.router)   # 이슈 리포트 (2026-11-27)
app.include_router(blacklist_router.router)   # 블랙리스트 (2026-12-01)
app.include_router(invest_deck_router.router)   # 설정 › 투자 설명 (2026-12-05)
app.include_router(product_db_router.router)   # 데이터베이스 (2026-12-18)
app.include_router(upload.router)

# 업로드된 사진 내려주기 — /files/photos/2026/10/xxx.jpg
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
class _UploadFiles(StaticFiles):
    """업로드 사진(photos/)은 이름이 uuid 라 내용이 안 바뀐다 → 1년 캐시 (2026-11-09 로딩 속도).
    detail/ 은 같은 이름으로 다시 만들 수 있어 기본 캐시 그대로."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code == 200 and path.replace("\\", "/").startswith("photos/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


app.mount(UPLOAD_URL_PREFIX, _UploadFiles(directory=UPLOAD_DIR), name="files")


@app.get("/")
def home():
    return success(message="AGC API Online")
