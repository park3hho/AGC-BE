"""30분 점검 규칙화 (2026-11-19) — 할 일(서버 계산) · AI 알림 기록 · 점검 상태 표시.

권한: order (API 키 포함). 루틴은 GET /ops/tasks 로 할 일을 받고, 보고 전 POST /ops/alerts 로 new 인지 확인한다."""

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from core.auth_deps import require_auth
from core.permissions import has_feature
from core.ops_config import ALERT_KIND, ALERT_LEVEL, TASK_TYPE
from core.permissions import Feature
from core.response_utils import success
from models.order.bundle import JiyunBundle
from models.order.order import MarketOrder
from schemas.ops import AddrCleanIn, AlertIn, AlertPatch, BundleNoticeIn, CnSyncIn, JiyunSyncIn, OrderMarkIn, TaobaoHealthIn
from services.ops import alerts as alert_service
from services.ops import tasks as task_service
from services.ops.deadline import STAGES
from services.order.order_service import actor_of, log_event

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ops", tags=["Ops"])


async def require_ops(auth: dict = Depends(require_auth)) -> dict:
    """order 권한이 있는 사용자 — API 키도 허용 (할 일 · 알림에는 고객 개인정보가 없다: 주문 코드 · 상품명 · 상태만).
    주문 원본(이름·주소·통관부호)을 주는 /orders 는 여전히 API 키 불가."""
    if not has_feature(auth["role"], Feature.ORDER):
        raise HTTPException(status_code=403, detail="권한이 없습니다.")
    return auth


def _fail(what: str, e: Exception):
    logger.error(f"ops {what} 실패: {type(e).__name__}: {e}")
    return HTTPException(status_code=500, detail="처리 중 오류가 발생했습니다.")


def _who(auth: dict) -> str:
    u = auth.get("user") if isinstance(auth, dict) else None
    return getattr(u, "name", None) or getattr(u, "email", None) or "agent"


@router.get("/tasks")
async def get_tasks(include_test: bool = Query(default=False), auth=Depends(require_ops)):
    try:
        data = await task_service.compute(include_test)
        return success(**data, types={k: {"label": v[0], "group": v[1], "priority": v[2]} for k, v in TASK_TYPE.items()})
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("할 일 계산", e)


@router.get("/check-mode")
async def get_check_mode(auth=Depends(require_ops)):
    """30분 점검 회차 맨 앞 — full(정식 점검) · idle(할 일 없음) · skip(밤 쉬는 회차). 비용 줄이기 (2026-11-19)."""
    try:
        return success(**await task_service.check_mode())
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("회차 모드 계산", e)


@router.post("/jiyun-sync")
async def jiyun_sync(body: JiyunSyncIn, auth=Depends(require_ops)):
    """집운(결제 후) 동기화 — 루틴이 받은 집운 JSON 을 넘기면 서버가 출고 · 사용자 결제 · 받는 곳 일치를 판단 (2026-11-19).
    응답에 받는 사람 원본은 없다."""
    try:
        from services.ops.jiyun_sync import sync
        r = await sync(body.orders, body.details, body.traces, auth)
        r['health'] = await _save_health(body.health)
        logger.info(f"집운 동기화: seen={r['seen']} dispatched={len(r['dispatched'])} new_paid={len(r['new_paid'])} "
                    f"mismatch={len(r['mismatch'])} need_detail={len(r['need_detail'])} errors={len(r['errors'])}")
        return success(**r)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("집운 동기화", e)


