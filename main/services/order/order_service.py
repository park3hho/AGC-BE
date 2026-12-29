"""주문 접수 — 마켓 주문 수집 · 저장 · 통관부호 자동 검증 · 추적 기록.

추적 원칙: 시스템·에이전트·사람이 주문에 무언가를 하면 OrderEvent 한 줄. 무엇을 보냈고 무엇을 받았는지(개인정보는 가림)를 data 에 남긴다.
수집 1번 = OrderSyncRun 한 줄 (구간 · 건수 · 성공 여부)."""

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from tortoise.exceptions import IntegrityError
from tortoise.expressions import Q

from core.account_crypto import decrypt_secret, encrypt_secret
from core.settle_config import FAST_SETTLE_ENABLED, FAST_SETTLE_LAG_DAYS, FAST_SETTLE_RATE_PCT, FAST_SETTLE_SINCE, market_settle_date, shop_settle_date
from models.order.order import MarketOrder, OrderEvent, OrderSyncRun
from models.order.jiyun import JiyunShipment
from models.order.purchase import TaobaoPurchase
from services.order import elevenst_client as ec
from services.order import market_clients as mc
from services.order import shop_orders as so
from services.order.pccc import (PcccInput, check_pccc, mask_name, mask_phone, norm_pccc, norm_phone, norm_zip,
                                 receiver_fingerprint)
from utils.code_gen import CODE_ISSUE_RETRIES, ORDER_CODE_PREFIX, TEST_ORDER_CODE_PREFIX, next_code

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
MARKETS = ("naver", "coupang", "shop", "11st")
MARKET_LABEL = {"naver": "네이버", "coupang": "쿠팡", "shop": "자사몰", "11st": "11번가", "gmarket": "G마켓", "auction": "옥션"}
FIRST_RANGE = timedelta(days=3)          # 처음 수집할 때 거슬러 올라갈 기간
OVERLAP = timedelta(minutes=10)          # 지난 수집과 겹쳐 받는 구간 (빠짐 방지)
MAX_RANGE = timedelta(days=31)
POLL_MINUTES = int(os.getenv("ORDER_POLL_MINUTES", "0") or 0)   # 0 = 자동 수집 끔 · 운영 .env 는 5분 (2026-10-25 사용자 결정)

_locks = {m: asyncio.Lock() for m in MARKETS}

NAVER_STAGE = {
    "PAYMENT_WAITING": "received", "PAYED": "received", "DELIVERING": "processing",
    "DELIVERED": "done", "PURCHASE_DECIDED": "done", "EXCHANGED": "done",
    "CANCELED": "cancelled", "RETURNED": "cancelled", "CANCELED_BY_NOPAYMENT": "cancelled",
}
COUPANG_STAGE = {
    "ACCEPT": "received", "INSTRUCT": "received", "DEPARTURE": "processing", "DELIVERING": "processing",
    "FINAL_DELIVERY": "done", "NONE_TRACKING": "processing",
}
# 11번가 — 상태별 목록 경로로 정한 상태 (elevenst_client.ORDER_LISTS). 원래 주문상태 코드(ordPrdStat)는 원본에 남는다
# G마켓·옥션 (ESM 주문 엑셀, 2026-12-17) — 상태는 엑셀을 받은 화면(신규주문 · 발송관리 · 배송현황)으로 정한다
ESM_STAGE = {"PAID": "received", "CONFIRMED": "received", "SHIPPING": "processing", "DELIVERED": "done", "DECIDED": "done"}
ELEVENST_STAGE = {"PAID": "received", "PACKAGING": "received", "SHIPPING": "processing", "DELIVERED": "done", "DECIDED": "done"}
ELEVENST_LOOKBACK = timedelta(days=7) - timedelta(minutes=2)   # 매 수집 최근 7일을 다시 읽어 상태 변화를 따라간다 (조회 한도 7일)
TRACKED = ("market_status", "confirmed", "stage", "quantity", "total_price", "product_name", "option_name", "ship_due_at",
           "claim_type", "claim_status")
CLAIM_FIELDS = ("claim_type", "claim_status", "claim_at")
CLAIM_LABEL = {"CANCEL": "취소", "ADMIN_CANCEL": "취소(관리자)", "RETURN": "반품", "EXCHANGE": "교환",
               "STOP_SHIPPING": "출고중지 요청", "PURCHASE_DECISION_HOLDBACK": "구매확정 보류"}


def run_tag(run) -> dict:
    """이벤트에 남길 수집 실행 정보 — 자동(poller)·수동 중 무엇으로 들어왔는지."""
    if not run:
        return {}
    return {"run": {"id": run.id, "trigger": run.trigger, "auto": run.trigger == "poller"}}


def run_suffix(run) -> str:
    if not run:
        return ""
    return " · 자동 수집" if run.trigger == "poller" else " · 수동 수집"


# ------------------------------------------------------------ 마켓 응답 → 한 줄
def _dt(v) -> datetime | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=KST)


def _money(v) -> int | None:
    if v is None or v == "":
        return None
    if isinstance(v, dict):
        v = v.get("units")
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _naver_claim_at(item: dict, claim_type: str | None) -> datetime | None:
    """네이버 클레임 접수 시각 — item 의 cancel · return · exchange 묶음 중 클레임 종류에 맞는 것."""
    if not claim_type:
        return None
    key = {"CANCEL": "cancel", "ADMIN_CANCEL": "cancel", "RETURN": "return", "EXCHANGE": "exchange"}.get(claim_type)
    c = (item.get(key) or {}) if key else {}
    return _dt(c.get("claimRequestDate") or c.get("requestDate"))


def parse_naver(item: dict) -> list[dict]:
    o, po = item.get("order") or {}, item.get("productOrder") or {}
    sa = po.get("shippingAddress") or {}
    status = po.get("productOrderStatus") or ""
    return [{
        "market": "naver", "line_no": str(po["productOrderId"]), "order_no": str(o.get("orderId") or ""),
        "ship_unit_no": str(po["productOrderId"]), "market_status": status,
        "confirmed": po.get("placeOrderStatus") == "OK", "stage": NAVER_STAGE.get(status, "received"),
        "ordered_at": _dt(o.get("orderDate")), "paid_at": _dt(o.get("paymentDate")), "ship_due_at": _dt(po.get("shippingDueDate")),
        "product_name": (po.get("productName") or "")[:300], "option_name": (po.get("productOption") or None),
        "seller_code": po.get("sellerProductCode") or None,
        "market_product_id": str(po.get("originalProductId") or po.get("productId") or "") or None,
        "market_option_id": po.get("optionManageCode") or None,
        "quantity": int(po.get("quantity") or 1), "unit_price": _money(po.get("unitPrice")), "total_price": _money(po.get("totalPaymentAmount")),
        # 네이버는 통관용 전화를 따로 주지 않는다 — 배송지 tel1 을 두 칸에 같이 넣는다
        "receiver_name": sa.get("name") or "", "phone": norm_phone(sa.get("tel1")), "zip": norm_zip(sa.get("zipCode")),
        "contact_phone": norm_phone(sa.get("tel1") or sa.get("tel2")),
        "address": " ".join(x for x in (sa.get("baseAddress"), sa.get("detailedAddress")) if x),
        "pccc": norm_pccc(po.get("individualCustomUniqueCode")), "otp": None, "raw": item,
        # 클레임 — 없으면 빈 문자열이 온다 → None
        "claim_type": po.get("claimType") or None, "claim_status": po.get("claimStatus") or None,
        "claim_at": _naver_claim_at(item, po.get("claimType")),
    }]


def _due_date(v) -> datetime | None:
    """쿠팡 발송기한(estimatedShippingDate)은 날짜만 의미 있다. 목록 조회는 '2026-11-23',
    묶음배송번호 단건 조회는 시각이 붙은 형식을 주어 수집 때마다 값이 번갈아 바뀌고 '주문 변경' 기록이
    수백 개씩 쌓였다 → 날짜만 떼서 KST 자정으로 맞춘다."""
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v)[:10])
    except ValueError:
        return _dt(v)
    return d.replace(tzinfo=KST)


def parse_coupang(box: dict) -> list[dict]:
    rc, ov = box.get("receiver") or {}, box.get("overseaShippingInfoDto") or {}
    status = box.get("status") or ""
    pccc = norm_pccc(ov.get("personalCustomsClearanceCode") or ov.get("oneTimePccc"))
    out = []
    for oi in box.get("orderItems") or []:
        out.append({
            "market": "coupang", "line_no": f"{box['shipmentBoxId']}-{oi.get('vendorItemId')}", "order_no": str(box.get("orderId") or ""),
            "ship_unit_no": str(box["shipmentBoxId"]), "market_status": status,
            "confirmed": status not in ("ACCEPT", ""),
            "stage": "cancelled" if oi.get("canceled") else COUPANG_STAGE.get(status, "received"),
            "ordered_at": _dt(box.get("orderedAt")), "paid_at": _dt(box.get("paidAt")), "ship_due_at": _due_date(oi.get("estimatedShippingDate")),
            "product_name": (oi.get("sellerProductName") or oi.get("vendorItemName") or "")[:300],
            "option_name": oi.get("sellerProductItemName") or oi.get("vendorItemName") or None,
            "seller_code": oi.get("externalVendorSkuCode") or None,
            "market_product_id": str(oi.get("sellerProductId") or "") or None, "market_option_id": str(oi.get("vendorItemId") or "") or None,
            "quantity": int(oi.get("shippingCount") or 1), "unit_price": _money(oi.get("salesPrice")), "total_price": _money(oi.get("orderPrice")),
            # phone = 통관용 (구매자가 통관 정보로 넣은 번호) · contact_phone = 쿠팡 연락처 (실번호 없으면 안심번호)
            "receiver_name": rc.get("name") or "", "phone": norm_phone(ov.get("ordererPhoneNumber")), "zip": norm_zip(rc.get("postCode")),
            "contact_phone": norm_phone(rc.get("receiverNumber") or rc.get("safeNumber")),
            "address": " ".join(x for x in (rc.get("addr1"), rc.get("addr2")) if x),
            "pccc": pccc, "otp": ov.get("otpNumber") or None, "raw": box,
        })
    return out


_PCCC_RE = re.compile(r"^[Pp]\d{12}$")


