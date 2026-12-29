import logging
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.auth_deps import require_feature
from core.permissions import Feature
from core.response_utils import success
from services.order.order_service import MARKETS, OrderService, collect_market, run_dict

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/orders", tags=["Order"])

# 주문에는 개인정보(수취인·통관부호)가 있어 order 권한이 따로 있다. 응답에는 가린 값만 나간다.
# ⚠️ 이 파일의 로그에는 주문 원문·개인정보를 남기지 않는다.

Market = Literal["naver", "coupang", "shop", "11st"]


class CollectBody(BaseModel):
    markets: list[Market] = Field(default=list(MARKETS), min_length=1)
    since_hours: Optional[int] = Field(default=None, ge=1, le=24 * 31)   # 비우면 지난 수집 이후부터 (처음이면 3일)


def _fail(what: str, e: Exception):
    logger.error(f"주문 {what} 실패: {type(e).__name__}")
    return HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


@router.get("")
async def list_orders(
    stage: Optional[Literal["received", "processing", "done", "cancelled"]] = None,
    market: Optional[Market] = None,
    pccc: Optional[Literal["ok", "mismatch", "missing", "error", "pending"]] = None,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=50, ge=1, le=2000),   # 화면이 단계 전체를 한 번에 받아 칩 개수·합계를 센다 (200 상한이면 완료 261건 중 200건만 세던 문제, 2026-12-29)
    q: Optional[str] = Query(default=None, max_length=60),   # 자사 코드(OR-…) · 마켓 주문번호 검색
    include_test: bool = Query(default=False),               # 테스트 주문도 같이 (기본은 빼고 줌 — 2026-11-04)
    auth=Depends(require_feature(Feature.ORDER)),
):
    try:
        return success(**await OrderService.list(stage, market, pccc, page, size, q, include_test))
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("목록 조회", e)


@router.post("/collect")
async def collect_orders(body: CollectBody, auth=Depends(require_feature(Feature.ORDER))):
    """마켓 주문을 지금 가져온다 — 새 주문·바뀐 주문은 통관부호를 바로 검증한다."""
    since = datetime.now(timezone.utc) - timedelta(hours=body.since_hours) if body.since_hours else None
    runs = []
    for m in dict.fromkeys(body.markets):
        try:
            runs.append(run_dict(await collect_market(m, auth, "manual", since)))
        except HTTPException:
            raise
        except Exception as e:
            raise _fail("수집", e)
    logger.info(f"주문 수집: by={auth['user_id']} " + " ".join(f"{r['market']}:+{r['created']}/~{r['changed']}/{r['ok']}" for r in runs))
    return success(runs=runs)


@router.get("/collect-status")
async def collect_status(auth=Depends(require_feature(Feature.ORDER))):
    """앱 아래 바용 — 마켓별 마지막 수집 1건 + 자동 수집 주기 (가볍게)."""
    try:
        return success(**await OrderService.collect_status())
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("수집 상태 조회", e)


@router.get("/updates")    # ★ /{order_id} 보다 먼저
async def order_updates(after: Optional[int] = Query(default=None, ge=0), auth=Depends(require_feature(Feature.ORDER))):
    """주문 접수 화면 알림 — after(이벤트 id) 뒤 새 주문·새 클레임. 화면은 자동 수집 주기마다 부른다."""
    try:
        return success(**await OrderService.updates(after))
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("새 소식 조회", e)


@router.get("/sync-runs")
async def list_sync_runs(market: Optional[Market] = None, limit: int = Query(default=20, ge=1, le=100),
                         auth=Depends(require_feature(Feature.ORDER))):
    return success(items=await OrderService.runs(market, limit))


@router.get("/{order_id}")
async def get_order(order_id: int, auth=Depends(require_feature(Feature.ORDER))):
    try:
        return success(**await OrderService.get(order_id))
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("조회", e)


@router.post("/{order_id}/pccc-check")
async def recheck_pccc(order_id: int, auth=Depends(require_feature(Feature.ORDER))):
    try:
        data = await OrderService.recheck(order_id, auth)
        logger.info(f"통관부호 다시 검증: order_id={order_id} by={auth['user_id']} → {data['order']['pccc_status']}")
        return success(**data)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("통관부호 검증", e)