@router.post("/cn-sync")
async def cn_sync(body: CnSyncIn, auth=Depends(require_ops)):
    """구매 후~집운 창고 입고 전 구간 동기화 — 집운 목록 mtop(待入仓·待发货)을 넘기면 서버가 소포 저장 · 단계 · 변화 · 알림을 판단 (2026-12-10).
    응답에 받는 사람·택배 기사 정보는 없다 (숫자와 주문번호만)."""
    try:
        from services.ops.cn_sync import sync
        r = await sync(body.inbound, body.consign, body.taken_at, body.warehoused, auth)
        r['health'] = await _save_health(body.health)
        logger.info(f"중국 구간 동기화: inbound={r['seen_inbound']} consign={r['seen_consign']} matched={r['matched']} "
                    f"warehoused={r.get('seen_warehoused')} arrived_now={r.get('arrived_now')} unmatched={len(r['unmatched'])} new_parcels={r['new_parcels']} changed={r['changed']} alerts={r['alerts_created']}")
        return success(**r)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("중국 구간 동기화", e)

async def _save_health(rows: list[dict]) -> dict | None:
    """수집 코드가 같은 요청에 실어 보낸 호출 기록을 저장 — 실패해도 동기화는 계속 (2026-12-10)."""
    if not rows:
        return None
    try:
        from services.ops.health import record
        return await record(rows)
    except Exception as e:
        logger.error(f"타오바오 호출 기록 저장 실패: {type(e).__name__}: {e}")
        return None


@router.post("/taobao-health")
async def post_taobao_health(body: TaobaoHealthIn, auth=Depends(require_ops)):
    """타오바오 호출·경고 기록 여러 줄 저장 — 접속 이상 문구는 서버가 키워드로 판정 (2026-12-10)."""
    try:
        from services.ops.health import record
        return success(**await record(body.rows, body.source))
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("타오바오 호출 기록", e)


@router.get("/taobao-health/summary")
async def get_taobao_health_summary(hours: int = Query(default=24, ge=1, le=168), auth=Depends(require_ops)):
    """종류별 호출·실패·접속 이상 횟수, 시간대별(KST) 막대, 마지막 접속 이상 시각, 직전 같은 기간 대비 (2026-12-10)."""
    try:
        from services.ops.health import summary
        return success(**await summary(hours))
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("타오바오 호출 요약", e)


@router.post("/alerts")
async def post_alert(body: AlertIn, auth=Depends(require_ops)):
    try:
        r = await alert_service.raise_alert(body.key, body.kind, body.title, body.body, body.level,
                                            body.order_codes, body.target, body.source, body.reported)
        return success(**r)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("알림 기록", e)


@router.get("/alerts")
async def get_alerts(kind: Optional[str] = Query(default=None, max_length=30), open: bool = Query(default=False),
                     since: Optional[datetime] = Query(default=None), q: Optional[str] = Query(default=None, max_length=100),
                     unreported: bool = Query(default=False),
                     limit: int = Query(default=100, ge=1, le=500), auth=Depends(require_ops)):
    try:
        data = await alert_service.list_alerts(kind, open, since, q, limit, unreported)
        return success(**data, kinds=ALERT_KIND, levels=ALERT_LEVEL)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("알림 목록", e)


@router.patch("/alerts/{alert_id}")
async def patch_alert(alert_id: int, body: AlertPatch, auth=Depends(require_ops)):
    try:
        if body.resolved is None and body.reported is None:
            raise HTTPException(status_code=400, detail="resolved 또는 reported 를 보내 주세요.")
        a = None
        if body.reported is not None:
            a = await alert_service.mark_reported(alert_id, body.reported)
        if body.resolved is not None:
            a = await alert_service.resolve(alert_id, body.resolved, _who(auth))
        return success(alert=a)
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("알림 처리", e)


