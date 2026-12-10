"""구매 후 ~ 집운 창고 입고 전 구간 동기화 (2026-12-10 사용자 승인).

수집 스크립트(FE/src/playbooks/cn-sync.md)가 결제용 타오바오 탭에서 집운 목록 mtop 두 장면을 받아 정리해 넘긴다.
  inbound  待入仓(WAIT_INBOUND) 소포 카드: {trade_ids, mail_no, courier, node, desc, detail, eta, normal, dereliction}
  consign  待发货(WAIT_CONSIGN) 판매처 미발송: {trade_id, seller}
서버는 주문번호(tradeOrderId = taobao_order_no)로 구매를 찾아 아래를 한다.
  - 소포 저장: 소포가 여러 개인 구매(기존 소포 기록 있음 · 이번에 2개 이상 · package_count ≥ 2)는 purchase_package 에 소포별로 저장.
    소포가 1개뿐인 구매는 purchase_package 를 만들지 않는다 — 기록이 하나라도 있으면 창고 입고(arrived)가 소포 전부 입고일 때만 되는
    기존 규칙(package_service.gate) 때문에 지금의 입고 처리 흐름이 막힌다. 대신 구매 칸(cn_stage · cn_eta · cn_last_text …)에 저장.
  - 구매 칸 갱신: 운송장·택배사(비어 있을 때만) · 최신 문구(원문, 택배 기사 이름·전화 포함 — 로그·응답에 쓰지 않음) · 단계 · 변화 시각.
  - 상태 전이: 待发货 → 소포 등장 = 판매처 발송(cn_status ordered → shipped). 'arrived' 로는 절대 바꾸지 않는다(기존 입고 처리 몫).
  - 알림(key 한 번만): 판매처 새 발송 · 창고 입고 직전 · 이상 소포 · 판매처 미발송 48시간 초과 · 3일 이상 이동 없음.
응답에는 숫자와 주문번호만 있다."""

import re
from datetime import datetime, timedelta, timezone

from models.ops.alert import AgentAlert
from models.order.order import MarketOrder
from models.order.purchase import PurchasePackage, TaobaoPurchase
from services.ops.alerts import raise_alert

SOURCE = "auto:cn_sync"
SELLER_LATE_H = 48
STALLED_H = 72

# 최신 물류 노드(trackingNode) → 우리 단계
STAGE_BY_NODE = {
    "TRANSPORT": "IN_TRANSIT", "COLLECT": "IN_TRANSIT", "ACCEPT": "IN_TRANSIT", "SHIPPED": "IN_TRANSIT",
    "DELIVERING": "NEAR_WAREHOUSE", "DISPATCH": "NEAR_WAREHOUSE",
    "WAREHOUSE_ACCEPT": "WAREHOUSE_ACCEPT", "WAREHOUSE_PROCESS": "WAREHOUSE_PROCESS",
}
PROGRESS = {"NO_TRACE": 0, "IN_TRANSIT": 1, "NEAR_WAREHOUSE": 2, "WAREHOUSE_ACCEPT": 3, "WAREHOUSE_PROCESS": 4}
ABNORMAL_RE = re.compile(r"拒收|拒签|退回|问题件|破损|签收失败|异常|取消订单|无法收件")


def _norm_stage(card: dict) -> tuple[str, str | None]:
    """(단계, 이상 사유). 이상 = 타오바오가 normal=false 로 주거나 문구에 이상 표현이 있을 때."""
    desc = str(card.get("desc") or "")
    detail = str(card.get("detail") or "")
    text = f"{desc} {detail}".strip()
    if card.get("dereliction") or card.get("normal") is False or ABNORMAL_RE.search(text):
        return "ABNORMAL", (text or "이상 표시")[:200]
    if not text and not card.get("node"):
        return "NO_TRACE", None
    return STAGE_BY_NODE.get(str(card.get("node") or ""), "IN_TRANSIT"), None


def _text(card: dict) -> str:
    return f"{card.get('desc') or ''} {card.get('detail') or ''}".strip()[:500]


def _slowest(parcels: list[dict]) -> dict:
    """구매를 대표하는 소포 = 이상이 있으면 그것, 없으면 가장 덜 온 것(전체가 도착해야 하니까)."""
    ab = [x for x in parcels if x["stage"] == "ABNORMAL"]
    if ab:
        return ab[0]
    return min(parcels, key=lambda x: PROGRESS.get(x["stage"], 1))


async def _alert(key: str, kind: str, title: str, body: str | None, level: str, order_code: str | None, created: list) -> None:
    """같은 key 는 한 번만 — 한 번 해결·보고된 뒤에 다시 열리지 않게, 이미 있으면(해결됐어도) 건너뛴다."""
    if await AgentAlert.get_or_none(key=key):
        return
    r = await raise_alert(key, kind, title, body, level=level, order_codes=[order_code] if order_code else [],
                          target=key.split(":", 1)[-1][:60], source=SOURCE)
    if r.get("new"):
        created.append(key)


