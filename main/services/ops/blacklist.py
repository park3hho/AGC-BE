"""블랙리스트 (2026-12-01) — 목록 · 등록 · 해제 · 반복 취소/반품 자동 찾기(scan) · 주문 확인(check)."""

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException

from models.ops.blacklist import CustomerBlacklist
from models.order.order import MarketOrder
from models.order.purchase import TaobaoPurchase
from models.order.jiyun import JiyunShipment

STATUS = {"active": "등록", "released": "해제"}
# 심각도 (사용자 2026-12-19) — 루틴이 /blacklist/check 의 severity 로 처리 방식을 정한다
SEVERITY = {
    "하": "집운 입고까지는 바로 진행 · 집운 결제 단계에서 2일 더 기다렸다가 결제·발송",
    "중": "주문 자체를 2일 더 기다렸다가 발주·구매 진행",
    "상": "주문을 받지 않음 (취소)",
}
EVENT_GAP = timedelta(hours=1)     # 같은 고객이 한 시간 안에 낸 취소·반품은 한 번으로 센다 (사용자 12-01)
SELLER_FAULT = ("판매자", "품절", "재고", "출고지연", "배송지연", "오류")


def _mask(name: Optional[str]) -> Optional[str]:
    n = (name or "").strip()
    if not n:
        return None
    return n[0] + "*" * max(1, len(n) - 2) + n[-1] if len(n) > 1 else n


def _dict(b: CustomerBlacklist) -> dict:
    return {"id": b.id, "receiver_hash": b.receiver_hash[:10], "name_masked": b.name_masked, "status": b.status,
            "status_label": STATUS.get(b.status, b.status), "severity": b.severity, "severity_rule": SEVERITY.get(b.severity),
            "reason": b.reason, "incidents": b.incidents or [],
            "events": len(_events(b.incidents or [])), "memo": b.memo,
            "released_at": b.released_at.isoformat() if b.released_at else None,
            "created_at": b.created_at.isoformat(), "updated_at": b.updated_at.isoformat()}


def _events(incs: list[dict]) -> list[list[dict]]:
    """취소·반품들을 시각순으로 묶어 '건'으로 센다 (한 시간 안은 한 건)."""
    rows = sorted(incs, key=lambda x: x.get("claim_at") or "")
    out: list[list[dict]] = []
    last = None
    for r in rows:
        t = datetime.fromisoformat(r["claim_at"]) if r.get("claim_at") else None
        if out and t and last and t - last <= EVENT_GAP:
            out[-1].append(r)
        else:
            out.append([r])
        last = t or last
    return out


async def _incident(o: MarketOrder) -> dict:
    ps = await TaobaoPurchase.filter(order_id=o.id, deleted_at=None)
    js = await JiyunShipment.filter(order_id=o.id, deleted_at=None)
    loss = sum(p.charged_krw or 0 for p in ps if p.refund_status != "success" and "退款成功" not in (p.memo or "")) \
        + sum(j.charged_krw or 0 for j in js if "退款成功" not in (j.memo or ""))
    return {"order_code": o.code, "market": o.market, "product_name": o.product_name, "option_name": o.option_name,
            "claim_type": o.claim_type, "claim_reason": o.claim_reason,
            "claim_at": o.claim_at.isoformat() if o.claim_at else None, "total_price": o.total_price, "loss_krw": loss}