@router.post("/orders/{order_id}/mark")
async def mark_order(order_id: int, body: OrderMarkIn, auth=Depends(require_ops)):
    """네이버 발송지연 요청 시각 · 발송기한 알린 단계를 남긴다 (보낸 칸만)."""
    o = await MarketOrder.get_or_none(id=order_id)
    if not o:
        raise HTTPException(status_code=404, detail="고객 주문을 찾지 못했습니다.")
    sent = body.model_fields_set
    if not sent:
        raise HTTPException(status_code=400, detail="바꿀 내용이 없습니다.")
    fields, notes = [], []
    if "delay_requested_at" in sent:
        o.delay_requested_at = body.delay_requested_at or datetime.now(timezone.utc)
        fields.append("delay_requested_at"); notes.append("네이버 발송지연 요청 기록")
    if "deadline_stage" in sent:
        st = (body.deadline_stage or "").strip() or None
        if st is not None and st not in STAGES:
            raise HTTPException(status_code=400, detail="deadline_stage 는 d3 · d1 · over 중 하나(지우려면 빈 값)예요.")
        o.deadline_stage = st
        fields.append("deadline_stage"); notes.append(f"발송기한 알림 단계 {st or '지움'}")
    await o.save(update_fields=fields + ["updated_at"])
    try:
        await log_event(o, actor_of(auth), "ops_mark", " · ".join(notes), {k: str(getattr(o, k)) for k in fields})
    except Exception:
        pass
    return success(order={"id": o.id, "code": o.code, "delay_requested_at": o.delay_requested_at.isoformat() if o.delay_requested_at else None,
                          "deadline_stage": o.deadline_stage})


@router.post("/bundles/{code}/notified")
async def bundle_notified(code: str, body: BundleNoticeIn, auth=Depends(require_ops)):
    """집운 결제 안내를 보냈다고 표시 (clear=true 면 지움). 할 일 jiyun_pay_notice → jiyun_pay_wait 로 바뀐다."""
    b = await JiyunBundle.get_or_none(code=code.strip())
    if not b:
        raise HTTPException(status_code=404, detail="묶음을 찾지 못했어요.")
    if body.clear:
        b.notified_at, b.notice_note = None, None
    else:
        b.notified_at = body.notified_at or datetime.now(timezone.utc)
        if body.note is not None:
            b.notice_note = body.note.strip() or None
    await b.save(update_fields=["notified_at", "notice_note", "updated_at"])
    return success(bundle={"code": b.code, "notified_at": b.notified_at.isoformat() if b.notified_at else None,
                           "notice_note": b.notice_note})

class UsPurchaseIn(BaseModel):
    order_code: str
    platform_order_no: str
    asin: Optional[str] = None
    item_usd: Optional[float] = None
    ship_usd: Optional[float] = None
    tax_usd: Optional[float] = None
    total_usd: Optional[float] = None
    eta: Optional[str] = None
    note: Optional[str] = None


@router.get("/us-purchases")
async def list_us_purchases(order_code: Optional[str] = None, order_id: Optional[int] = None, auth=Depends(require_ops)):
    """미국 구매(아마존) 기록 — 고객 개인정보 없음. 주문 상세 금액 탭(구매 · 운임비 달러)도 이걸 쓴다 (2026-12-19)."""
    from models.order.us_purchase import UsPurchase
    qs = UsPurchase.filter(deleted_at=None)
    if order_id:
        qs = qs.filter(order_id=order_id)
    if order_code:
        qs = qs.filter(order__code=order_code)
    rows = await qs.prefetch_related("order").order_by("-id")
    return success(items=[_us_dict(r) for r in rows])


def _us_dict(r) -> dict:
    usd = lambda v: float(v) if v is not None else None
    iso = lambda v: v.isoformat() if v else None
    return {"id": r.id, "order_id": r.order_id, "order_code": r.order.code, "platform": r.platform,
            "platform_order_no": r.platform_order_no, "asin": r.asin,
            "item_usd": usd(r.item_usd), "ship_usd": usd(r.ship_usd), "tax_usd": usd(r.tax_usd),
            "total_usd": usd(r.total_usd), "status": r.status, "eta": r.eta,
            "carrier": r.carrier, "tracking_no": r.tracking_no, "hbl": r.hbl,
            "shipped_at": iso(r.shipped_at), "delivered_at": iso(r.delivered_at),
            "customs_status": r.customs_status, "customs_cleared_at": iso(r.customs_cleared_at),
            "kr_courier": r.kr_courier, "kr_tracking_no": r.kr_tracking_no,
            "purchased_at": iso(r.purchased_at), "note": r.note}