async def sync(inbound: list[dict], consign: list[dict], taken_at: datetime | None = None) -> dict:
    now = datetime.now(timezone.utc)
    inbound = [c for c in inbound if isinstance(c, dict)]
    consign = [c for c in consign if isinstance(c, dict)]

    # --- 구매 찾기 (taobao_order_no) ---
    ids: set[str] = set()
    for c in inbound:
        ids.update(str(t) for t in (c.get("trade_ids") or []) if t)
    for c in consign:
        if c.get("trade_id"):
            ids.add(str(c["trade_id"]))
    purchases = {p.taobao_order_no: p for p in await TaobaoPurchase.filter(taobao_order_no__in=list(ids or ["-"]), deleted_at=None)}
    orders = {o.id: o for o in await MarketOrder.filter(id__in=list({p.order_id for p in purchases.values()}) or [0])}
    unmatched = sorted(i for i in ids if i not in purchases)

    # --- 구매별 소포 모으기 ---
    by_p: dict[int, list[dict]] = {}
    for c in inbound:
        if not c.get("mail_no"):
            continue
        stage, reason = _norm_stage(c)
        parcel = {"mail": str(c["mail_no"]).strip(), "courier": (c.get("courier") or None) and str(c["courier"])[:50],
                  "text": _text(c), "eta": (c.get("eta") or None) and str(c["eta"])[:80], "stage": stage, "reason": reason}
        for t in c.get("trade_ids") or []:
            p = purchases.get(str(t))
            if p:
                by_p.setdefault(p.id, []).append(parcel)
    consign_ids = {str(c.get("trade_id")) for c in consign if c.get("trade_id")}

    res = {"seen_inbound": len(inbound), "seen_consign": len(consign), "matched": 0, "unmatched": unmatched,
           "new_parcels": 0, "changed": 0, "shipped_now": 0, "multi_purchases": 0, "single_purchases": 0,
           "skipped_closed": 0, "seller_unshipped": 0, "seller_late": 0, "alerts_created": 0, "alert_keys": []}
    created: list[str] = []
    seen_p: set[int] = set()
    purchases_by_id = {p.id: p for p in purchases.values()}

    # --- 소포 있는 구매 ---
    for pid, parcels in by_p.items():
        p = purchases_by_id[pid]
        if p.cn_status in ("cancelled", "problem", "arrived"):   # 입고 처리·취소·문제 건은 건드리지 않는다
            res["skipped_closed"] += 1
            continue
        seen_p.add(pid)
        res["matched"] += 1
        order_code = orders[p.order_id].code if p.order_id in orders else None
        # 같은 운송장이 두 번 나오면(한 소포에 주문 둘 등) 하나로
        uniq = {x["mail"]: x for x in parcels}
        parcels = list(uniq.values())
        existing = {k.tracking_no: k for k in await PurchasePackage.filter(purchase_id=pid)}
        multi = bool(existing) or len(parcels) >= 2 or (p.package_count or 0) >= 2
        prev_text, prev_stage = p.cn_last_text, p.cn_stage
        changed_any = False

        if multi:
            res["multi_purchases"] += 1
            if not existing and p.cn_tracking_no and p.cn_tracking_no not in uniq:   # 구매에 이미 적힌 운송장도 소포 1 로 같이 남긴다 (package_service.add 와 같은 규칙)
                k0 = await PurchasePackage.create(
                    purchase_id=pid, tracking_no=p.cn_tracking_no, courier=p.cn_courier, source="manual",
                    status="arrived" if p.cn_status == "arrived" else "shipped", shipped_at=p.shipped_at,
                    arrived_at=p.arrived_at, first_seen_at=now, last_seen_at=now, last_changed_at=now)
                existing[k0.tracking_no] = k0
            for x in parcels:
                k = existing.get(x["mail"])
                if not k:
                    k = await PurchasePackage.create(
                        purchase_id=pid, tracking_no=x["mail"], courier=x["courier"], status="shipped", shipped_at=now,
                        last_text=x["text"], stage=x["stage"], eta=x["eta"], abnormal_reason=x["reason"],
                        first_seen_at=now, last_seen_at=now, last_changed_at=now, source="mtop_inbound")
                    existing[x["mail"]] = k
                    res["new_parcels"] += 1
                    changed_any = True
                    x["prev_stage"] = None
                else:
                    x["prev_stage"] = k.stage
                    fields = {"last_seen_at": now}
                    if (k.last_text or "") != x["text"] or (k.stage or "") != x["stage"]:
                        fields.update(last_text=x["text"], stage=x["stage"], eta=x["eta"], abnormal_reason=x["reason"],
                                      last_changed_at=now)
                        changed_any = True
                    if not k.courier and x["courier"]:
                        fields["courier"] = x["courier"]
                    await k.update_from_dict(fields).save()
            cnt = max(p.package_count or 0, len(existing))
            if cnt != (p.package_count or 0):
                p.package_count = cnt
        else:
            res["single_purchases"] += 1
            x = parcels[0]
            x["prev_stage"] = prev_stage
            if (prev_text or "") != (x["text"] or prev_text or "") or (prev_stage or "") != x["stage"]:   # 문구가 비면 기존 문구를 유지하므로 비교도 같은 값으로
                changed_any = True

        rep = _slowest(parcels)
        if not p.cn_tracking_no:
            p.cn_tracking_no = parcels[0]["mail"]
            p.cn_courier = p.cn_courier or parcels[0]["courier"]
        elif not p.cn_courier and p.cn_tracking_no in uniq:
            p.cn_courier = uniq[p.cn_tracking_no]["courier"]
        p.cn_last_text, p.cn_eta = rep["text"] or p.cn_last_text, rep["eta"] or p.cn_eta
        stage_changed = (prev_stage or "") != rep["stage"]
        p.cn_stage = rep["stage"]
        if changed_any or stage_changed or not p.cn_last_changed_at:
            p.cn_last_changed_at = now
            res["changed"] += 1
        p.status_source, p.status_checked_at = "mtop", taken_at or now
        became_shipped = False
        if p.cn_status == "ordered":     # 판매처 발송 — 'arrived' 로는 바꾸지 않는다
            p.cn_status, became_shipped = "shipped", True
            p.shipped_at = p.shipped_at or now
            res["shipped_now"] += 1
        await p.save()

        # 알림
        if became_shipped:
            await _alert(f"cn_shipped:{pid}", "cn_shipped", f"판매처 발송 — {order_code}", f"운송 중 · {parcels[0]['courier'] or ''} · 소포 {len(parcels)}개",
                         "info", order_code, created)
        for x in parcels:
            if x["stage"] == "ABNORMAL":
                await _alert(f"cn_abnormal:{pid}:{x['mail']}", "cn_abnormal", f"이상 소포 — {order_code}", "소포 이상 표시 (拒收·破损·취소 주문 등) — 물류 화면에서 사유 확인",
                             "action", order_code, created)
            elif x["stage"] == "WAREHOUSE_PROCESS" and x.get("prev_stage") not in (None, "WAREHOUSE_PROCESS"):
                await _alert(f"cn_near:{pid}:{x['mail']}", "cn_near", f"창고 입고 직전 — {order_code}", "창고 안검 끝, 입고 대기 (다음 회차에 입고 가능)", "info", order_code, created)
        if p.cn_last_changed_at and now - p.cn_last_changed_at > timedelta(hours=STALLED_H) and rep["stage"] != "WAREHOUSE_PROCESS":
            await _alert(f"cn_stalled:{pid}", "cn_stalled", f"물류 {STALLED_H // 24}일 이상 이동 없음 — {order_code}", f"단계 {rep['stage']}", "action", order_code, created)

    # --- 판매처 미발송 (待发货) ---
    for tid in consign_ids:
        p = purchases.get(tid)
        if not p or p.id in seen_p:
            continue
        if p.cn_status in ("cancelled", "problem", "arrived", "shipped"):
            res["skipped_closed"] += 1
            continue
        res["matched"] += 1
        res["seller_unshipped"] += 1
        order_code = orders[p.order_id].code if p.order_id in orders else None
        if p.cn_stage != "SELLER_NOT_SHIPPED":
            p.cn_stage, p.cn_last_changed_at = "SELLER_NOT_SHIPPED", now
            res["changed"] += 1
        p.cn_last_text = p.cn_last_text or "판매처 발송 전 (待发货)"
        p.status_source, p.status_checked_at = "mtop", taken_at or now
        await p.save()
        bought = p.purchased_at or p.created_at
        if bought and now - bought > timedelta(hours=SELLER_LATE_H):
            res["seller_late"] += 1
            hrs = int((now - bought).total_seconds() // 3600)
            await _alert(f"cn_seller_late:{p.id}", "cn_seller_late", f"판매처 미발송 {hrs}시간 — {order_code}",
                         f"구매 {hrs}시간째 발송 전 — 판매처 문의 또는 재구매 판단", "action", order_code, created)

    # 확인용: 발송 전·운송 중인데 이번에 어느 목록에도 안 나온 구매 수 (이미 창고 입고 처리됐거나 소포 목록이 비는 경우)
    active = await TaobaoPurchase.filter(deleted_at=None, cn_status__in=["ordered", "shipped"], order__is_test=False).exclude(refund_status="success").values_list("id", "taobao_order_no")
    res["not_seen_active"] = sum(1 for i, t in active if t not in ids)
    res["alerts_created"] = len(created)
    res["alert_keys"] = created
    return res