@router.post("/{order_id}/delivered")
async def mark_delivered(order_id: int, auth=Depends(require_feature(Feature.ORDER))):
    """자사몰 주문 배송 완료 표시 (국내 송장 있는 집운 기록이 있어야)."""
    try:
        data = await OrderService.mark_delivered(order_id, auth)
        logger.info(f"배송 완료 표시: order_id={order_id} by={auth['user_id']}")
        return success(**data)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("배송 완료 표시", e)


class ShopRefundBody(BaseModel):
    qty: int = Field(ge=1, le=100)
    dry: bool = True
    reason: Optional[str] = Field(default=None, max_length=200)


@router.post("/{order_id}/shop-refund")
async def shop_refund(order_id: int, body: ShopRefundBody, auth=Depends(require_feature(Feature.ORDER))):
    """자사몰 일부 취소 · 환불 — 상품 금액 + 배송비 차액. dry=true 면 금액만 계산 (2026-11-27)."""
    from services.order.shop_orders import shop_refund as do
    try:
        data = await do(order_id, body.qty, body.dry, body.reason)
        if not body.dry:
            logger.info(f"자사몰 일부 환불: order_id={order_id} qty={body.qty} refund={data.get('refund')} by={auth['user_id']}")
        return success(**data)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("자사몰 환불", e)


@router.post("/{order_id}/confirm")
async def confirm_order(order_id: int, auth=Depends(require_feature(Feature.ORDER))):
    """발주확인을 마켓에 보낸다 (쿠팡 상품준비중 · 네이버 발주 확인). 타오바오 구매 등록 전에 해야 한다."""
    try:
        data = await OrderService.confirm(order_id, auth)
        logger.info(f"발주확인: order_id={order_id} by={auth['user_id']} already={data.get('already', False)}")
        return success(**data)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("발주확인", e)

class BundleBody(BaseModel):
    key: Optional[str] = Field(default=None, max_length=30)   # 없음 = 따로 보내기 · 묶음 code(PRE_LP…) 또는 주문 코드


class Invoice11stIn(BaseModel):
    courier: str = Field(min_length=2, max_length=20)        # core/shipping_config.COURIERS 키 (CJGLS · EPOST · HANJIN · LOTTE · KGB)
    tracking_no: str = Field(min_length=6, max_length=30)


@router.post("/{order_id}/invoice-11st")
async def invoice_11st(order_id: int, body: Invoice11stIn, auth=Depends(require_feature(Feature.ORDER))):
    """11번가 발송처리 (2026-12-15) — 쿠팡 · 네이버는 플레이북 7절 마켓 API 그대로."""
    from services.order.order_service import send_11st_invoice
    return success(**await send_11st_invoice(order_id, body.courier, body.tracking_no, auth))


@router.patch("/{order_id}/bundle")
async def set_bundle(order_id: int, body: BundleBody, auth=Depends(require_feature(Feature.ORDER))):
    """집운 묶음 바꾸기 — 같은 고객 주문과 한 번에 / 따로 (2026-11-11)."""
    try:
        data = await OrderService.set_bundle(order_id, body.key, auth)
        logger.info(f"집운 묶음 변경: order_id={order_id} key={data['order']['bundle_key']} by={auth['user_id']}")
        return success(**data)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("집운 묶음 변경", e)

class MemoBody(BaseModel):
    memo_manual: Optional[str] = Field(default=None, max_length=2000)


@router.patch("/{order_id}/memo")
async def patch_memo(order_id: int, body: MemoBody, auth=Depends(require_feature(Feature.ORDER))):
    """비고(직접 기입) 저장 — 자동 기입(memo_auto)은 건드리지 않는다 (2026-12-19)."""
    from models.order.order import MarketOrder
    from services.order.order_service import log_event, actor_of
    o = await MarketOrder.get_or_none(id=order_id)
    if not o:
        raise HTTPException(status_code=404, detail="주문을 찾지 못했습니다.")
    before = o.memo_manual
    o.memo_manual = (body.memo_manual or "").strip() or None
    await o.save(update_fields=["memo_manual", "updated_at"])
    await log_event(o, actor_of(auth), "memo", "비고(직접) 수정", {"changes": {"memo_manual": {"from": bool(before), "to": bool(o.memo_manual)}}})
    return success(**await OrderService.get(order_id))