class UsPurchasePatch(BaseModel):
    """보낸 칸만 바뀜 (2026-12-19). 점검 루틴이 아마존 Your Orders › Track package 를 읽고 부른다."""
    status: Optional[str] = None          # ordered · shipped · delivered · cancelled
    carrier: Optional[str] = None         # Apex·ECMS · Hanjin · UPS …
    tracking_no: Optional[str] = None     # 아마존 Tracking ID
    hbl: Optional[str] = None             # UNI-PASS H B/L (모르면 비움 — 서버가 tracking_no 로 조회해 채움)
    eta: Optional[str] = None
    kr_courier: Optional[str] = None      # core/shipping_config.COURIERS 키 (EPOST · LOTTE · HANJIN …)
    kr_tracking_no: Optional[str] = None  # 국내 택배 송장 → 국내 배송 기록 · 할 일 'invoice'(마켓 발송처리)
    note: Optional[str] = None


US_STATUS = ("ordered", "shipped", "delivered", "cancelled")


@router.patch("/us-purchases/{pid}")
async def patch_us_purchase(pid: int, body: UsPurchasePatch, auth=Depends(require_ops)):
    """미국 구매 배송 갱신 — 발송(배송사 · 운송장) · 국내 송장 · 도착 (2026-12-19).
    바뀐 칸마다 추적 기록 한 줄: shipped → '아마존 배송', kr_tracking_no → 국내 배송 기록(그 뒤 마켓 발송처리 할 일)."""
    from models.order.us_purchase import UsPurchase
    from core.shipping_config import COURIERS
    from services.order.order_service import restage
    from services.order.domestic_service import sync_us
    u = await UsPurchase.get_or_none(id=pid, deleted_at=None).prefetch_related("order")
    if not u:
        raise HTTPException(status_code=404, detail="미국 구매 기록을 찾지 못했습니다.")
    data = body.model_dump(exclude_unset=True)
    if "status" in data and data["status"] not in US_STATUS:
        raise HTTPException(status_code=400, detail=f"status 는 {', '.join(US_STATUS)} 중 하나입니다.")
    if data.get("kr_courier") and data["kr_courier"] not in COURIERS:
        raise HTTPException(status_code=400, detail=f"kr_courier 는 {', '.join(COURIERS)} 중 하나입니다.")
    now = datetime.now(timezone.utc)
    changes = {}
    for k, v in data.items():
        v = v.strip() if isinstance(v, str) else v
        if (getattr(u, k) or None) != (v or None):
            changes[k] = [getattr(u, k), v]
            setattr(u, k, v or None)
    if not changes:
        return success(purchase=_us_dict(u), changed=False)
    if u.status in ("shipped", "delivered") and not u.shipped_at:
        u.shipped_at = now
    if u.status == "delivered" and not u.delivered_at:
        u.delivered_at = now
    await u.save()
    o = u.order
    actor = actor_of(auth)
    text = " · ".join(f"{k} {v[1]}" for k, v in changes.items() if k != "note")
    step = ("국내 배송" if "kr_tracking_no" in changes else
            "아마존 배송" if u.status in ("shipped", "delivered") and ("status" in changes or "tracking_no" in changes) else None)
    await log_event(o, actor, "purchase_changed", f"아마존 {u.platform_order_no} — {text or '메모'}"[:300],
                    {**({"step": step, "stage": "process"} if step else {}), "us_purchase_id": u.id,
                     "changes": {k: {"from": a, "to": b} for k, (a, b) in changes.items()}})
    if "status" in changes:
        await restage(o, actor, f"미국 구매 {u.platform_order_no} {u.status}")
    if "kr_tracking_no" in changes and u.kr_tracking_no:
        await sync_us(u, auth)
    return success(purchase=_us_dict(u), changed=True)