def _pick(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", "null"):
            return v
    return None


def _dt11(v) -> datetime | None:
    """11번가 날짜 — '2026-12-15 10:11:12' · '20261215101112' · '202612151011' 등. KST."""
    if not v:
        return None
    s = re.sub(r"\D", "", str(v))
    for fmt, n in (("%Y%m%d%H%M%S", 14), ("%Y%m%d%H%M", 12), ("%Y%m%d", 8)):
        if len(s) >= n:
            try:
                return datetime.strptime(s[:n], fmt).replace(tzinfo=KST)
            except ValueError:
                continue
    return None


def parse_11st(it: dict) -> list[dict]:
    """11번가 주문 1줄 = 주문번호(ordNo) + 주문순번(ordPrdSeq). 발송 단위 = 배송번호(dlvNo).
    응답 필드 이름은 첫 실주문에서 다시 확인한다 (12-15 기준 0건) — 비슷한 이름 몇 개를 차례로 본다.
    통관부호는 칸 이름이 확실치 않아 P + 숫자 12자리인 값을 찾는다."""
    status = it.get("_status") or "PAID"
    pccc_raw = _pick(it, "psnCscUniqNo", "prsnCstmsClrnCd", "customsCd", "ordPrsnCstmsClrnNo")
    if not pccc_raw:
        pccc_raw = next((v for v in it.values() if isinstance(v, str) and _PCCC_RE.match(v.strip())), None)
    ord_no, seq = str(it.get("ordNo") or ""), str(it.get("ordPrdSeq") or "1")
    if not ord_no:
        return []
    return [{
        "market": "11st", "line_no": f"{ord_no}-{seq}", "order_no": ord_no,
        "ship_unit_no": str(_pick(it, "dlvNo") or f"{ord_no}-{seq}"), "market_status": status,
        "confirmed": status != "PAID", "stage": ELEVENST_STAGE.get(status, "received"),
        "ordered_at": _dt11(_pick(it, "ordDt", "ordDtm")), "paid_at": _dt11(_pick(it, "ordStlEndDt", "stlEndDt", "ordDt")),
        "ship_due_at": _dt11(_pick(it, "dlvSndDue", "dlvSndDueDt", "sndPlnDd", "dlvDueDt")),
        "product_name": str(_pick(it, "prdNm") or "")[:300], "option_name": _pick(it, "slctPrdOptNm", "optNm"),
        "seller_code": _pick(it, "sellerPrdCd"), "market_product_id": _pick(it, "prdNo"),
        "market_option_id": _pick(it, "prdStckNo", "sellerStockCd"),
        "quantity": int(_money(_pick(it, "ordQty")) or 1), "unit_price": _money(_pick(it, "selPrc")),
        "total_price": _money(_pick(it, "ordPayAmt", "ordAmt")),
        "receiver_name": _pick(it, "rcvrNm") or "", "phone": norm_phone(_pick(it, "rcvrPrtblNo", "rcvrTlphn")),
        "contact_phone": norm_phone(_pick(it, "rcvrPrtblNo", "rcvrTlphn", "ordPrtblTel")),
        "zip": norm_zip(_pick(it, "rcvrMailNo")),
        "address": " ".join(x for x in (_pick(it, "rcvrBaseAddr"), _pick(it, "rcvrDtlsAddr")) if x),
        "pccc": norm_pccc(pccc_raw), "otp": None, "raw": it,
    }]


async def apply_11st_claims(start: datetime, end: datetime, actor: dict, run) -> int:
    """11번가 취소 · 반품 · 교환 요청 → 해당 주문 줄에 클레임 표시. 단계는 그대로 (판매자 처리 필요) — 완료는 주문 목록에서 빠지며 반영.
    반환: 바뀐 주문 줄 수."""
    changed = 0
    for it in await ec.claims(start, end):
        ord_no, seq = str(it.get("ordNo") or ""), it.get("ordPrdSeq")
        if not ord_no:
            continue
        ctype = it.get("_claim")
        cstatus = str(_pick(it, "clmStat", "ordPrdCnStatus", "ordPrdStat") or "REQUESTED")
        reason = _pick(it, "clmReqRsnNm", "clmReqCont", "ordCnRsnNm", "clmReqRsn")
        qs = MarketOrder.filter(market="11st", order_no=ord_no)
        if seq:
            qs = qs.filter(line_no=f"{ord_no}-{seq}")
        for o in await qs:
            before = (o.claim_type, o.claim_status)
            if before == (ctype, cstatus) and o.claim_reason == reason:
                continue
            o.claim_type, o.claim_status, o.claim_reason = ctype, cstatus, reason
            o.claim_at = _dt11(_pick(it, "clmReqDt", "reqDt", "createDt")) or o.claim_at
            await o.save(update_fields=["claim_type", "claim_status", "claim_at", "claim_reason", "updated_at"])
            await _log_claim(o, actor, run, before, {"source": "11st_api", "list": ctype})
            changed += 1
            try:
                from services.ops.alerts import raise_alert
                await raise_alert(f"claim:11st:{o.line_no}:{ctype}:{cstatus}", "claim",
                                  f"11번가 {ctype or '클레임'} {cstatus} — {o.code}", (o.product_name or "")[:120]
                                  + (f" · 사유 {reason}" if reason else ""), "action", [o.code], f"11st:{o.line_no}", "auto:11st")
            except Exception:
                logger.exception("11번가 클레임 알림 실패")
    return changed


# ------------------------------------------------------------ 기록
def _enc(v: str | None) -> str | None:
    return encrypt_secret(v) if v else None


def _dec(v: str | None) -> str:
    return decrypt_secret(v) if v else ""


def actor_of(auth: dict | None, trigger: str = "manual") -> dict:
    """기록에 남길 '누가'. 폴링 = system, API 키 = agent, 로그인 사용자 = user."""
    if not auth:
        return {"actor_type": "system", "actor_user_id": None, "via": "poller" if trigger == "poller" else "system"}
    if auth.get("via_api_key"):
        return {"actor_type": "agent", "actor_user_id": auth["user_id"], "via": "api_key"}
    return {"actor_type": "user", "actor_user_id": auth["user_id"], "via": "session"}


async def log_event(order, actor: dict, kind: str, summary: str, data: dict | None = None, run=None) -> OrderEvent:
    return await OrderEvent.create(
        order=order, sync_run=run, actor_type=actor["actor_type"], actor_user_id=actor["actor_user_id"], via=actor["via"],
        kind=kind, summary=summary[:300], data=json.loads(json.dumps(data or {}, default=str, ensure_ascii=False)),
    )


# 마켓 원본 응답을 보여줄 때 가릴 키 (개인정보) — 상품명 같은 *Name 은 그대로 둔다
PERSONAL_KEYS = {
    "name", "ordererName", "ordererId", "ordererNo", "ordererTel", "tel1", "tel2", "safeNumber", "receiverNumber",
    "ordererNumber", "ordererPhoneNumber", "email", "baseAddress", "detailedAddress", "addr1", "addr2",
    "consigneePrimaryAddress", "individualCustomUniqueCode", "personalCustomsClearanceCode", "oneTimePccc",
    "otpNumber", "orderersSsn", "ordererSsn", "pickupLocationContent", "entryMethodContent", "shippingMemo",
    "parcelPrintMessage",
}


def mask_raw(v, key: str | None = None):
    """원본 응답의 구조·필드는 그대로 두고 개인정보 값만 가린다."""
    if isinstance(v, dict):
        return {k: mask_raw(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [mask_raw(x, key) for x in v]
    if key in PERSONAL_KEYS and isinstance(v, str) and v:
        return v[0] + "*" * min(8, max(1, len(v) - 1)) if len(v) > 1 else "*"
    return v


def _fmt(v):
    return v.isoformat() if isinstance(v, datetime) else v


# ------------------------------------------------------------ 통관부호 검증
def _pccc_input(o: MarketOrder) -> PcccInput:
    raw = json.loads(_dec(o.raw_enc) or "{}")
    otp = (raw.get("overseaShippingInfoDto") or {}).get("otpNumber") if o.market == "coupang" else None
    return PcccInput(
        pccc=_dec(o.pccc_enc), name=o.receiver_name or "", phone=_dec(o.receiver_phone_enc), zip_code=o.receiver_zip or "",
        order_no=o.order_no or None, ordered_at=o.ordered_at.astimezone(KST).strftime("%Y%m%d%H%M%S") if o.ordered_at else None,
        otp=otp,
    )


async def run_pccc_check(o: MarketOrder, actor: dict, reason: str, run=None) -> MarketOrder:
    inp = _pccc_input(o)
    res = await check_pccc(inp)
    o.pccc_status, o.pccc_message = res.status, res.message[:1000]
    o.pccc_checked_at = datetime.now(timezone.utc)
    o.pccc_valid_to = res.valid_to
    await o.save(update_fields=["pccc_status", "pccc_message", "pccc_checked_at", "pccc_valid_to", "updated_at"])
    label = {"ok": "일치", "mismatch": "불일치", "missing": "검증 못 함", "error": "오류"}[res.status]
    await log_event(o, actor, "pccc_check", f"통관부호 검증 {label} — {res.message}"[:300], {
        "reason": reason, "called_unipass": res.called, "api": "UNI-PASS API028",
        "sent": inp.masked() if res.called else None, "input": inp.masked(),
        "result": {"status": res.status, "tCnt": res.t_cnt, "message": res.message, "reasons": res.reasons,
                   "valid_to": res.valid_to, "email_verified": res.email_verified},
    }, run)
    if run is not None and res.called:
        run.checked += 1
    return o


# ------------------------------------------------------------ 자사 주문 코드 OR-YYMMDD-XXXX
async def issue_code(o: MarketOrder, actor: dict, run=None) -> str:
    """코드가 없으면 발급 (날짜 = 마켓 주문일 KST, 없으면 결제일·오늘). 동시에 같은 번호를 잡으면 다시 발급."""
    if o.code:
        return o.code
    base = o.ordered_at or o.paid_at or datetime.now(timezone.utc)
    day = base.astimezone(KST).date()
    # 자사몰 결제 시험 상품(TEST-…) 주문은 TS- 로 따로 발급 → 실제 주문 OR 순번을 건너뛰지 않게 (2026-11-24 사용자)
    is_test_sku = (o.market == "shop" and str(o.seller_code or o.market_option_id or "").upper().startswith("TEST"))
    if is_test_sku and not o.is_test:
        o.is_test = True
        await o.save(update_fields=["is_test", "updated_at"])
    prefix = TEST_ORDER_CODE_PREFIX if (is_test_sku or o.is_test) else ORDER_CODE_PREFIX
    for _ in range(CODE_ISSUE_RETRIES):
        o.code = await next_code(MarketOrder, prefix, day)
        try:
            await o.save(update_fields=["code", "updated_at"])
        except IntegrityError:
            o.code = None
            continue
        await log_event(o, actor, "code_issued", f"자사 주문 코드 {o.code} 발급",
                        {"code": {"from": None, "to": o.code}, "order_no": o.order_no, "line_no": o.line_no}, run)
        return o.code
    raise HTTPException(status_code=409, detail="자사 주문 코드를 발급하지 못했습니다. 잠시 후 다시 시도해주세요.")


# ------------------------------------------------------------ 저장 (새 주문 · 바뀐 주문)
# ------------------------------------------------------------ 단계 판정 (2026-10-27)
STAGE_LABEL = {"received": "접수", "processing": "처리", "done": "완료", "cancelled": "취소"}
PROGRESS_STEPS = ("타오바오 구매", "판매처 발송", "집운 입고", "국제 발송")
# 미국(아마존) 직배송 — 집운 창고를 안 거친다. us_purchase.status 로 칸을 정한다 (2026-12-19)
US_PROGRESS_STEPS = ("아마존 구매", "아마존 배송", "배송 완료")
US_PROGRESS_STEP = {"ordered": 0, "shipped": 1, "delivered": 2}


def market_stage(o_or_line) -> str:
    status = o_or_line["market_status"] if isinstance(o_or_line, dict) else o_or_line.market_status
    market = o_or_line["market"] if isinstance(o_or_line, dict) else o_or_line.market
    if market == "shop":
        return so.SHOP_STAGE.get(status, "received")
    if market == "11st":
        return ELEVENST_STAGE.get(status, "received")
    if market in ("gmarket", "auction"):
        return ESM_STAGE.get(status, "received")
    return (NAVER_STAGE if market == "naver" else COUPANG_STAGE).get(status, "received")


def decide_stage(mstage: str, claim_cancelled: bool, purchased: bool) -> str:
    """취소·반품 > 배송완료(완료) > 배송중 또는 타오바오 구매 기록 있음(처리) > 그 외(접수)."""
    if claim_cancelled or mstage == "cancelled":
        return "cancelled"
    if mstage == "done":
        return "done"
    if mstage == "processing" or purchased:
        return "processing"
    return "received"


async def has_purchase(order_id: int) -> bool:
    """살아 있는 타오바오 구매 기록 (취소·환불 상태는 뺀다)."""
    if await TaobaoPurchase.filter(order_id=order_id, deleted_at=None).exclude(cn_status="cancelled").exists():
        return True
    from models.order.us_purchase import UsPurchase   # 미국 구매 (아마존) 도 구매로 본다 (2026-12-19)
    return await UsPurchase.filter(order_id=order_id, deleted_at=None).exclude(status="cancelled").exists()


def _claim_cancelled(o: MarketOrder) -> bool:
    """마켓 상태와 별개로 클레임으로 끝난 주문 (쿠팡 반품/취소 완료 등) — 단계 취소 유지."""
    return bool(o.claim_type) and o.stage == "cancelled"


async def restage(o: MarketOrder, actor: dict, reason: str, run=None) -> bool:
    """단계를 다시 판정해서 바뀌면 저장 + OrderEvent(kind=stage). 타오바오 구매 등록·삭제 때 부른다."""
    new = decide_stage(market_stage(o), _claim_cancelled(o), await has_purchase(o.id))
    if new == o.stage:
        return False
    old = o.stage
    o.stage = new
    await o.save(update_fields=["stage", "updated_at"])
    await log_event(o, actor, "stage", f"단계 {STAGE_LABEL.get(old, old)} → {STAGE_LABEL.get(new, new)} ({reason})",
                    {**run_tag(run), "stage": {"from": old, "to": new}, "reason": reason}, run)
    return True


def _rkey(o: MarketOrder) -> tuple[str, str]:
    norm = lambda s: re.sub(r"\s+", "", s or "")
    return norm(o.receiver_name), norm(o.receiver_zip)


async def assign_bundle(o: MarketOrder) -> str | None:
    """집운 묶음 정하기 (2026-11-11) — 주문이 들어오자마자.
    같은 받는 사람(이름 + 우편번호)의 진행 중 주문 중 아직 집운을 안 보낸 묶음이 있으면 거기에, 없으면 자기 코드로 새 묶음.
    테스트 주문은 테스트끼리만. 이미 묶음이 있으면 그대로."""
    # 2026-11-16 — 묶음 번호(PRE_LP…)로 바뀜: services/order/bundle_service.assign. 아래 예전 방식은 쓰지 않는다
    from services.order import bundle_service
    b = await bundle_service.assign(o)
    return b.code if b else o.bundle_key
    name, zip_ = _rkey(o)
    key = o.code
    if name and zip_:
        others = await MarketOrder.filter(stage__in=["received", "processing"], is_test=o.is_test,
                                          bundle_key__isnull=False).exclude(id=o.id).order_by("id")
        sent = set(await JiyunShipment.filter(deleted_at=None).exclude(status="cancelled").values_list("order_id", flat=True))
        for x in others:
            if _rkey(x) != (name, zip_):
                continue
            members = await MarketOrder.filter(bundle_key=x.bundle_key).values_list("id", flat=True)
            if not sent.intersection(members):   # 아직 집운을 안 보낸 묶음만
                key = x.bundle_key
                break
    o.bundle_key = key
    await o.save(update_fields=["bundle_key", "updated_at"])
    return key


async def bundle_info(keys: set[str]) -> dict[str, dict]:
    """묶음별 진행 — 묶음에 든 주문의 타오바오 구매가 전부 창고 입고돼야 ready (취소 주문·취소 구매는 빼고)."""
    out: dict[str, dict] = {}
    if not keys:
        return out
    from models.order.bundle import JiyunBundle
    bstat = {b.code: (b.status, b.lp_no) for b in await JiyunBundle.filter(code__in=list(keys))}
    members = await MarketOrder.filter(bundle_key__in=list(keys)).exclude(stage="cancelled").order_by("id")
    by: dict[str, list] = {}
    for m in members:
        by.setdefault(m.bundle_key, []).append(m)
    ids = [m.id for m in members]
    purchases: dict[int, list] = {}
    for p in await TaobaoPurchase.filter(order_id__in=ids, deleted_at=None).exclude(cn_status="cancelled"):
        purchases.setdefault(p.order_id, []).append(p.cn_status)
    sent = set(await JiyunShipment.filter(order_id__in=ids, deleted_at=None).exclude(status="cancelled").values_list("order_id", flat=True))
    for k, ms in by.items():
        total = sum(max(1, len(purchases.get(m.id, []))) for m in ms)
        arrived = sum(sum(1 for s in purchases.get(m.id, []) if s == "arrived") for m in ms)
        out[k] = {"key": k, "code": k, "size": len(ms), "codes": [m.code for m in ms],
                  "status": bstat.get(k, (None, None))[0], "lp_no": bstat.get(k, (None, None))[1],
                  "arrived": arrived, "total": total, "ready": arrived >= total,
                  "sent": bool(sent.intersection(m.id for m in ms))}
    return out


_PRODUCT_CODE = re.compile(r"(PR-\d{6}-[0-9A-Z]{4})")


async def source_of(rows: list) -> dict[int, dict]:
    """주문별 구매 국가 · 플랫폼 (판매자 코드 앞부분 = 제품 코드) — 목록 · 홈의 '구매 기록 · 아마존' 표시용 (2026-12-19).
    못 찾으면 비움(화면은 타오바오로 봄)."""
    from models.product.product import Product
    codes = {o.id: m.group(1) for o in rows if o.seller_code and (m := _PRODUCT_CODE.match(o.seller_code))}
    if not codes:
        return {}
    ps = {p[0]: (p[1], p[2]) for p in await Product.filter(code__in=list(set(codes.values()))).values_list(
        "code", "source_country", "source_platform")}
    return {oid: {"source_country": ps[c][0] or "CN", "source_platform": ps[c][1] or "taobao"}
            for oid, c in codes.items() if c in ps}


async def progress_of(order_ids: list[int]) -> dict[int, dict]:
    """처리 목록의 진행 위치 — 타오바오 구매 / 판매처 발송 / 집운 입고 / 국제 발송 중 지금 칸 (주문마다 가장 앞선 것)."""
    out: dict[int, int] = {}
    for p in await TaobaoPurchase.filter(order_id__in=order_ids, deleted_at=None).exclude(cn_status="cancelled"):
        step = {"ordered": 0, "shipped": 1, "arrived": 2}.get(p.cn_status, 0)
        out[p.order_id] = max(out.get(p.order_id, 0), step)
    arrived_parcels: dict[int, set] = {}   # 창고에 들어온 소포 송장 (구매기록 cn_tracking_no)
    for p in await TaobaoPurchase.filter(order_id__in=order_ids, deleted_at=None, cn_status="arrived"):
        if p.cn_tracking_no:
            arrived_parcels.setdefault(p.order_id, set()).add(p.cn_tracking_no.strip().upper())
    paid_parcels: dict[int, set] = {}      # 집운에 묶인 소포 송장 (집운 packages)
    jiyun: set[int] = set()      # 집운 기록 있음 — 모바일 '다음 할 일' 판정용 (2026-10-30)
    decl_missing: set[int] = set()
    decl_bl: dict[int, set] = {}   # 주문 → 신고해야 할 B/L
    tracking: dict[int, tuple] = {}   # 국내 송장 있음 — (택배사 코드, 송장 번호) · 목록에서 '배송 중 — CJ대한통운 …' (2026-11-02)
    for j in await JiyunShipment.filter(order_id__in=order_ids, deleted_at=None).exclude(status="cancelled"):
        for pk in (j.packages or []):
            paid_parcels.setdefault(j.order_id, set()).add(str(pk).strip().upper())
        step = 3 if j.status == "dispatched" else 2
        out[j.order_id] = max(out.get(j.order_id, 0), step)
        jiyun.add(j.order_id)
        # 수입식품 구매대행 수입신고 (2026-11-11) — 출고돼 B/L 이 있는데 통관 전이고 신고 기록이 없으면 할 일
        if j.status == "dispatched" and j.hbl and not j.customs_cleared_at:
            decl_missing.add(j.order_id)   # 아래에서 신고서가 있는 B/L 은 뺀다
            decl_bl.setdefault(j.order_id, set()).add(j.hbl)
        if j.kr_tracking_no:
            tracking[j.order_id] = (j.kr_courier, j.kr_tracking_no)
    if decl_missing:   # 낸 신고서(작성 중 포함)가 묶인 주문은 할 일 아님
        from models.order.import_decl import ImportDeclaration
        bls = {b for v in decl_bl.values() for b in v}
        done = set(await ImportDeclaration.filter(deleted_at=None, bl_no__in=list(bls)).exclude(
            status="rejected").values_list("bl_no", flat=True))
        decl_missing = {oid for oid in decl_missing if decl_bl.get(oid, set()) - done}
    keys = dict(await MarketOrder.filter(id__in=list(out)).values_list("id", "bundle_key"))
    binfo = await bundle_info({k for k in keys.values() if k})
    bundle_of = lambda oid: (b if (b := binfo.get(keys.get(oid))) and b["size"] > 1 else None)
    # 미국 구매(아마존) — 타오바오 · 집운 칸 대신 미국 칸 (2026-12-19)
    from models.order.us_purchase import UsPurchase
    us: dict[int, str] = {}
    us_kr: dict[int, tuple] = {}     # 국내 송장
    us_bl: dict[int, set] = {}       # 발송됐고 통관 전인 B/L (수입신고 할 일)
    for u in await UsPurchase.filter(order_id__in=order_ids, deleted_at=None).exclude(status="cancelled"):
        if US_PROGRESS_STEP.get(u.status, 0) >= US_PROGRESS_STEP.get(us.get(u.order_id), -1):
            us[u.order_id] = u.status
        if u.kr_tracking_no:
            us_kr[u.order_id] = (u.kr_courier, u.kr_tracking_no)
        if u.status in ("shipped", "delivered") and (u.hbl or u.tracking_no) and not u.customs_cleared_at:
            us_bl.setdefault(u.order_id, set()).add(u.hbl or u.tracking_no)
    if us_bl:
        from models.order.import_decl import ImportDeclaration
        done_bl = set(await ImportDeclaration.filter(deleted_at=None, bl_no__in=[b for v in us_bl.values() for b in v])
                      .exclude(status="rejected").values_list("bl_no", flat=True))
        us_bl = {oid: v - done_bl for oid, v in us_bl.items() if v - done_bl}
    for oid in us:
        out.setdefault(oid, 0)
    res = {oid: {"step": s, "label": PROGRESS_STEPS[s], "total": len(PROGRESS_STEPS),
                  "jiyun": oid in jiyun, "tracking": oid in tracking,
                  # 집운 묶음 (2026-11-11) — 2건 이상일 때만. ready 가 아니면 '집운 결제' 대신 기다림
                  "bundle": bundle_of(oid),
                  "decl_missing": oid in decl_missing,
                  # 창고에 들어왔는데 어느 집운에도 안 묶인 소포가 있음 — 상자가 나눠 온 주문의 두 번째 상자 (2026-11-11)
                  "jiyun_pending": bool(arrived_parcels.get(oid, set()) - paid_parcels.get(oid, set())) if oid in jiyun else False,
                  "kr_courier": tracking.get(oid, (None, None))[0], "kr_tracking_no": tracking.get(oid, (None, None))[1]}
           for oid, s in out.items()}
    for oid, st in us.items():
        if oid in jiyun:   # 집운 기록이 있으면 (예외) 타오바오 흐름 그대로
            continue
        n = US_PROGRESS_STEP.get(st, 0)
        kc, kn = us_kr.get(oid, (None, None))
        res[oid].update(step=n, label=US_PROGRESS_STEPS[n], total=len(US_PROGRESS_STEPS), us=st, bundle=None,
                        decl_missing=oid in us_bl, tracking=bool(kn), kr_courier=kc, kr_tracking_no=kn)
    return res


async def _shop_decided(o: MarketOrder, line: dict, actor: dict, run) -> None:
    """자사몰 구매확정(고객이 누르거나 배송완료 10일 뒤 자동) → 구매확정일(settle_recognized_on)로 기록해 화면이 '구매확정'으로 넘어가게 한다.
    자사몰은 market_status 가 DELIVERED 에서 끝나 '구매확정 대기'에 계속 머물렀다 (2026-12-12 OR-261124-0001, 사용자 요청)."""
    at = (line.get("raw") or {}).get("purchase_confirmed_at")
    if not at or o.settle_recognized_on or o.stage == "cancelled":
        return
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    o.settle_recognized_on = at.astimezone(KST).date()
    await o.save(update_fields=["settle_recognized_on", "updated_at"])
    by = (line.get("raw") or {}).get("purchase_confirmed_by")
    await log_event(o, actor, "purchase_decided", f"자사몰 구매확정 — {o.settle_recognized_on} ({'자동 확정' if by == 'auto' else '고객 확정'})" + run_suffix(run),
                    {**run_tag(run), "confirmed_by": by, "recognized_on": o.settle_recognized_on.isoformat()}, run)

async def shop_settle_fill(o: MarketOrder, provider: str | None) -> bool:
    """자사몰 PG 정산(예정)일을 결제일·PG 로 채운다 (2026-12-19 — 자사몰 구매확정 뒤 정산일이 비어 있던 문제). 바뀌면 True."""
    if o.market != "shop" or o.is_test or not o.paid_at:
        return False
    d = shop_settle_date(provider, o.paid_at.astimezone(KST).date())
    if d is None or o.settlement_date == d:
        return False
    o.settlement_date = d
    await o.save(update_fields=["settlement_date", "updated_at"])
    return True

MARKET_DECIDED = {"11st", "gmarket", "auction"}   # 구매확정 상태 = DECIDED (elevenst_client · esm_orders)


async def market_decided_fill(o: MarketOrder, actor: dict, run) -> bool:
    """11번가·G마켓·옥션 구매확정 → 구매확정일(처음 확인한 날, KST)과 정산 예정일(core/settle_config.market_settle_date)을 채운다 (2026-12-19).
    마켓 수집 데이터에 확정 시각이 없어 수집에서 DECIDED 를 처음 본 날을 구매확정일로 쓴다 (수집 주기가 짧아 하루 안쪽 오차)."""
    if o.market not in MARKET_DECIDED or o.is_test or o.market_status != "DECIDED" or o.stage == "cancelled":
        return False
    rec = o.settle_recognized_on or datetime.now(KST).date()
    due = market_settle_date(o.market, rec)
    if (o.settle_recognized_on, o.settlement_date) == (rec, due):
        return False
    first = o.settle_recognized_on is None
    o.settle_recognized_on, o.settlement_date = rec, due
    await o.save(update_fields=["settle_recognized_on", "settlement_date", "updated_at"])
    if first:
        await log_event(o, actor, "purchase_decided", f"{MARKET_LABEL.get(o.market, o.market)} 구매확정 — {rec}, 정산 {due} 예정" + run_suffix(run),
                        {**run_tag(run), "recognized_on": rec.isoformat(), "due_on": due.isoformat() if due else None}, run)
    return True


async def upsert_line(line: dict, actor: dict, run) -> str:
    """반환: created · changed · same."""
    fp = receiver_fingerprint(line["pccc"], line["receiver_name"], line["phone"], line["zip"])
    fields = {k: line[k] for k in ("order_no", "ship_unit_no", "market_status", "confirmed", "stage", "ordered_at", "paid_at",
                                   "ship_due_at", "product_name", "option_name", "seller_code", "market_product_id",
                                   "market_option_id", "quantity", "unit_price", "total_price", "receiver_name")}
    if "claim_type" in line:   # 네이버만 주문 응답에 클레임이 있다 — 쿠팡은 반품/취소 요청 목록으로 따로 (apply_claim)
        fields.update({k: line.get(k) for k in CLAIM_FIELDS})
    fields.update(receiver_zip=line["zip"] or None, receiver_hash=fp, last_synced_at=datetime.now(timezone.utc),
                  raw_enc=_enc(json.dumps(line["raw"], ensure_ascii=False, default=str)))
    secret = {"receiver_phone_enc": _enc(line["phone"]), "contact_phone_enc": _enc(line.get("contact_phone")),
              "receiver_address_enc": _enc(line["address"]), "pccc_enc": _enc(line["pccc"])}
    m = MARKET_LABEL[line["market"]]
    o = await MarketOrder.get_or_none(market=line["market"], line_no=line["line_no"])

    if o is None:
        o = await MarketOrder.create(market=line["market"], line_no=line["line_no"], pccc_input=1 if line["pccc"] else 0, **fields, **secret)
        await issue_code(o, actor, run)
        if o.market == "11st":
            await _alert_11st_new(o, line)
        try:   # 같은 고객 진행 중 주문과 집운 묶음 (2026-11-11)
            key = await assign_bundle(o)
            if key:
                n = await MarketOrder.filter(bundle_key=key).exclude(stage="cancelled").count()
                await log_event(o, actor, "bundled",
                                f"집운 묶음 {key}" + (f" 에 합류 — 같은 고객 주문 {n}건을 한 번에 보냄" if n > 1 else " 새로 엶") + run_suffix(run),
                                {**run_tag(run), "bundle_key": key}, run)
        except Exception as e:
            logger.warning(f"집운 묶음 실패: {o.code} {type(e).__name__}")
        await log_event(o, actor, "collected", f"{m} 주문 수집 — {line['product_name'][:60]} ×{line['quantity']} ({line['market_status']}){run_suffix(run)}", {
            **run_tag(run), "code": o.code, "market": line["market"], "line_no": line["line_no"], "order_no": line["order_no"], "market_status": line["market_status"],
            "confirmed": line["confirmed"], "quantity": line["quantity"], "total_price": line["total_price"],
            "receiver": {"name": mask_name(line["receiver_name"]), "phone": mask_phone(line["phone"]), "zip": line["zip"]},
        }, run)
        if o.claim_type:
            await _log_claim(o, actor, run, None)
        if o.stage != "cancelled":
            await run_pccc_check(o, actor, "새 주문", run)
        return "created"

    # 쿠팡은 가끔 같은 주문의 수취인·통관부호·전화를 빈칸으로 준다(11-10 17:41~ 관찰, 다음 수집엔 다시 채워 옴).
    # 빈 값으로 덮으면 통관부호가 '없음'이 되고 홈에 '고객 연락 필요'가 뜬다 → 이미 있는 값은 지키고 수취인 변경으로 보지 않는다.
    # 네이버는 구매확정(PURCHASE_DECIDED) 뒤 주문 조회에서 통관부호를 빼고 준다(11-11 OR-261105-0001 관찰).
    # 그래서 칸마다 따로 본다: 새 값이 비었는데 저장된 값이 있으면 저장된 값을 지킨다.
    # 끝난 주문(배송완료·구매확정·취소)은 수취인·통관 정보를 아예 바꾸지 않고 통관부호 재검증도 하지 않는다.
    finished = fields.get("stage") in ("done", "cancelled") or o.stage in ("done", "cancelled")
    blank_all = not (line["pccc"] or line["receiver_name"] or line["phone"])
    if (finished or blank_all) and (o.pccc_enc or o.receiver_name):
        fields.pop("receiver_name", None)
        fields.pop("receiver_hash", None)
        fields.pop("raw_enc", None)
        secret = {}
        fp = o.receiver_hash
    else:
        for key, val in (("pccc_enc", line["pccc"]), ("receiver_phone_enc", line["phone"]), ("receiver_address_enc", line["address"])):
            if not val and getattr(o, key):
                secret.pop(key, None)
        if not line["receiver_name"] and o.receiver_name:
            fields.pop("receiver_name", None)
        if not line["pccc"] and o.pccc_enc:   # 통관부호만 빠진 경우 — 저장값으로 지문을 다시 만든다
            fp = receiver_fingerprint(_dec(o.pccc_enc), line["receiver_name"] or o.receiver_name or "",
                                      line["phone"] or _dec(o.receiver_phone_enc) or "", line["zip"] or o.receiver_zip or "")
            fields["receiver_hash"] = fp

    # 11번가 배송중(SHIPPING) 등 일부 상태별 목록은 상품명·상품번호·판매자코드·주문일·금액 칸을 빼고 준다(12-19 19:06 OR-261216-0004 관찰 — 발송처리 뒤 수집에서 모두 빈칸으로 덮임).
    # 새 값이 비었는데 저장된 값이 있으면 저장된 값을 지킨다 (배송 기한 ship_due_at 은 정당하게 비워질 수 있어 제외).
    for key in ("ordered_at", "paid_at", "product_name", "option_name", "seller_code", "market_product_id", "market_option_id", "unit_price", "total_price"):
        if key in fields and fields[key] in (None, "") and getattr(o, key) not in (None, ""):
            fields.pop(key)
    # 단계 = 마켓 상태만이 아니라 타오바오 구매 기록·클레임까지 보고 정한다 (decide_stage)
    # 11번가 통관부호 미입력(-3215)으로 마켓 발주확인을 못 보내 AGC 에서만 확인 처리한 주문 — 수집이 결제완료(PAID)로 보여도 확인 상태를 되돌리지 않는다 (2026-12-19 사용자)
    if o.market == "11st" and o.confirmed and o.market_status == "PAID" and fields.get("market_status") == "PAID":
        fields["confirmed"] = True
    fields["stage"] = decide_stage(fields["stage"], _claim_cancelled(o), await has_purchase(o.id))
    diff = {k: [_fmt(getattr(o, k)), _fmt(fields[k])] for k in TRACKED if k in fields and getattr(o, k) != fields[k]}
    claim_before = (o.claim_type, o.claim_status)
    receiver_changed = o.receiver_hash != fp
    for k, v in {**fields, **secret}.items():
        setattr(o, k, v)
    if line["pccc"] and "pccc_enc" in secret:   # 마켓이 준 값이면 Auto — 직접 넣은 값(2)도 마켓 값으로 덮이면 1
        o.pccc_input = 1
    await o.save()
    if line["market"] == "shop":
        await _shop_decided(o, line, actor, run)
        await shop_settle_fill(o, (line.get("raw") or {}).get("provider"))
    elif line["market"] in MARKET_DECIDED:
        await market_decided_fill(o, actor, run)
    if not diff and not receiver_changed:
        return "same"
    data = {**run_tag(run), "diff": diff}
    if receiver_changed:
        data["receiver_now"] = {"name": mask_name(line["receiver_name"]), "phone": mask_phone(line["phone"]), "zip": line["zip"]}
    names = {"market_status": "상태", "confirmed": "발주확인", "stage": "단계", "quantity": "수량", "total_price": "금액",
             "claim_type": "클레임", "claim_status": "클레임 상태"}
    parts = [f"{names[k]} {a}→{b}" for k, (a, b) in diff.items() if k in names]
    if receiver_changed:
        parts.append("수취인·통관 정보 바뀜")
    await log_event(o, actor, "changed", f"{m} 주문 변경 — " + ", ".join(parts or ["세부 정보"]) + run_suffix(run), data, run)
    if (o.claim_type, o.claim_status) != claim_before and o.claim_type:
        await _log_claim(o, actor, run, claim_before)
    # 마켓에서 발주확인이 된 걸 수집으로 알게 됨 (AGC 발주확인 버튼으로 보낸 게 아님) — 단계가 보이게 따로 남긴다
    if diff.get("confirmed", [None, None])[1] is True:
        await log_event(o, actor, "market_confirmed", f"{m} 발주확인됨 — 마켓에서 확인 (수집으로 감지, AGC 에서 보낸 것 아님)", {
            "step": "발주확인", "stage": "receive", "source": f"{line['market']}_api", "detected_by": "collect",
            "status": {"from": diff.get("market_status", [o.market_status, o.market_status])[0], "to": line["market_status"]},
        }, run)
    if receiver_changed and o.stage != "cancelled":
        await run_pccc_check(o, actor, "수취인·통관 정보 바뀜", run)
    return "changed"


# ------------------------------------------------------------ 클레임 (취소·반품·교환) — 2026-10-27
async def _log_claim(o: MarketOrder, actor: dict, run, before, extra: dict | None = None) -> None:
    """새 클레임·클레임 상태 변화 = OrderEvent(kind=claim). 주문 접수 화면 알림이 이 기록을 본다."""
    m = MARKET_LABEL[o.market]
    label = CLAIM_LABEL.get(o.claim_type or "", o.claim_type or "")
    done = (extra or {}).get("done")
    head = f"{label} 완료" if done else f"{label} {o.claim_status or ''}".strip()
    await log_event(o, actor, "claim", f"{m} 클레임 — {head}" + (f" ({o.claim_reason})" if o.claim_reason else "") + run_suffix(run), {
        **run_tag(run), "claim_type": o.claim_type, "claim_status": o.claim_status, "claim_at": _fmt(o.claim_at),
        "claim_reason": o.claim_reason, "done": bool(done), "stage": o.stage, "detail": extra or None,
        "before": {"claim_type": before[0], "claim_status": before[1]} if before else None,
    }, run)


def _coupang_claim_reason(rc: dict) -> tuple[str, dict]:
    """사람이 읽는 사유 + 기록용 원본 사유. 판매자 취소(파트너 API 강제 취소)는 '판매자 취소'로 앞에 붙인다."""
    c1, c2 = rc.get("cancelReasonCategory1") or "", rc.get("cancelReasonCategory2") or ""
    reason = rc.get("cancelReason") or rc.get("reasonCodeText") or ""
    by = "판매자 취소" if ("파트너" in reason or "판매자" in reason) else ("고객 요청" if rc.get("requesterName") else "")
    text = " · ".join(x for x in (by, c2 or c1) if x) or reason or None
    return text, {"category1": c1, "category2": c2, "reason": reason, "reason_code": rc.get("reasonCode"),
                  "receipt_id": rc.get("receiptId"), "receipt_type": rc.get("receiptType"), "receipt_status": rc.get("receiptStatus")}


async def apply_coupang_claims(start: datetime, end: datetime, actor: dict, run, order_no: str | None = None) -> int:
    """쿠팡 반품/취소 요청 목록 → 해당 주문 줄에 클레임 표시. 반환: 바뀐 주문 줄 수.
    - CANCEL (cancelType=CANCEL): 결제완료에서 바로 취소 → 취소, 단계 취소
    - STOP_SHIPPING (RU) · RETURN (UC): 요청 — 단계는 그대로 (판매자 처리 필요)
    - DONE (CC, 완료): returnItems.releaseStatus=S(출고중지완료 = 출고 전) → 취소 완료, 아니면 반품 완료 · 단계 취소
    order_no 를 주면 그 주문만."""
    receipts = await mc.coupang_claims(start, end)
    changed = 0
    for rc in receipts:
        if order_no and str(rc.get("orderId") or "") != order_no:
            continue
        kind = rc.get("_claim") or "RETURN"
        rstatus = str(rc.get("receiptStatus") or rc.get("_status") or "") or None
        at = _dt(rc.get("createdAt"))
        reason, reason_raw = _coupang_claim_reason(rc)
        for it in rc.get("returnItems") or [{}]:
            if kind == "DONE":
                ctype = "CANCEL" if str(it.get("releaseStatus") or "") == "S" else "RETURN"
            else:
                ctype = kind
            done = kind in ("CANCEL", "DONE")
            qs = MarketOrder.filter(market="coupang", order_no=str(rc.get("orderId") or ""))
            if it.get("vendorItemId"):
                qs = qs.filter(market_option_id=str(it["vendorItemId"]))
            for o in await qs:
                before = (o.claim_type, o.claim_status)
                if before == (ctype, rstatus) and o.claim_reason == reason and (not done or o.stage == "cancelled"):
                    continue
                o.claim_type, o.claim_status, o.claim_at, o.claim_reason = ctype, rstatus, at or o.claim_at, reason
                fields = ["claim_type", "claim_status", "claim_at", "claim_reason", "updated_at"]
                if done and o.stage != "cancelled":
                    o.stage = "cancelled"
                    fields.append("stage")
                await o.save(update_fields=fields)
                await _log_claim(o, actor, run, before, {**reason_raw, "release_status": it.get("releaseStatus"), "done": done})
                changed += 1
    return changed


# ------------------------------------------------------------ 쿠팡 실제 정산액 (매출내역) — 2026-10-27
REVENUE_EVERY = timedelta(hours=6)       # 자동 수집 5분마다 부르지 않게 — 수동 수집이면 바로
REVENUE_DAYS = 28                        # 쿠팡 매출내역은 조회 구간이 '1개월 미만'이어야 한다 — 31일은 달에 따라 400(2026-12-05부터 실패) → 28일
_revenue_last: dict = {"at": None}


def _d(v):
    """'2026-11-12' → date (없거나 이상하면 None)."""
    try:
        return datetime.fromisoformat(str(v)[:10]).date() if v else None
    except ValueError:
        return None


_naver_settle_last = {"at": None}


async def apply_naver_settle(actor: dict, run, force: bool = False) -> int:
    """네이버 구매확정 주문의 정산 예정일·완료일·정산액 (2026-11-11). 건별 정산 내역(GET /v1/pay-settle/settle/case)을
    상품주문번호로 한 건씩 본다 — 정산 완료 전인 구매확정 주문만. 1시간에 한 번. 반환: 바뀐 줄 수."""
    now = datetime.now(timezone.utc)
    if not force and _naver_settle_last["at"] and now - _naver_settle_last["at"] < REVENUE_EVERY:
        return 0
    _naver_settle_last["at"] = now
    changed = 0
    for i, o in enumerate(await MarketOrder.filter(market="naver", is_test=False, market_status="PURCHASE_DECIDED", settle_paid_on__isnull=True)):
        if i:
            await asyncio.sleep(0.5)   # 건별 조회를 연달아 부르면 429 — 간격을 둔다 (2026-12-28)
        try:
            data = await mc.naver_settle_case(o.line_no)
        except mc.MarketApiError as e:
            logger.info(f"네이버 정산 조회 실패: {o.code} {str(e)[:120]}")
            continue
        el = next((e for e in data if e.get("productOrderType") == "PROD_ORDER" and e.get("settleType") == "NORMAL_SETTLE_ORIGINAL"), None)
        if not el:
            continue
        exp, paid, basis = _d(el.get("settleExpectDate")), _d(el.get("settleCompleteDate")), _d(el.get("settleBasisDate"))
        amt = el.get("settleExpectAmount")
        amt = int(amt) if amt is not None else o.settlement_actual
        if (o.settlement_date, o.settle_paid_on, o.settle_recognized_on, o.settlement_actual) == (exp, paid, basis, amt):
            continue
        o.settlement_date, o.settle_paid_on, o.settle_recognized_on, o.settlement_actual = exp, paid, basis, amt
        await o.save(update_fields=["settlement_date", "settle_paid_on", "settle_recognized_on", "settlement_actual", "updated_at"])
        if paid:
            await log_event(o, actor, "settled", f"네이버 정산 완료 — {amt:,}원 ({paid})" + run_suffix(run),
                            {**run_tag(run), "settlement": amt, "settle_paid_on": str(paid), "source": "naver_settle_case"}, run)
        changed += 1
    return changed


async def apply_coupang_revenue(actor: dict, run, force: bool = False) -> int:
    """구매확정 등으로 매출 인식된 쿠팡 주문의 실제 정산액을 주문 줄에 붙인다. 반환: 바뀐 줄 수."""
    now = datetime.now(timezone.utc)
    if not force and _revenue_last["at"] and now - _revenue_last["at"] < REVENUE_EVERY:
        return 0
    _revenue_last["at"] = now
    today = now.astimezone(KST).date()
    rows = await mc.coupang_revenue((today - timedelta(days=REVENUE_DAYS)).isoformat(), (today - timedelta(days=1)).isoformat())
    sums: dict[tuple, dict] = {}
    for r in rows:
        for it in r.get("items") or []:
            key = (str(r.get("orderId") or ""), str(it.get("vendorItemId") or ""))
            s = sums.setdefault(key, {"amount": 0, "date": r.get("settlementDate") or r.get("recognitionDate"),
                                      "recognized": r.get("recognitionDate"), "final": r.get("finalSettlementDate")})
            s["amount"] += _units(it.get("settlementAmount"))
    changed = 0
    for (order_no, item_id), s in sums.items():
        qs = MarketOrder.filter(market="coupang", order_no=order_no)
        if item_id:
            qs = qs.filter(market_option_id=item_id)
        for o in await qs:
            rec, fin = _d(s.get("recognized")), _d(s.get("final"))
            if o.settlement_actual == s["amount"] and o.settle_recognized_on == rec and o.settle_final_on == fin:
                continue
            before = o.settlement_actual
            o.settlement_actual = s["amount"]
            o.settlement_date = _d(s["date"]) or o.settlement_date
            o.settle_recognized_on = rec or o.settle_recognized_on
            o.settle_final_on = fin or o.settle_final_on
            await o.save(update_fields=["settlement_actual", "settlement_date", "settle_recognized_on", "settle_final_on", "updated_at"])
            if before == s["amount"]:
                continue
            await log_event(o, actor, "settled", f"쿠팡 정산액 확인 — {s['amount']:,}원" + run_suffix(run), {
                **run_tag(run), "settlement": {"from": before, "to": s["amount"]}, "settlement_date": s["date"], "source": "coupang_revenue_history",
            }, run)
            changed += 1
    return changed


# ------------------------------------------------------------ 한 주문만 다시 보기 · 발주확인 시각
async def refresh_order(o: MarketOrder, actor: dict, reason: str) -> MarketOrder:
    """이 주문 하나만 마켓에서 바로 다시 받아 저장한다 (바뀐 게 있으면 changed · market_confirmed 기록).
    마켓에서 바로 한 발주확인을 AGC 가 아직 모를 때 — 예: 타오바오 구매 등록 직전."""
    if o.market == "coupang":
        try:
            box = await mc.coupang_ordersheet(o.ship_unit_no)
        except mc.MarketApiError as e:
            # 쿠팡은 취소·반품된 발주서를 400 "해당 주문이 취소 또는 반품되었습니다." 로 돌려준다 → 취소로 바꾸고 사유 보강
            if "취소 또는 반품" not in str(e):
                raise
            await mark_coupang_gone(o, actor, str(e))
            return await MarketOrder.get(id=o.id)
        lines = parse_coupang(box) if box else []
    elif o.market == "shop":
        row = await so.shop_order(o.order_no)
        lines = so.parse_shop(row) if row else []
    else:
        items = await mc.naver_product_orders([o.ship_unit_no])
        lines = [ln for it in items for ln in parse_naver(it)]
    for ln in lines:
        if ln["line_no"] == o.line_no:
            await upsert_line(ln, actor, None)
    fresh = await MarketOrder.get(id=o.id)
    logger.info(f"주문 다시 보기: order_id={o.id} reason={reason} confirmed={fresh.confirmed}")
    return fresh


async def mark_coupang_gone(o: MarketOrder, actor: dict, message: str) -> None:
    """발주서 조회가 '취소 또는 반품되었습니다' 를 줄 때 — 단계 취소 + 반품/취소 목록에서 사유를 찾아 채운다."""
    if o.stage != "cancelled":
        before = (o.claim_type, o.claim_status)
        o.stage = "cancelled"
        o.claim_type = o.claim_type or "CANCEL"
        o.claim_status = o.claim_status or "CANCELED_OR_RETURNED"
        await o.save(update_fields=["stage", "claim_type", "claim_status", "updated_at"])
        await _log_claim(o, actor, None, before, {"done": True, "source": "coupang_ordersheet", "message": message[:200]})
    now = datetime.now(timezone.utc)
    since = max((o.paid_at or o.ordered_at or now) - timedelta(days=1), now - MAX_RANGE)
    try:
        await apply_coupang_claims(since, now, actor, None, order_no=o.order_no)
    except mc.MarketApiError as e:
        logger.warning(f"쿠팡 취소 사유 보강 실패: order_id={o.id} {str(e)[:200]}")


async def confirmed_at(o: MarketOrder) -> datetime | None:
    """발주확인된 시각 — AGC 가 보낸 기록(market_confirmed)이나 수집으로 알게 된 기록 중 가장 이른 것.
    수집으로 알게 된 경우는 '알게 된 시각'이라 실제보다 늦을 수 있다."""
    times = []
    for e in await OrderEvent.filter(order_id=o.id, kind__in=["market_confirmed", "changed"]).order_by("id"):
        d = e.data or {}
        if e.kind == "changed" and (d.get("diff") or {}).get("confirmed", [None, None])[1] is not True:
            continue
        times.append(_dt(d.get("occurred_at")) or e.created_at)
    return min(times) if times else None


# ------------------------------------------------------------ 수집
async def _default_range(market: str, now: datetime) -> tuple[datetime, datetime]:
    last = await OrderSyncRun.filter(market=market, ok=True).order_by("-range_to").first()
    start = (last.range_to - OVERLAP) if last else now - FIRST_RANGE
    return max(start, now - MAX_RANGE), now


async def refresh_coupang_open(actor: dict, run) -> int:
    """아직 안 끝난 쿠팡 주문을 묶음배송번호로 한 건씩 다시 읽는다 (2026-11-06).
    발주서 목록 조회는 결제완료·상품준비중(ACCEPT·INSTRUCT)만 보므로, 송장을 올린 뒤
    배송지시·배송중·배송완료(DEPARTURE·DELIVERING·FINAL_DELIVERY)로 바뀐 걸 AGC 가 못 따라갔다
    (11-04~05 배송완료된 차파이·미닛메이드가 AGC 에서 상품준비중으로 남음). 반환: 바뀐 줄 수."""
    changed, seen = 0, set()
    rows = await MarketOrder.filter(market="coupang", stage__in=["received", "processing"]).exclude(market_status="ACCEPT")
    for o in rows:
        if not o.ship_unit_no or o.ship_unit_no in seen:
            continue
        seen.add(o.ship_unit_no)
        try:
            box = await mc.coupang_ordersheet(o.ship_unit_no)
        except Exception as e:   # 취소·반품된 건은 400 — 클레임 수집이 따로 처리
            logger.info(f"쿠팡 발주서 단건 실패: {o.code} {str(e)[:120]}")
            continue
        if not box:
            continue
        for ln in parse_coupang(box):
            if await upsert_line(ln, actor, run) == "changed":
                changed += 1
    return changed


async def refresh_naver_open(actor: dict, run, skip_ids: set[str] | None = None) -> int:
    """아직 안 끝난 네이버 주문을 상품주문번호로 다시 읽는다 (2026-11-10).
    변경 목록(last-changed-statuses)에 배송완료(DELIVERED)가 빠지는 경우가 있어, 11-04·11-07 배송완료된
    3건이 AGC 에서 배송중으로 남았다. 한 번에 300건씩 조회하므로 가볍다. 반환: 바뀐 줄 수."""
    rows = await MarketOrder.filter(market="naver", stage__in=["received", "processing"]).values_list("line_no", flat=True)
    ids = [i for i in dict.fromkeys(rows) if i and i not in (skip_ids or set())]
    if not ids:
        return 0
    changed = 0
    for it in await mc.naver_product_orders(ids):
        for ln in parse_naver(it):
            if await upsert_line(ln, actor, run) == "changed":
                changed += 1
    return changed


async def collect_market(market: str, auth: dict | None, trigger: str = "manual", since: datetime | None = None) -> OrderSyncRun:
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail="알 수 없는 마켓입니다.")
    lock = _locks[market]
    if lock.locked():
        raise HTTPException(status_code=409, detail=f"{MARKET_LABEL[market]} 주문을 이미 가져오는 중입니다.")
    async with lock:
        now = datetime.now(timezone.utc)
        start, end = await _default_range(market, now)
        if since is not None:
            start = max(since, now - MAX_RANGE)
        actor = actor_of(auth, trigger)
        run = await OrderSyncRun.create(market=market, trigger=trigger, actor_user_id=actor["actor_user_id"], range_from=start, range_to=end)
        try:
            if market == "shop":
                lines = [ln for row in await so.shop_orders_since(start, end) for ln in so.parse_shop(row)]
            elif market == "naver":
                ids = await mc.naver_changed_product_order_ids(start, end)
                items = await mc.naver_product_orders(ids) if ids else []
                lines = [ln for it in items for ln in parse_naver(it)]
            elif market == "11st":   # 상태별 목록 — 최근 7일을 매번 다시 읽어 상태 변화를 따라간다 (읽기 전용)
                items = await ec.orders(min(start, end - ELEVENST_LOOKBACK), end)
                lines = [ln for it in items for ln in parse_11st(it)]
                lines = list({ln["line_no"]: ln for ln in lines}.values())   # 같은 줄은 나중 단계가 이긴다
            else:
                boxes = await mc.coupang_ordersheets(start, end)
                lines = [ln for b in boxes for ln in parse_coupang(b)]
            run.fetched = len(lines)
            for ln in lines:
                r = await upsert_line(ln, actor, run)
                if r == "created":
                    run.created += 1
                elif r == "changed":
                    run.changed += 1
            if market == "naver":    # 변경 목록에 배송완료가 빠질 때가 있다 → 안 끝난 주문 다시 읽기
                run.changed += await refresh_naver_open(actor, run, {ln["line_no"] for ln in lines})
                try:   # 구매확정 주문의 정산 예정·완료 (실패해도 수집은 성공)
                    run.changed += await apply_naver_settle(actor, run, force=trigger != "poller")
                except mc.MarketApiError as e:
                    logger.warning(f"네이버 정산 실패: run={run.id} {str(e)[:200]}")
            if market == "11st":
                run.changed += await apply_11st_claims(min(start, end - ELEVENST_LOOKBACK), end, actor, run)
            if market == "coupang":   # 송장 올린 뒤 상태(배송중·배송완료)는 발주서 목록 조회에 안 나온다 → 한 건씩
                run.changed += await refresh_coupang_open(actor, run)
            if market == "coupang":   # 취소·반품 요청은 발주서 목록에 안 나온다 → 따로
                run.changed += await apply_coupang_claims(start, end, actor, run)
                try:   # 실제 정산액 — 실패해도 주문 수집은 성공으로 둔다
                    run.changed += await apply_coupang_revenue(actor, run, force=trigger != "poller")
                except mc.MarketApiError as e:
                    logger.warning(f"쿠팡 매출내역 실패: run={run.id} {str(e)[:200]}")
            run.ok = True
        except (mc.MarketApiError, HTTPException) as e:
            run.ok, run.error = False, (e.detail if isinstance(e, HTTPException) else str(e))[:1000]
            logger.warning(f"주문 수집 실패: market={market} run={run.id} {run.error}")
        except Exception as e:
            run.ok, run.error = False, f"처리 중 오류 ({type(e).__name__})"
            logger.exception(f"주문 수집 오류: market={market} run={run.id}")
        run.finished_at = datetime.now(timezone.utc)
        await run.save()
        return run


async def order_poll_loop() -> None:
    """ORDER_POLL_MINUTES 마다 두 마켓 주문을 가져온다. 0 이면 돌지 않는다 (운영은 5분 — 2026-10-25)."""
    if POLL_MINUTES <= 0:
        return
    while True:
        await asyncio.sleep(POLL_MINUTES * 60)
        for m in MARKETS:
            try:
                await collect_market(m, None, "poller")
            except HTTPException:
                pass       # 이미 수집 중
            except Exception:
                logger.exception(f"주문 자동 수집 실패: {m}")
        try:   # 출고된 집운 기록의 통관 진행 (H B/L) — 자사몰 고객 화면 통관 단계
            from services.order.customs import refresh_customs
            await refresh_customs()
        except Exception:
            logger.exception("통관 진행 조회 실패")
        try:   # 국내 배송 기록 — 마켓 발송처리 · 배송 조회 (tracker.delivery, 송장마다 30분에 한 번) (2026-11-03)
            from services.order.domestic_service import refresh_domestic
            await refresh_domestic()
        except Exception:
            logger.exception("국내 배송 조회 실패")
        try:   # 집운 묶음 상태 — 취소 반영 · 출고 · 완료 (2026-11-16)
            from services.order.bundle_service import sync_all as bundle_sync
            await bundle_sync()
        except Exception:
            logger.exception("집운 묶음 다시 계산 실패")
        try:   # FIN 지출 원장 — 바뀐 줄만 · 지난번 실패분 다시 (2026-10-30)
            from services.finance.fin_expense import sync_all
            await sync_all()
        except Exception:
            logger.exception("FIN 지출 보내기 실패")


# ------------------------------------------------------------ 조회
def run_dict(r: OrderSyncRun | None) -> dict | None:
    if not r:
        return None
    return {"id": r.id, "market": r.market, "trigger": r.trigger, "actor_user_id": r.actor_user_id,
            "range_from": r.range_from.isoformat(), "range_to": r.range_to.isoformat(),
            "started_at": r.created_at.isoformat(), "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "fetched": r.fetched, "created": r.created, "changed": r.changed, "checked": r.checked, "ok": r.ok, "error": r.error}


def _short_address(addr: str) -> str:
    parts = addr.split()
    return " ".join(parts[:2]) + (" …" if len(parts) > 2 else "")


# ------------------------------------------------------------ 금액 — 총액 · 할인(부담 주체) · 고객 결제 · 수수료 · 정산 (2026-10-27)
def _units(v) -> int:
    """쿠팡 금액 {'units': 18400, 'nanos': 0} · 숫자 · None → 정수 원."""
    if isinstance(v, dict):
        return int(v.get("units") or 0)
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _coupang_fee_rate() -> float:
    from core.pricing_config import DEFAULT_FEE_RATES, Platform
    r = DEFAULT_FEE_RATES[Platform.COUPANG]
    return float(r["platform_fee_rate"]) + float(r["payment_fee_rate"] or 0)


def amount_of(o: MarketOrder, raw: dict | None) -> dict | None:
    """마켓 원본에서 금액 칸을 만든다 (저장된 raw 만 씀, 새 호출 없음).
    total 판매가(총액) · discount 할인 합계 · discount_market 마켓 부담 · discount_seller 판매자 부담(우리 몫이 깎임)
    · paid 고객 결제 · fee 수수료 · fee_detail [{label, amount}] · settlement 정산 예정 · estimated (수수료율로 계산했으면 true)"""
    if not raw:
        return None
    if o.market == "shop":   # 자사몰 — 할인 없음, 결제 수수료 1% 추정 (카카오페이·네이버페이)
        from core.pricing_config import DEFAULT_FEE_RATES, Platform
        rate = float(DEFAULT_FEE_RATES[Platform.SHOP]["payment_fee_rate"])
        total = o.total_price or 0
        fee = round(total * rate / 100)
        return {"total": total, "discount": 0, "discount_market": 0, "discount_seller": 0, "paid": total, "fee": fee,
                "fee_detail": [{"label": "결제", "amount": fee}], "fee_rate": rate, "settlement": total - fee,
                "estimated": True, "actual": False}
    if o.market == "naver":
        po = raw.get("productOrder") or {}
        total = _units(po.get("totalProductAmount"))
        discount = _units(po.get("productDiscountAmount")) + _units(po.get("deliveryDiscountAmount"))
        seller = _units(po.get("sellerBurdenProductDiscountAmount")) + _units(po.get("sellerBurdenStoreDiscountAmount"))
        fees = [("결제", _units(po.get("paymentCommission"))), ("쇼핑연동", _units(po.get("knowledgeShoppingSellingInterlockCommission"))),
                ("판매", _units(po.get("saleCommission"))), ("채널", _units(po.get("channelCommission")))]
        fees = [(k, v) for k, v in fees if v]
        settle = po.get("expectedSettlementAmount")
        return {"total": total, "discount": discount, "discount_market": max(0, discount - seller), "discount_seller": seller,
                "paid": _units(po.get("totalPaymentAmount")), "fee": sum(v for _, v in fees),
                "fee_detail": [{"label": k, "amount": v} for k, v in fees], "fee_rate": None,
                "settlement": _units(settle) if settle is not None else None, "estimated": False, "actual": False}
    if o.market == "11st":   # 11번가 — 주문 금액 · 결제 금액만 (수수료 · 정산 예정은 정산 API 확인 뒤)
        total = _units(_pick(raw, "ordAmt")) or (o.total_price or 0)
        paid = _units(_pick(raw, "ordPayAmt")) or total
        # 원본에 부담 주체가 있다: tmallDscPrc = 11번가 부담 할인, sellerDscPrc = 판매자 부담 할인 (2026-12-19 OR-261216-0004: 3,780 전부 11번가 부담)
        seller = _units(_pick(raw, "sellerDscPrc")) + _units(_pick(raw, "basicDscSellerDfrmAmt")) + _units(_pick(raw, "moCpnDscSellerDfrmAmt"))
        market = _units(_pick(raw, "tmallDscPrc"))
        disc = max(0, total - paid) or (market + seller)
        # 부담 칸이 없으면 어느 쪽으로도 넣지 않는다 (판매자 부담으로 보던 동작 제거, 2026-12-29)
        # 11번가 부담 할인의 20% 는 정산 예정(stlPlnAmt)에 이미 빠져 있다: totSelFee = 판매가×15% − 할인×80%, stlPlnAmt = 판매가 − 할인 − totSelFee
        # (2026-12-29 주문 7건 1원까지 일치 · 11번가 판매자 FAQ 364 '할인금액의 최대 20%만 판매자 부담') → 이익 계산에서 할인을 또 빼지 않는다
        fee = _units(_pick(raw, "totSelFee")) or None   # 11번가 수수료 · 정산 예정금액은 주문 응답에 같이 온다 (정산 API 확정 전 예정값)
        stl = _pick(raw, "stlPlnAmt")
        return {"total": total, "discount": disc, "discount_market": market, "discount_seller": seller, "paid": paid, "fee": fee,
                "fee_detail": [{"label": "판매", "amount": fee}] if fee else [], "fee_rate": None,
                "settlement": _units(stl) if stl not in (None, "") else None, "estimated": True, "actual": False}
    # 쿠팡 — 발주서 orderItems 중 이 줄(vendorItemId). 정산 예정은 발주서에 없어 수수료율로 추정, 매출내역이 오면 실제 값
    items = raw.get("orderItems") or []
    oi = next((x for x in items if str(x.get("vendorItemId")) == str(o.market_option_id)), items[0] if items else {})
    total = _units(oi.get("orderPrice"))
    discount = _units(oi.get("discountPrice"))
    market = _units(oi.get("coupangDiscount"))
    seller = _units(oi.get("instantCouponDiscount")) + _units(oi.get("downloadableCouponDiscount"))
    rate = _coupang_fee_rate()
    fee = round(total * rate / 100)
    actual = o.settlement_actual is not None
    return {"total": total, "discount": discount, "discount_market": market, "discount_seller": seller,
            "paid": total - discount, "fee": fee, "fee_detail": [], "fee_rate": rate,
            "settlement": o.settlement_actual if actual else total - fee - seller, "estimated": not actual, "actual": actual}


async def add_auto_memo(o: MarketOrder, key: str, text: str, by: str = "auto") -> bool:
    """비고(자동 기입) 한 줄 — 같은 key 면 내용만 갈아 끼운다. 사람이 적는 memo_manual 과 섞지 않는다 (2026-12-19)."""
    rows = [r for r in (o.memo_auto or []) if r.get("key") != key]
    rows.append({"key": key, "text": text, "at": datetime.now(timezone.utc).isoformat(), "by": by})
    o.memo_auto = rows
    await o.save(update_fields=["memo_auto", "updated_at"])
    return True


async def clear_auto_memo(o: MarketOrder, key: str) -> bool:
    rows = [r for r in (o.memo_auto or []) if r.get("key") != key]
    if len(rows) == len(o.memo_auto or []):
        return False
    o.memo_auto = rows
    await o.save(update_fields=["memo_auto", "updated_at"])
    return True

def order_dict(o: MarketOrder) -> dict:
    phone, pccc, contact = _dec(o.receiver_phone_enc), _dec(o.pccc_enc), _dec(o.contact_phone_enc)
    from services.order.pccc import mask_pccc
    return {
        "id": o.id, "code": o.code, "market": o.market, "line_no": o.line_no, "order_no": o.order_no, "ship_unit_no": o.ship_unit_no,
        "market_status": o.market_status, "confirmed": o.confirmed, "stage": o.stage, "is_test": o.is_test,
        "claim_type": o.claim_type, "claim_status": o.claim_status, "claim_at": _fmt(o.claim_at),
        "claim_reason": o.claim_reason,
        "ordered_at": _fmt(o.ordered_at), "paid_at": _fmt(o.paid_at), "ship_due_at": _fmt(o.ship_due_at),
        "product_name": o.product_name, "option_name": o.option_name, "seller_code": o.seller_code,
        "market_product_id": o.market_product_id, "market_option_id": o.market_option_id,
        "quantity": o.quantity, "unit_price": o.unit_price, "total_price": o.total_price,
        "receiver": {"name": mask_name(o.receiver_name or ""), "phone": mask_phone(phone) if phone else None,
                     "contact_phone": mask_phone(contact) if contact else None,
                     "zip": o.receiver_zip, "address": _short_address(_dec(o.receiver_address_enc)) or None,
                     "pccc": mask_pccc(pccc) if pccc else None},
        "pccc_status": o.pccc_status, "pccc_message": o.pccc_message,
        "pccc_checked_at": _fmt(o.pccc_checked_at), "pccc_valid_to": o.pccc_valid_to.isoformat() if o.pccc_valid_to else None,
        "last_synced_at": _fmt(o.last_synced_at), "created_at": o.created_at.isoformat(),
        "amount": amount_of(o, json.loads(_dec(o.raw_enc) or "null")),
        "settlement_date": o.settlement_date.isoformat() if o.settlement_date else None,
        "settle": settle_info(o),
        "bundle_key": o.bundle_key,
        "memo_manual": o.memo_manual, "memo_auto": o.memo_auto or [], "pccc_input": o.pccc_input,
    }


def _is_fast(o: MarketOrder, amount: int | None) -> bool:
    """쿠팡 빠른정산 방식 대상 — 켜져 있고, 구매확정일(매출인식일)이 FAST_SETTLE_SINCE 이후이며 정산액이 있는 주문."""
    return bool(FAST_SETTLE_ENABLED and amount is not None and o.settle_recognized_on and o.settle_recognized_on >= FAST_SETTLE_SINCE)


def _fast90(o: MarketOrder, amount: int, stage: str) -> dict:
    """쿠팡 빠른정산 90% (예상) 상세 — 구매확정(매출인식) 다음 날 정산대상액의 90%(내림)가 셀러월렛에 먼저 들어오고,
    나머지 10%는 마지막 지급일(최종 정산일)에 지급. 쿠팡 API 에 선지급 정보가 없어 계산값(입금 확인 아님).
    state: scheduled(입금 예정일 전 · stage decided) · received(예정일 지남 · stage paid90) · settled(잔액까지 끝 · stage paid)."""
    fast_amt = amount * FAST_SETTLE_RATE_PCT // 100
    expected = o.settle_recognized_on + timedelta(days=FAST_SETTLE_LAG_DAYS)
    state = {"paid": "settled", "paid90": "received"}.get(stage, "scheduled")
    due = o.settle_final_on or o.settlement_date
    return {"amount": fast_amt, "expected_on": expected.isoformat(), "state": state,
            "balance": amount - fast_amt, "balance_due_on": due.isoformat() if due else None, "estimated": True}


def settle_info(o: MarketOrder) -> dict | None:
    """완료 주문의 정산 단계 (2026-11-11) — 배송완료 → 구매확정 → (쿠팡) 정산 70% 또는 90% → 정산완료.
    stage: delivered(구매확정 대기) · decided(정산 대기) · paid70(쿠팡 30% 유보 대기) · paid90(쿠팡 빠른정산 90% 입금 예상 · 잔액 10% 대기, 2026-12-11) · paid(끝)
    쿠팡은 매출내역의 지급예정일·유보액 지급예정일이 지났는지로, 네이버는 건별 정산의 완료일로 본다.
    쿠팡 빠른정산(FAST_SETTLE_SINCE 이후 구매확정분)은 구매확정 다음 날부터 paid90, 마지막 지급일(최종 정산일)이 되면 paid. 그 외는 기존 70/30 주정산."""
    if o.stage != "done" or o.is_test:
        return None
    today = datetime.now(KST).date()
    amount = o.settlement_actual
    out = {"recognized_on": o.settle_recognized_on.isoformat() if o.settle_recognized_on else None,
           "due_on": o.settlement_date.isoformat() if o.settlement_date else None,
           "final_on": o.settle_final_on.isoformat() if o.settle_final_on else None,
           "paid_on": o.settle_paid_on.isoformat() if o.settle_paid_on else None, "amount": amount}
    if o.market == "coupang":
        if amount is None:
            stage = "delivered"
        elif _is_fast(o, amount):
            last = o.settle_final_on or o.settlement_date    # 마지막 지급일
            if last and today >= last:
                stage = "paid"
            elif today >= o.settle_recognized_on + timedelta(days=FAST_SETTLE_LAG_DAYS):
                stage = "paid90"
            else:
                stage = "decided"
            out["fast90"] = _fast90(o, amount, stage)
        elif o.settle_final_on and today >= o.settle_final_on:
            stage = "paid"
        elif o.settlement_date and today >= o.settlement_date:
            stage = "paid70" if o.settle_final_on else "paid"
        else:
            stage = "decided"
    elif o.market == "naver":
        if o.settle_paid_on:
            stage = "paid"
        elif o.market_status == "PURCHASE_DECIDED":
            stage = "decided"
        else:
            stage = "delivered"
    elif o.market == "shop":   # 자사몰: 고객 확정 또는 배송완료 10일 뒤 자동 확정 → 구매확정일이 있으면 정산 대기 (2026-12-12)
        # PG 는 결제일 기준으로 정산일(settlement_date)에 보낸다 — 그날이 지나면 정산완료 (2026-12-19)
        if o.settlement_date and today >= o.settlement_date:
            stage = "paid"
            out["paid_on"] = out["paid_on"] or out["due_on"]
        else:
            stage = "decided" if o.settle_recognized_on else "delivered"
    elif o.market in MARKET_DECIDED:   # 11번가·G마켓·옥션: 구매확정 + N영업일 정산 (2026-12-19). 입금 확인 API 가 없어 정산일이 지나면 정산완료로 본다
        if o.settle_paid_on or (o.settlement_date and today >= o.settlement_date):
            stage = "paid"
            out["paid_on"] = out["paid_on"] or out["due_on"]
        elif o.market_status == "DECIDED" or o.settle_recognized_on:
            stage = "decided"
        else:
            stage = "delivered"
    else:
        stage = "delivered"
    return {**out, "stage": stage}

# 자동 구매확정 예정일 (2026-11-16 사용자: "구매확정 대기 중 상태는 언제쯤 자동 구매확정되는지 일자")
#   네이버: 배송완료일 + 8일 (구매자가 연장하면 1회 10일씩 최대 3회 — API 에 연장 정보가 없어 반영 못 함, 화면에 안내)
#   쿠팡: 배송완료일 + 7일 (주말·공휴일 포함)
#   배송완료일: 마켓 원본(deliveredDate) > 국내 배송 기록 택배 조회 배송완료 > 마켓 상태가 배송완료로 바뀐 걸 수집한 시각
AUTO_DECIDE_DAYS = {"naver": 8, "coupang": 7, "shop": 10, "11st": 8, "gmarket": 8, "auction": 8}   # 11번가·G마켓·옥션: 배송완료 8일째 (2026-12-19)   # 자사몰 10일 = 약관 청약철회 기간(SHOP payment_service.AUTO_CONFIRM_DAYS)
DELIVERED_STATUS = {"naver": "DELIVERED", "coupang": "FINAL_DELIVERY", "shop": "DELIVERED", "11st": "DELIVERED", "gmarket": "DELIVERED", "auction": "DELIVERED"}


def _raw_delivered(o: MarketOrder) -> datetime | None:
    raw = json.loads(_dec(o.raw_enc) or "{}")
    if o.market == "naver":
        return _dt((raw.get("delivery") or {}).get("deliveredDate"))
    return _dt(raw.get("deliveredDate") or (raw.get("orderItems") or [{}])[0].get("deliveredDate"))


async def auto_decide_of(orders: list) -> dict[int, dict]:
    """완료 주문의 자동 구매확정 {state, delivered_on, due_on, d_day, source, decided_on}.
    state: waiting(예정) · overdue(예정일 지남) · decided(확정됨) · unknown(배송완료일 모름)."""
    from models.order.domestic import DomesticShipment
    rows = [o for o in orders if o.stage == "done" and o.market in AUTO_DECIDE_DAYS and not o.is_test]
    if not rows:
        return {}
    by_id = {o.id: o for o in rows}
    track: dict[int, datetime] = {}
    for d in await DomesticShipment.filter(order_id__in=list(by_id), deleted_at=None).exclude(delivered_at=None):
        if d.order_id not in track or d.delivered_at < track[d.order_id]:
            track[d.order_id] = d.delivered_at
    seen: dict[int, datetime] = {}
    for e in await OrderEvent.filter(order_id__in=list(by_id), kind="changed").order_by("created_at"):
        to = (((e.data or {}).get("diff") or {}).get("market_status") or [None, None])[1]
        o = by_id[e.order_id]
        if to in (DELIVERED_STATUS[o.market], "PURCHASE_DECIDED", "DECIDED") and e.order_id not in seen:
            seen[e.order_id] = e.created_at
    today = datetime.now(KST).date()
    out = {}
    for o in rows:
        decided_on = o.settle_recognized_on
        if decided_on or o.market_status == "PURCHASE_DECIDED" or (settle_info(o) or {}).get("stage") not in (None, "delivered"):
            out[o.id] = {"state": "decided", "decided_on": decided_on.isoformat() if decided_on else None}
            continue
        when, source = _raw_delivered(o), "마켓"
        if not when and o.id in track:
            when, source = track[o.id], "택배 조회"
        if not when and o.id in seen:
            when, source = seen[o.id], "수집 시각"
        if not when:
            out[o.id] = {"state": "unknown"}
            continue
        delivered = when.astimezone(KST).date()
        due = delivered + timedelta(days=AUTO_DECIDE_DAYS[o.market])
        d_day = (due - today).days
        out[o.id] = {"state": "overdue" if d_day < 0 else "waiting", "delivered_on": delivered.isoformat(),
                     "due_on": due.isoformat(), "d_day": d_day, "source": source, "extendable": o.market == "naver"}
    return out


def receiver_full(o: MarketOrder) -> dict:
    """주문 상세 전용 — 타오바오 주문·배송에 쓸 수취인 원본. 목록에는 넣지 않는다.
    customs_phone(통관용) · contact_phone(쇼핑몰 연락처) 은 덮어쓰지 않고 따로 준다."""
    return {
        "name": o.receiver_name or "", "zip": o.receiver_zip or "", "address": _dec(o.receiver_address_enc),
        "customs_phone": _dec(o.receiver_phone_enc), "contact_phone": _dec(o.contact_phone_enc), "pccc": _dec(o.pccc_enc),
    }


def event_dict(e: OrderEvent) -> dict:
    return {"id": e.id, "at": e.created_at.isoformat(), "actor_type": e.actor_type, "actor_user_id": e.actor_user_id,
            "actor_name": getattr(e.actor_user, "name", None) if e.actor_user_id else None,
            "via": e.via, "kind": e.kind, "summary": e.summary, "data": e.data, "sync_run_id": e.sync_run_id}


class OrderService:
    @staticmethod
    async def list(stage: str | None, market: str | None, pccc: str | None, page: int, size: int, q: str | None = None,
                   include_test: bool = False) -> dict:
        qs = MarketOrder.all()
        if not include_test:   # 테스트 주문은 화면 목록에서 뺀다 (DB 에는 그대로)
            qs = qs.filter(is_test=False)
        if q:   # 자사 코드 · 마켓 주문번호 · 줄 번호
            q = q.strip()
            qs = qs.filter(Q(code__icontains=q) | Q(order_no__icontains=q) | Q(line_no__icontains=q))
        if stage:
            qs = qs.filter(stage=stage)
        if market:
            qs = qs.filter(market=market)
        base = qs
        if pccc:
            qs = qs.filter(pccc_status=pccc)
        total = await qs.count()
        rows = await qs.order_by("-ordered_at", "-id").offset((page - 1) * size).limit(size)
        counts = {s: await base.filter(pccc_status=s).count() for s in ("ok", "mismatch", "missing", "error", "pending")}
        runs = {m: run_dict(await OrderSyncRun.filter(market=m).order_by("-id").first()) for m in MARKETS}
        prog = await progress_of([o.id for o in rows])
        ad = await auto_decide_of(rows)
        src = await source_of(rows)   # 구매 국가 · 플랫폼 (2026-12-19)
        items = [{**order_dict(o), **src.get(o.id, {}), "progress": prog.get(o.id), "auto_decide": ad.get(o.id)} for o in rows]
        return {"items": items, "total": total, "page": page, "size": size,
                "pccc_counts": counts, "last_runs": runs, "poll_minutes": POLL_MINUTES}

    @staticmethod
    async def get(order_id: int) -> dict:
        o = await MarketOrder.get_or_none(id=order_id)
        if not o:
            raise HTTPException(status_code=404, detail="주문을 찾지 못했습니다.")
        events = await OrderEvent.filter(order_id=o.id).order_by("-id").prefetch_related("actor_user")
        raw = json.loads(_dec(o.raw_enc) or "null")
        from services.order.sourcing import order_sourcing   # 순환 import 방지
        prog = (await progress_of([o.id])).get(o.id)   # 상세에서도 집운 묶음 판정 (2026-11-11)
        return {"order": {**order_dict(o), "progress": prog, "auto_decide": (await auto_decide_of([o])).get(o.id)}, "events": [event_dict(e) for e in events], "raw_masked": mask_raw(raw),
                "receiver_full": receiver_full(o),
                "sourcing": await order_sourcing(o)}   # 타오바오에서 살 것 (조사 옵션 × 묶음 수)

    @staticmethod
    async def set_bundle(order_id: int, key: str | None, auth: dict) -> dict:
        """집운 묶음 바꾸기 — key 없음 = 따로 보내기(새 묶음), key = 묶음 code(PRE_LP…) 또는 그 묶음의 주문 코드 (2026-11-16)."""
        from services.order import bundle_service
        o = await MarketOrder.get_or_none(id=order_id)
        if not o:
            raise HTTPException(status_code=404, detail="주문을 찾지 못했습니다.")
        before = o.bundle_key
        nb = await bundle_service.move(order_id, key)
        o = await MarketOrder.get(id=order_id)
        if before != nb.code:
            await log_event(o, actor_of(auth), "bundled", f"집운 묶음 {before or '-'} → {nb.code}" + ("" if key else " (따로 보내기)"),
                            {"bundle_key": nb.code, "from": before})
        return {"order": order_dict(o), "bundle": (await bundle_info({nb.code})).get(nb.code)}
    @staticmethod
    async def recheck(order_id: int, auth: dict) -> dict:
        o = await MarketOrder.get_or_none(id=order_id)
        if not o:
            raise HTTPException(status_code=404, detail="주문을 찾지 못했습니다.")
        await run_pccc_check(o, actor_of(auth), "다시 검증 (사람)")
        return await OrderService.get(order_id)

    @staticmethod
    async def collect_status() -> dict:
        runs = {m: run_dict(await OrderSyncRun.filter(market=m).order_by("-id").first()) for m in MARKETS}
        return {"last_runs": runs, "poll_minutes": POLL_MINUTES}

    @staticmethod
    async def runs(market: str | None, limit: int) -> list[dict]:
        qs = OrderSyncRun.all()
        if market:
            qs = qs.filter(market=market)
        return [run_dict(r) for r in await qs.order_by("-id").limit(limit)]

    @staticmethod
    async def confirm(order_id: int, auth: dict) -> dict:
        """발주확인 — 마켓에 '주문 확인했어요'를 보낸다 (쿠팡 ACCEPT → 상품준비중 · 네이버 발주 확인).
        고객 화면이 결제완료 → 상품준비중으로 바뀌어 즉시 취소가 막힌다 (취소는 요청 → 판매자 승인).
        같은 처리 단위(쿠팡 묶음배송 · 네이버 상품주문)의 AGC 주문 줄은 함께 확인 처리한다.
        실패하면 409 + 마켓이 준 이유. 성공·실패 모두 OrderEvent(kind=market_confirmed / market_confirm_failed)."""
        o = await MarketOrder.get_or_none(id=order_id)
        if not o:
            raise HTTPException(status_code=404, detail="주문을 찾지 못했습니다.")
        actor = actor_of(auth)
        if o.confirmed:
            return {**await OrderService.get(order_id), "already": True}
        if o.stage == "cancelled":
            raise HTTPException(status_code=409, detail="취소된 주문이라 발주확인을 보낼 수 없습니다.")
        label = MARKET_LABEL.get(o.market, o.market)
        sent = {"market": o.market, "ship_unit_no": o.ship_unit_no, "market_status_before": o.market_status}
        try:
            if o.market == "shop":
                # 자사몰 — 고객 즉시 취소를 막는다 (자사몰 단계 ordered → preparing). 고객이 먼저 취소했으면 실패
                if not await so.set_shop_stage(o.ship_unit_no, "ordered", "preparing"):
                    row = await so.shop_order(o.ship_unit_no)
                    if row and row["status"] == "cancelled":
                        why = "고객이 이미 취소했습니다"
                    else:
                        why = f"자사몰 주문이 결제 완료 상태가 아닙니다 ({row['status'] if row else '없음'}/{row['stage'] if row else '-'})"
                    raise mc.MarketApiError(why)
                res = {"result": {str(o.ship_unit_no): (True, "자사몰 주문 확인")}}
            elif o.market == "11st":
                if o.market_status != "PAID":
                    raise HTTPException(status_code=409, detail=f"11번가 상태가 결제완료가 아니라서 보낼 수 없습니다 (지금 {o.market_status}).")
                bad = _check_11st_fields(o)
                if bad:
                    from services.ops.alerts import raise_alert
                    await raise_alert(f"market_api:11st:fields:{o.line_no}", "market_api",
                                      f"11번가 발주확인 멈춤 — 주문 응답 칸이 예상과 다름 ({o.code})", " · ".join(bad),
                                      "blocked", [o.code], f"11st:{o.line_no}", "auto:11st")
                    raise HTTPException(status_code=409, detail="11번가 주문 응답 칸 확인 필요 — 발주확인 멈춤: " + " · ".join(bad))
                ord_no, _, seq = o.line_no.partition("-")
                ok11, msg11 = await ec.confirm(ord_no, seq or "1", o.ship_unit_no)
                res = {"result": {str(o.ship_unit_no): (ok11, msg11)}}
            elif o.market == "coupang":
                if o.market_status != "ACCEPT":
                    raise HTTPException(status_code=409, detail=f"쿠팡 상태가 결제완료(ACCEPT)가 아니라서 보낼 수 없습니다 (지금 {o.market_status}). 먼저 다시 수집해 주세요.")
                res = await mc.coupang_acknowledge([o.ship_unit_no])
            else:
                res = await mc.naver_confirm([o.ship_unit_no])
        except mc.MarketApiError as e:
            await log_event(o, actor, "market_confirm_failed", f"{label} 발주확인 실패 — {str(e)[:120]}", {"sent": sent, "error": str(e)})
            raise HTTPException(status_code=409, detail=f"{label} 발주확인 실패: {str(e)[:200]}") from None
        ok, msg = res["result"].get(str(o.ship_unit_no), (False, "마켓 응답에 이 주문이 없음"))
        received = {"ok": ok, "message": msg}
        if not ok:
            await log_event(o, actor, "market_confirm_failed", f"{label} 발주확인 실패 — {msg[:120]}", {"sent": sent, "received": received})
            raise HTTPException(status_code=409, detail=f"{label} 발주확인 실패: {msg or '이유 없음'}")

        rows = await MarketOrder.filter(market=o.market, ship_unit_no=o.ship_unit_no)
        for r in rows:
            before = {"confirmed": r.confirmed, "market_status": r.market_status}
            r.confirmed = True
            if r.market == "coupang":
                r.market_status = "INSTRUCT"
            elif r.market == "11st":
                r.market_status = "PACKAGING"
            elif r.market == "shop":
                r.market_status = "CONFIRMED"
            await r.save(update_fields=["confirmed", "market_status", "updated_at"])
            await log_event(r, actor, "market_confirmed", f"{label} 발주확인 보냄 — 고객 화면 상품준비중", {
                "sent": sent, "received": received,
                "changes": {"confirmed": {"from": before["confirmed"], "to": True},
                            "market_status": {"from": before["market_status"], "to": r.market_status}},
            })
        return await OrderService.get(order_id)

    @staticmethod
    async def mark_delivered(order_id: int, auth: dict) -> dict:
        """자사몰 주문 배송 완료 표시 — 마켓 주문은 마켓이 알려 주지만 자사몰은 사람이 누른다 (국내 송장이 있어야).
        자사몰 단계 preparing → delivered, 같은 주문의 AGC 줄 모두 완료."""
        o = await MarketOrder.get_or_none(id=order_id)
        if not o:
            raise HTTPException(status_code=404, detail="주문을 찾지 못했습니다.")
        if o.market != "shop":
            raise HTTPException(status_code=400, detail="배송 완료 표시는 자사몰 주문만 합니다 (마켓 주문은 마켓 상태로 바뀝니다).")
        if o.market_status == "DELIVERED":
            return {**await OrderService.get(order_id), "already": True}
        rows = await MarketOrder.filter(market="shop", ship_unit_no=o.ship_unit_no)
        if not await JiyunShipment.filter(order_id__in=[r.id for r in rows], deleted_at=None, kr_tracking_no__isnull=False).exclude(kr_tracking_no="").exists():
            raise HTTPException(status_code=409, detail="국내 송장이 있는 집운 기록이 없어 배송 완료로 표시할 수 없습니다.")
        if not await so.set_shop_stage(o.ship_unit_no, "preparing", "delivered"):
            raise HTTPException(status_code=409, detail="자사몰 주문이 주문 확인 상태가 아니라서 배송 완료로 바꿀 수 없습니다.")
        actor = actor_of(auth)
        for r in rows:
            before = r.market_status
            r.market_status = "DELIVERED"
            await r.save(update_fields=["market_status", "updated_at"])
            await log_event(r, actor, "delivered", "자사몰 배송 완료 표시 — 고객 화면 배송 완료",
                            {"changes": {"market_status": {"from": before, "to": "DELIVERED"}}})
            await restage(r, actor, "배송 완료")
        return await OrderService.get(order_id)

    @staticmethod
    async def updates(after: int | None) -> dict:
        """주문 접수 화면 알림용 — after(이벤트 id) 뒤에 생긴 새 주문(collected)·클레임(claim). after 가 없으면 기준 id 만."""
        last = await OrderEvent.all().order_by("-id").first()
        last_id = last.id if last else 0
        if after is None:
            return {"last_event_id": last_id, "new_orders": [], "claims": []}
        evs = await OrderEvent.filter(id__gt=after, kind__in=["collected", "claim"]).order_by("id").limit(100).prefetch_related("order")
        pick = lambda e: {"event_id": e.id, "order_id": e.order_id, "code": e.order.code, "market": e.order.market,
                          "product_name": e.order.product_name, "summary": e.summary, "at": e.created_at.isoformat(),
                          "auto": bool((e.data or {}).get("run", {}).get("auto"))}
        evs = [e for e in evs if not (e.order and e.order.is_test)]   # 테스트 주문 알림은 띄우지 않는다
        return {"last_event_id": last_id,
                "new_orders": [pick(e) for e in evs if e.kind == "collected"],
                "claims": [pick(e) for e in evs if e.kind == "claim"]}


# ------------------------------------------------------------ 11번가 자동 흐름 (2026-12-15 사용자 "내가 신경 안 쓰게")
_11ST_KEYS = ("ordNo", "ordPrdSeq", "dlvNo")


def _check_11st_fields(o: MarketOrder) -> list[str]:
    """발주확인에 쓰는 칸(주문번호 · 주문순번 · 배송번호)과 통관부호가 실제 응답에 있는지. 빈 목록 = 정상."""
    raw = _raw_of_order(o)
    bad = [f"{k} 없음" for k in _11ST_KEYS if not raw.get(k)]
    if "-" in (o.ship_unit_no or "") and not raw.get("dlvNo"):
        bad.append("배송번호를 못 찾아 주문번호로 대신함")
    if not o.pccc_enc or not _dec(o.pccc_enc):
        bad.append("통관부호 못 찾음")
    return list(dict.fromkeys(bad))


def _raw_of_order(o: MarketOrder) -> dict:
    try:
        return json.loads(_dec(o.raw_enc)) if o.raw_enc else {}
    except Exception:
        return {}


async def _alert_11st_new(o: MarketOrder, line: dict) -> None:
    """11번가 새 주문 알림 (Manager 가 먼저 본다) + 첫 실주문이면 응답 칸 이름 기록 (값은 안 남김)."""
    try:
        from services.ops.alerts import raise_alert
        await raise_alert(f"order_new:11st:{o.line_no}", "order_new", f"11번가 새 주문 {o.code}",
                          f"{(o.product_name or '')[:100]} · {o.option_name or ''} × {o.quantity} · {o.total_price or '-'}원"
                          f" · 상태 {o.market_status}", "action", [o.code], f"11st:{o.line_no}", "auto:11st")
        if await MarketOrder.filter(market="11st").count() == 1:
            raw = line.get("raw") or {}
            bad = _check_11st_fields(o)
            await raise_alert("market_api:11st:first_order", "market_api", "11번가 첫 실주문 — 응답 칸 확인",
                              "받은 칸: " + ", ".join(sorted(k for k in raw if not k.startswith("_")))[:1500]
                              + ("\n문제: " + " · ".join(bad) if bad else "\n발주확인 칸 · 통관부호 모두 찾음"),
                              "blocked" if bad else "info", [o.code], f"11st:{o.line_no}", "auto:11st")
    except Exception:
        logger.exception("11번가 새 주문 알림 실패")


async def send_11st_invoice(order_id: int, courier: str, tracking_no: str, auth: dict | None) -> dict:
    """11번가 발송처리 (배송번호 단위) → 국내 배송 기록에 마켓 송장으로 남김. courier = COURIERS 키 (CJGLS · EPOST …)."""
    from core.shipping_config import COURIERS
    from services.order import domestic_service as ds
    o = await MarketOrder.get_or_none(id=order_id)
    if not o or o.market != "11st":
        raise HTTPException(status_code=404, detail="11번가 주문이 아닙니다.")
    code = COURIERS.get(courier, {}).get("codes", {}).get("11번가")
    if not code:
        raise HTTPException(status_code=400, detail=f"11번가 택배사 코드 없음: {courier}")
    no = "".join(ch for ch in str(tracking_no) if ch.isalnum())
    actor = actor_of(auth)
    try:
        ok, msg = await ec.send_invoice(o.ship_unit_no, code, no)
    except mc.MarketApiError as e:
        ok, msg = False, str(e)
    if not ok:
        await log_event(o, actor, "market_invoice_failed", f"11번가 발송처리 실패 — {msg[:120]}", {"courier": courier, "tracking_no": no})
        from services.ops.alerts import raise_alert
        await raise_alert(f"market_api:11st:invoice:{o.line_no}", "market_api", f"11번가 발송처리 실패 {o.code}",
                          f"{courier} {no} — {msg[:300]}", "action", [o.code], f"11st:{o.line_no}", "auto:11st")
        raise HTTPException(status_code=409, detail=f"11번가 발송처리 실패: {msg[:200]}")
    rows = await MarketOrder.filter(market="11st", ship_unit_no=o.ship_unit_no)
    for r in rows:
        await ds.mark_market_sent(r, courier, no, code, actor)
        r.market_status = "SHIPPING"
        await r.save(update_fields=["market_status", "updated_at"])
        await log_event(r, actor, "market_invoice_sent", f"11번가 발송처리 — {courier} {no}", {"received": msg})
    return {"ok": True, "message": msg, "orders": [r.code for r in rows]}