async def add_from_order(order_code: str, reason: Optional[str], severity: Optional[str] = None) -> dict:
    if severity is not None and severity not in SEVERITY:
        raise HTTPException(status_code=400, detail="심각도는 하 · 중 · 상 중 하나예요.")
    o = await MarketOrder.get_or_none(code=order_code)
    if not o or not o.receiver_hash:
        raise HTTPException(status_code=404, detail="주문을 찾지 못했어요.")
    inc = await _incident(o)
    b = await CustomerBlacklist.get_or_none(receiver_hash=o.receiver_hash)
    if b:
        incs = [i for i in (b.incidents or []) if i["order_code"] != order_code] + [inc]
        b.incidents, b.status, b.released_at = incs, "active", None
        if reason:
            b.reason = reason[:300]
        if severity:
            b.severity = severity
        await b.save()
    else:
        b = await CustomerBlacklist.create(receiver_hash=o.receiver_hash, name_masked=_mask(o.receiver_name),
                                           reason=(reason or "")[:300] or None, incidents=[inc],
                                           severity=severity or "하")
    return _dict(b)


async def scan() -> dict:
    """우리가 손해(구매·집운 비용을 못 돌려받음)를 본 고객 귀책 취소·반품이 두 번(한 시간 안은 한 번) 이상인 고객을 찾아 등록. 손해 없는 취소는 세지 않는다. 이미 해제한 고객은 건드리지 않는다."""
    orders = await MarketOrder.filter(is_test=False).exclude(receiver_hash=None)
    by: dict[str, list[MarketOrder]] = {}
    for o in orders:
        if (o.stage == "cancelled" or o.claim_type in ("CANCEL", "RETURN")) and o.claim_at:
            if any(w in (o.claim_reason or "") for w in SELLER_FAULT):
                continue
            by.setdefault(o.receiver_hash, []).append(o)
    added = []
    for h, os_ in by.items():
        incs = [i for i in [await _incident(o) for o in os_] if i["loss_krw"] > 0]   # 우리가 손해 본 건만 센다 (사용자 12-01 "우리가 손해 입은 경우에만")
        if len(_events(incs)) < 2:
            continue
        b = await CustomerBlacklist.get_or_none(receiver_hash=h)
        if b:
            if b.status == "active":
                b.incidents = incs
                await b.save(update_fields=["incidents", "updated_at"])
            continue
        b = await CustomerBlacklist.create(receiver_hash=h, name_masked=_mask(os_[0].receiver_name), incidents=incs,
                                           reason="고객 귀책 취소·반품 반복 (자동)")
        added.append(_dict(b))
    return {"added": added, "count": len(added)}


async def list_items(status: Optional[str], page: int, size: int) -> dict:
    qs = CustomerBlacklist.all()
    if status:
        qs = qs.filter(status=status)
    total = await qs.count()
    rows = await qs.order_by("-created_at", "-id").offset((page - 1) * size).limit(size)
    counts = {s: await CustomerBlacklist.filter(status=s).count() for s in STATUS}
    return {"items": [_dict(b) for b in rows], "total": total, "page": page, "size": size,
            "counts": counts, "statuses": STATUS, "severities": SEVERITY}


async def patch(bid: int, data: dict) -> dict:
    b = await CustomerBlacklist.get_or_none(id=bid)
    if not b:
        raise HTTPException(status_code=404, detail="블랙리스트 항목을 찾지 못했어요.")
    if data.get("status") is not None:
        if data["status"] not in STATUS:
            raise HTTPException(status_code=400, detail="상태는 active · released 중 하나예요.")
        b.status = data["status"]
        b.released_at = datetime.now(timezone.utc) if b.status == "released" else None
    if data.get("severity") is not None:
        if data["severity"] not in SEVERITY:
            raise HTTPException(status_code=400, detail="심각도는 하 · 중 · 상 중 하나예요.")
        b.severity = data["severity"]
    if "memo" in data:
        b.memo = (data["memo"] or "").strip()[:2000] or None
    await b.save()
    return _dict(b)


async def check(order_code: str) -> dict:
    o = await MarketOrder.get_or_none(code=order_code)
    if not o or not o.receiver_hash:
        raise HTTPException(status_code=404, detail="주문을 찾지 못했어요.")
    b = await CustomerBlacklist.get_or_none(receiver_hash=o.receiver_hash, status="active")
    return {"blacklisted": bool(b), "item": _dict(b) if b else None}