@router.post("/us-purchases")
async def add_us_purchase(body: UsPurchaseIn, auth=Depends(require_ops)):
    """아마존 구매를 마친 뒤 기록 — 점검 할 일에서 '미국 구매' 가 사라지고 주문 단계가 처리중이 된다 (2026-12-19)."""
    from models.order.us_purchase import UsPurchase
    from services.order.order_service import restage
    o = await MarketOrder.get_or_none(code=body.order_code)
    if not o:
        raise HTTPException(status_code=404, detail="고객 주문을 찾지 못했습니다.")
    dup = await UsPurchase.filter(platform_order_no=body.platform_order_no, deleted_at=None).first()
    if dup:
        raise HTTPException(status_code=409, detail="같은 아마존 주문번호가 이미 기록돼 있습니다.")
    r = await UsPurchase.create(order=o, platform_order_no=body.platform_order_no, asin=body.asin, item_usd=body.item_usd,
                                ship_usd=body.ship_usd, tax_usd=body.tax_usd, total_usd=body.total_usd, eta=body.eta,
                                note=body.note, purchased_at=datetime.now(timezone.utc))
    actor = actor_of(auth)
    # 추적 기록의 '아마존 구매' 칸 (진행 막대 미국 단계, 2026-12-19)
    await log_event(o, actor, "purchase_created", f"아마존 구매 {body.platform_order_no} 기록",
                    {"step": "아마존 구매", "stage": "process", "us_purchase_id": r.id, "total_usd": body.total_usd})
    await restage(o, actor, f"미국 구매(아마존) {body.platform_order_no} 기록")
    return success(id=r.id, order_code=o.code)

class AutoMemoIn(BaseModel):
    key: str
    text: Optional[str] = None   # 비우면 그 key 한 줄을 지운다


@router.post("/orders/{order_id}/memo-auto")
async def order_memo_auto(order_id: int, body: AutoMemoIn, auth=Depends(require_ops)):
    """비고(자동 기입) 한 줄 추가·갱신·삭제 — 루틴·서버용. 같은 key 는 한 줄 (2026-12-19)."""
    from services.order.order_service import add_auto_memo, clear_auto_memo
    o = await MarketOrder.get_or_none(id=order_id)
    if not o:
        raise HTTPException(status_code=404, detail="고객 주문을 찾지 못했습니다.")
    if body.text:
        await add_auto_memo(o, body.key, body.text, "agent")
    else:
        await clear_auto_memo(o, body.key)
    return success(memo_auto=o.memo_auto)

@router.post("/orders/{order_id}/local-confirm")
async def order_local_confirm(order_id: int, auth=Depends(require_ops)):
    """11번가 발주확인이 통관부호 미입력(-3215)으로 막혔고 고객 답장 부호를 AGC 에 저장해 검증(ok)까지 끝낸 주문 —
    AGC 에서만 확인 처리하고 비고(자동)에 남긴다. 마켓 상태는 결제완료 그대로(고객 무료 취소 가능). 2026-12-19 사용자 지시."""
    o = await MarketOrder.get_or_none(id=order_id)
    if not o:
        raise HTTPException(status_code=404, detail="고객 주문을 찾지 못했습니다.")
    if o.market != "11st" or o.market_status != "PAID":
        raise HTTPException(status_code=409, detail="11번가 결제완료 주문만 됩니다.")
    if o.pccc_status != "ok":
        raise HTTPException(status_code=409, detail="통관부호 검증이 ok 가 아닙니다. 먼저 저장·검증해 주세요.")
    from services.order.order_service import add_auto_memo
    before = o.confirmed
    o.confirmed = True
    await o.save(update_fields=["confirmed", "updated_at"])
    await log_event(o, actor_of(auth), "market_confirmed",
                    "11번가 발주확인 못 보냄(-3215) — 고객 답장 통관부호(검증 일치)로 AGC 에서만 확인 처리. 마켓은 결제완료 그대로",
                    {"local_only": True, "changes": {"confirmed": {"from": before, "to": True}}})
    await add_auto_memo(o, "local_confirm_11st",
                        "11번가 발주확인 못 보냄(-3215 통관부호 칸 없음) — 고객 문자 답장 통관부호(관세청 일치)로 AGC에서만 확인 처리. 마켓은 결제완료 그대로라 고객 무료 취소 가능", "agent")
    return success(code=o.code, confirmed=True)

class PcccManualIn(BaseModel):
    pccc: str
    reason: Optional[str] = None


@router.post("/orders/{order_id}/pccc-manual")
async def order_pccc_manual(order_id: int, body: PcccManualIn, auth=Depends(require_ops)):
    """고객 답장 등으로 받은 통관부호를 직접 저장 (pccc_input=2 Manual) 하고 관세청 검증까지 — 값은 응답·로그에 안 남긴다 (2026-12-19)."""
    import re
    from services.order.order_service import _enc, run_pccc_check
    pc = (body.pccc or "").strip().upper()
    if not re.fullmatch(r"P\d{12}", pc):
        raise HTTPException(status_code=400, detail="통관부호 형식이 아닙니다 (P + 숫자 12자리).")
    o = await MarketOrder.get_or_none(id=order_id)
    if not o:
        raise HTTPException(status_code=404, detail="고객 주문을 찾지 못했습니다.")
    o.pccc_enc = _enc(pc)
    o.pccc_input = 2
    await o.save(update_fields=["pccc_enc", "pccc_input", "updated_at"])
    o = await run_pccc_check(o, actor_of(auth), body.reason or "통관부호 직접 입력(Manual)")
    return success(code=o.code, pccc_input=o.pccc_input, pccc_status=o.pccc_status, message=o.pccc_message)



def _addr_norm(v: Optional[str]) -> str:
    import re
    return re.sub(r"[\s.\-·,()*]", "", str(v or "")).lower()


@router.post("/addr-clean")
async def addr_clean(body: AddrCleanIn, auth=Depends(require_ops)):
    """타오바오 주소록 정리 판정 (2026-12-25, 진행 중 고객 주소가 같이 지워지던 사고 수정).
    루틴이 주소록에서 읽은 행(번호·이름·우편번호)을 보내면 서버가 지워도 되는 행 번호만 돌려준다. 응답에 이름·주소는 없다(번호만).
    지워도 되는 행 = 이름이 배송완료·취소 주문의 수취인과 같고, 진행 중(received·processing) 주문의 수취인 이름과도 우편번호와도 겹치지 않는 행.
    그 밖의 행(처음 보는 이름 · 이름 없음 · 진행 중과 이름 또는 우편번호가 같음)은 전부 남긴다."""
    try:
        orders = await MarketOrder.all().values("stage", "receiver_name", "receiver_zip")
        live_names, live_zips, fin_names = set(), set(), set()
        for o in orders:
            n, z = _addr_norm(o["receiver_name"]), _addr_norm(o["receiver_zip"])
            if o["stage"] in ("received", "processing"):
                if n:
                    live_names.add(n)
                if z:
                    live_zips.add(z)
            elif o["stage"] in ("done", "cancelled") and n:
                fin_names.add(n)
        delete, keep = [], {}
        for r in body.rows:
            n, z = _addr_norm(r.name), _addr_norm(r.zip)
            if not n:
                keep[r.i] = "no_name"
            elif n in live_names:
                keep[r.i] = "live_name"
            elif z and z in live_zips:
                keep[r.i] = "live_zip"
            elif n not in fin_names:
                keep[r.i] = "unknown"
            else:
                delete.append(r.i)
        reasons: dict = {}
        for v in keep.values():
            reasons[v] = reasons.get(v, 0) + 1
        return success(delete=sorted(delete), keep_count=len(keep), keep_reasons=reasons,
                       live_names=len(live_names), live_zips=len(live_zips))
    except HTTPException:
        raise
    except Exception as e:
        raise _fail("주소록 정리 판정", e)
