"""30분 점검 할 일 — 서버가 DB 로 계산해 종류 · 사유 · 대상과 함께 준다 (2026-11-19).

루틴은 이 목록을 위에서부터 처리하고 결과를 각 API 에 저장한다. 루틴 메모에 '다음 차례' · 'max 번호' 를 적지 않는다.
화면(오늘 할 일)도 같은 목록을 쓴다. 개인정보(이름 · 주소 · 통관부호)는 넣지 않는다."""

from datetime import datetime, timedelta, timezone

from core.ops_config import CANCEL_LOOKBACK_DAYS, STOCK_AGING_DAYS, TASK_TYPE
from models.order.bundle import JiyunBundle
from models.order.domestic import DomesticShipment
from models.order.import_decl import ImportDeclaration
from models.order.jiyun import JiyunShipment
from models.order.order import MarketOrder
from models.order.purchase import PurchasePackage, TaobaoPurchase
from models.order.stock import JiyunStock
from services.ops.deadline import LABEL as DEADLINE_LABEL, deadline_stage, stage_rank

KST = timezone(timedelta(hours=9))
LIVE = ("received", "processing")


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _kst(v):
    return v.astimezone(KST).strftime("%m-%d %H:%M") if isinstance(v, datetime) else None


async def _naver_delay_seen(o: MarketOrder) -> bool:
    """네이버 원본(raw)에 delayedDispatchReason 이 있으면 발송지연을 이미 한 것 → delay_requested_at 을 채운다."""
    if not o.raw_enc:
        return False
    try:
        import json
        from services.order.order_service import _dec
        raw = json.loads(_dec(o.raw_enc))
    except Exception:
        return False
    po = raw.get("productOrder") if isinstance(raw, dict) else None
    reason = (po or {}).get("delayedDispatchReason") or (raw.get("delayedDispatchReason") if isinstance(raw, dict) else None)
    if not reason and isinstance(raw, dict):
        reason = "delayedDispatchReason" in json.dumps(raw, ensure_ascii=False) and "OVERSEA_DELIVERY" in json.dumps(raw)
    if not reason:
        return False
    o.delay_requested_at = o.last_synced_at or datetime.now(timezone.utc)
    await o.save(update_fields=["delay_requested_at", "updated_at"])
    return True


def _task(type_: str, orders: list, reason: str, detail: str | None = None, target: dict | None = None, **extra) -> dict:
    label, group, prio = TASK_TYPE[type_]
    return {"type": type_, "label": label, "group": group, "priority": prio,
            "order_ids": [o.id for o in orders], "order_codes": [o.code for o in orders],
            "target": target or ({"kind": "order", "id": orders[0].id, "code": orders[0].code} if orders else None),
            "reason": reason, "detail": detail, **extra}


async def compute(include_test: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    items: list[dict] = []

    orders = await MarketOrder.filter(stage__in=LIVE).order_by("id")
    by_id = {o.id: o for o in orders}
    real = [o for o in orders if include_test or not o.is_test]
    ids = [o.id for o in orders]

    purchases = await TaobaoPurchase.filter(order_id__in=ids, deleted_at=None).order_by("id") if ids else []
    buys: dict[int, list] = {}
    for p in purchases:
        if p.cn_status != "cancelled":
            buys.setdefault(p.order_id, []).append(p)
    ships = await JiyunShipment.filter(order_id__in=ids, deleted_at=None).exclude(status="cancelled").order_by("id") if ids else []
    jy: dict[int, list] = {}
    for j in ships:
        jy.setdefault(j.order_id, []).append(j)
    doms = await DomesticShipment.filter(order_id__in=ids, deleted_at=None).exclude(status="cancelled") if ids else []
    dom: dict[int, list] = {}
    for d in doms:
        dom.setdefault(d.order_id, []).append(d)

    def has_invoice(o) -> bool:   # 마켓에 국내 송장이 올라감
        return any(d.market_tracking_no or d.status in ("dispatched", "delivering", "delivered") for d in dom.get(o.id, []))

    # 미국 구매 상품 주문 (상품 구매 국가 US) — seller_code 앞부분 = 제품 코드
    from models.order.us_purchase import UsPurchase
    from models.product.product import Product
    us_codes = {p.code for p in await Product.filter(source_country="US").only("code")}
    from services.order.order_service import _PRODUCT_CODE   # 옵션 꼬리 없는 판매자 코드(PR-…-000B)도 맞게 (2026-12-19)
    us_orders = {o.id for o in real if o.seller_code and (m := _PRODUCT_CODE.match(o.seller_code)) and m.group(1) in us_codes}
    us_buys: dict[int, list] = {}
    for u in (await UsPurchase.filter(order_id__in=ids, deleted_at=None).exclude(status="cancelled") if ids else []):
        us_buys.setdefault(u.order_id, []).append(u)

    # 1) 클레임 · 2) 발주확인 · 3) 네이버 발송지연 · 7) 구매
    from services.order.stock_service import StockService
    for o in real:
        if o.claim_type:
            items.append(_task("claim", [o], f"{o.claim_type} {o.claim_status or ''}".strip(),
                               o.claim_reason, since=_iso(o.claim_at)))
            continue
        # 통관부호 불일치·없음 → 고객에게 문자(pccc_ask) → 답장 확인(pccc_track) → 저장(ok) 뒤에야 구매 (2026-12-23, pccc-ask.md)
        pccc_hold = o.pccc_status in ("mismatch", "missing")
        if pccc_hold:
            asked = next((r for r in (o.memo_auto or []) if r.get("key") == "pccc_ask"), None)
            if not asked:
                items.append(_task("pccc_ask", [o], f"통관부호 {'불일치' if o.pccc_status == 'mismatch' else '없음'} — 고객 문자로 물어보기",
                                   (o.pccc_message or "")[:120] + " · 폰 문자(pccc-ask.md) 보낸 뒤 POST /ops/orders/{id}/memo-auto {key:pccc_ask}",
                                   since=_iso(o.paid_at or o.ordered_at)))
            else:
                items.append(_task("pccc_track", [o], "문자 보냄 — 고객 답장 기다리는 중",
                                   f"보낸 시각 {_kst(datetime.fromisoformat(asked['at'])) if asked.get('at') else '-'} · 폰 문자함에서 답장 읽고 POST /ops/orders/{{id}}/pccc-manual (ok 되면 구매)",
                                   since=asked.get("at")))
        if o.stage == "received" and not o.confirmed:
            items.append(_task("confirm", [o], "발주확인 전 (고객이 바로 취소할 수 있음)", f"{o.market} · {o.product_name[:40]}",
                               since=_iso(o.paid_at or o.ordered_at)))
            continue
        if o.market == "naver" and o.confirmed and not o.delay_requested_at and not has_invoice(o):
            if await _naver_delay_seen(o):   # 마켓 원본에 이미 발송지연이 있으면 기록만 채우고 넘어감
                continue
            items.append(_task("naver_delay", [o], "네이버 발송지연(OVERSEA_DELIVERY) 아직 안 함",
                               "결제일+6영업일(연휴 2주 전~연휴 끝은 +연휴 일수, ops-check.md)로 1회 — 끝나면 POST /ops/orders/{id}/mark {delay_requested_at}"))
        if pccc_hold:   # 통관부호가 맞을 때까지 구매 할 일은 만들지 않는다
            continue
        if o.confirmed and o.id in us_orders:   # 미국 구매 상품 — 타오바오가 아니라 아마존 (2026-12-19)
            if not us_buys.get(o.id) and not jy.get(o.id):
                items.append(_task("us_purchase", [o], "미국 구매(아마존) 기록 없음",
                                   f"{o.product_name[:40]} · {o.option_name or ''} ×{o.quantity} — 아마존 구매 뒤 POST /ops/us-purchases 로 기록",
                                   seller_code=o.seller_code))
            # 아마존 배송 확인 — 발송 전 · 국내 송장 전이면 Track package 를 읽어 PATCH (2026-12-19)
            for u in us_buys.get(o.id, []):
                if u.kr_tracking_no or has_invoice(o):
                    continue
                if u.status == "ordered":
                    why, how = "아마존 발송 전", "Track package 에 배송사 · Tracking ID 가 나오면 PATCH {status:shipped, carrier, tracking_no}"
                else:
                    why = f"발송됨 · 국내 송장 없음 ({u.carrier or '배송사 모름'} {u.tracking_no or '-'})"
                    how = ("ECMS·Apex 는 ecmsglobal · 롯데택배 국제조회에서 국내 번호(우체국 60… 등), 한진은 한진 조회 → "
                           "PATCH {kr_courier, kr_tracking_no} (us-order-fulfillment.md 5절)")
                items.append(_task("us_track", [o], why, f"아마존 {u.platform_order_no} · {how}",
                                   target={"kind": "us_purchase", "id": u.id, "code": u.platform_order_no},
                                   since=_iso(u.shipped_at or u.purchased_at)))
            # 국내 송장이 있는데 마켓에 안 올라감 → 마켓 발송처리 (집운 송장과 같은 invoice 할 일)
            for u in us_buys.get(o.id, []):
                if u.kr_tracking_no and not has_invoice(o) and o.market not in ("shop", "internal"):
                    items.append(_task("invoice", [o], f"국내 송장 {u.kr_courier or ''} {u.kr_tracking_no} → 마켓 발송처리", None,
                                       target={"kind": "us_purchase", "id": u.id, "code": u.platform_order_no},
                                       since=_iso(u.shipped_at)))
            continue
        if o.confirmed and not buys.get(o.id) and not jy.get(o.id):
            stock = []
            try:
                stock = await StockService.match(o.id)
            except Exception:
                pass
            items.append(_task("purchase", [o], "타오바오 구매 기록 없음",
                               f"{o.product_name[:40]} · {o.option_name or ''} ×{o.quantity}"
                               + (f" · 집운 재고 {len(stock)}개 있음 → 사지 말고 재고 사용" if stock else ""),
                               seller_code=o.seller_code, stock_ids=[s["id"] for s in stock]))

    # 4) 수입신고 낼 B/L · 5) 낸 신고 처리 확인
    try:
        from services.order.import_decl_service import ImportDeclService
        for g in await ImportDeclService.pending():
            os_ = [by_id.get(x["id"]) or await MarketOrder.get(id=x["id"]) for x in g["orders"]]
            items.append(_task("import_decl", os_, f"B/L {g['bl_no']} 신고 없음 (통관 전에 사전신고)",
                               f"출고 {g.get('dispatched_at') or '-'} · 통관 {g.get('customs_status') or '조회 전'}",
                               target={"kind": "bl", "id": None, "code": g["bl_no"]}))
    except Exception as e:   # 신고 목록 실패가 할 일 전체를 막지 않게
        items.append(_task("import_decl", [], "수입신고 대기 목록 계산 실패", f"{type(e).__name__}", target={"kind": "bl", "id": None, "code": None}))
    for d in await ImportDeclaration.filter(deleted_at=None, status__in=["sent", "accepted", "fix"]).prefetch_related("orders").order_by("id"):
        os_ = [o for o in d.orders if include_test or not o.is_test]
        if not os_ and not include_test:
            continue
        why = {"sent": "전송완료 → 접수·수리·오류통보 확인", "accepted": "접수 → 수리 확인", "fix": "보완요청 → 고쳐서 다시"}[d.status]
        items.append(_task("import_status", os_, why, f"{d.decl_no or '-'} · B/L {d.bl_no or '-'}",
                           target={"kind": "decl", "id": d.id, "code": d.decl_no}, since=_iso(d.updated_at)))

    # 6) 취소 뒤 환불 · 재고 처리 (최근 N일 취소, 구매가 살아 있는데 환불·재고 기록 없음)
    since = now - timedelta(days=CANCEL_LOOKBACK_DAYS)
    cancelled = await MarketOrder.filter(stage="cancelled", claim_at__gte=since).order_by("id")
    c_ids = [o.id for o in cancelled if include_test or not o.is_test]
    if c_ids:
        held = set(await JiyunStock.filter(deleted_at=None, purchase__order_id__in=c_ids).values_list("purchase_id", flat=True))
        for p in await TaobaoPurchase.filter(order_id__in=c_ids, deleted_at=None).exclude(cn_status="cancelled").prefetch_related("order"):
            if p.id in held or p.refund_status != "none" or (p.memo and "[退款" in p.memo):
                continue
            o = p.order
            where = {"ordered": "판매처 발송 전 → 退款", "shipped": "운송 중 → 집운 재고로 (또는 拦截)",
                     "arrived": "창고 입고 → 집운 재고로", "problem": "문제 상태 → 확인"}.get(p.cn_status, p.cn_status)
            items.append(_task("cancel_followup", [o], f"취소됨({_kst(o.claim_at)}) · {where}",
                               f"구매 {p.id} 타오바오 {p.taobao_order_no}",
                               target={"kind": "purchase", "id": p.id, "code": p.taobao_order_no}))

    # 8) 집운 결제 안내 / 사용자 결제 대기 — 묶음 기준
    from services.order.bundle_service import bundle_dict
    for b in await JiyunBundle.filter(status__in=["open", "confirmed"]).order_by("id"):
        if b.is_test and not include_test:
            continue
        d = await bundle_dict(b)
        if not d["size"]:
            continue
        b_orders = [by_id[i] for i in await MarketOrder.filter(jiyun_bundle_id=b.id).exclude(stage="cancelled").values_list("id", flat=True) if i in by_id]
        if not b_orders or any(jy.get(o.id) for o in b_orders):
            continue
        # 소포 여러 개로 온 구매는 전부 입고돼야 함 (purchase_package · package_count)
        partial = []
        for o in b_orders:
            for p in buys.get(o.id, []):
                if p.package_count and p.package_count > 1:
                    got = await PurchasePackage.filter(purchase_id=p.id, status="arrived").count()
                    if got < p.package_count:
                        partial.append(f"구매 {p.id} 소포 {got}/{p.package_count}")
        if d["ready"] and not partial:
            if b.notified_at:
                items.append(_task("jiyun_pay_wait", b_orders, f"안내함 {_kst(b.notified_at)} · 사용자 집운 결제 대기",
                                   b.notice_note, target={"kind": "bundle", "id": b.id, "code": b.code}, since=_iso(b.notified_at)))
            else:
                items.append(_task("jiyun_pay_notice", b_orders, f"묶음 소포 {d['arrived']}/{d['total']} 전부 입고 → 집운 결제 안내",
                                   "안내 전 그 고객 주소 置顶 · 끝나면 POST /ops/bundles/{code}/notified",
                                   target={"kind": "bundle", "id": b.id, "code": b.code}))
        elif d["arrived"] or partial:
            items.append(_task("cn_track", b_orders, f"묶음 소포 {d['arrived']}/{d['total']} 입고 — 나머지 기다림",
                               ", ".join(partial) or None, target={"kind": "bundle", "id": b.id, "code": b.code}))

    # 8-2) 남은 소포 — 주문에 집운 기록이 있는데, 어느 집운 packages 에도 안 들어간 입고 소포(두 번째 박스 등)
    #      → 그 소포만 따로 집운 결제 안내 (11-19 Manager2 지적, OR-261117-0001). 안내했는지는 알림 key jiyun_pay_needed:package:{id}
    from models.ops.alert import AgentAlert
    for o in real:
        if not jy.get(o.id):
            continue
        in_jy = {str(n).replace(" ", "") for j in jy[o.id] for n in (j.packages or [])}
        for p in buys.get(o.id, []):
            for k in await PurchasePackage.filter(purchase_id=p.id, status="arrived").order_by("id"):
                if k.tracking_no in in_jy:
                    continue
                key = f"jiyun_pay_needed:package:{k.id}"
                a = await AgentAlert.get_or_none(key=key)
                tgt = {"kind": "package", "id": k.id, "code": k.tracking_no}
                if a and a.reported_at:
                    items.append(_task("jiyun_pay_wait", [o], f"남은 소포 안내함 {_kst(a.reported_at)} · 사용자 집운 결제 대기",
                                       f"{k.courier or ''} {k.tracking_no}".strip(), target=tgt, since=_iso(a.reported_at)))
                else:
                    items.append(_task("jiyun_pay_notice", [o], "이 주문의 남은 소포 입고 → 그 소포만 따로 집운 결제 안내",
                                       f"{k.courier or ''} {k.tracking_no} · 첫 집운 {', '.join(j.jiyun_no for j in jy[o.id])} · 안내하면 알림 key {key}"
                                       + (f" · {k.memo}" if k.memo else ""), target=tgt))

    # 8-4) 사용자가 결제한 집운인데 우리 기록 없음 (집운 동기화 jiyun_trade 기준)
    try:
        from services.ops.jiyun_sync import unrecorded
        for tr in await unrecorded():
            tr_buys = await TaobaoPurchase.filter(deleted_at=None, taobao_order_no__in=tr.first_orders or ["-"]).prefetch_related("order")
            os_ = []
            for p in tr_buys:
                if p.order and p.order not in os_:
                    os_.append(p.order)
            if os_ and all(o.is_test for o in os_) and not include_test:
                continue
            chk = {"match": "받는 곳 일치", "mismatch": "받는 곳 불일치 의심 — 바로 확인", "unknown": "받는 곳 확인 못 함"}.get(tr.receiver_check or "", "받는 곳 확인 전")
            items.append(_task("jiyun_record", os_, f"집운 결제 {tr.created_on} · {tr.status_desc or ''} · {chk}",
                               f"{tr.lp_no} · 결제주문 {tr.trade_id} · ¥{tr.fee_cny or '-'} · {tr.weight_kg or '-'}kg → POST /jiyun-shipments(/bundle) + 영수증·실측",
                               target={"kind": "jiyun_trade", "id": tr.id, "code": tr.lp_no}))
    except Exception as e:
        items.append(_task("jiyun_record", [], "집운 결제 기록 대조 실패", f"{type(e).__name__}", target={"kind": "jiyun_trade", "id": None, "code": None}))

    # 8-3) 열린 클레임 알림 (서버 자동 감지 auto:claims — 쿠팡 RU·UC·CC 미처리)
    for a in await AgentAlert.filter(kind="claim", resolved_at=None, source__startswith="auto:").order_by("first_at"):
        os_ = [o for o in await MarketOrder.filter(code__in=a.order_codes or [])] if a.order_codes else []
        items.append(_task("claim", os_, a.title, (a.body or "")[:300] or None,
                           target={"kind": "alert", "id": a.id, "code": a.key}, since=_iso(a.first_at)))

    # 9) 중국 구간 — 구매마다 물류 화면을 열던 'cn_track' 을 없애고(2026-12-10 사용자: 서버 동기화로 교체),
    #    동기화(POST /ops/cn-sync)가 2시간 안에 안 돌았으면 cn_sync_due 1건 + 예외(이상 소포·정체·미발송 지연·동기화 목록에 없음)만 cn_exception.
    #    묶음 일부 입고용 cn_track(target.kind=bundle) 은 위 8-1 에 그대로 있다.
    import re as _re
    from models.ops.health import TaobaoHealth
    now_utc = datetime.now(timezone.utc)
    active_p = [(o, p) for o in real for p in buys.get(o.id, []) if p.cn_status in ("ordered", "shipped")]
    if active_p:
        last_sync = await TaobaoHealth.filter(kind__in=["cn_inbound", "cn_consign"], ok=True).order_by("-created_at").first()
        last_at = last_sync.created_at if last_sync else None
        mt = [p.status_checked_at for _, p in active_p if p.status_source == "mtop" and p.status_checked_at]
        if mt and (not last_at or max(mt) > last_at):
            last_at = max(mt)
        if not last_at or now_utc - last_at > timedelta(minutes=CN_SYNC_EVERY_MIN):
            why = "아직 한 번도 안 돌았음" if not last_at else f"마지막 {_kst(last_at)} — {int((now_utc - last_at).total_seconds() // 60)}분 전"
            items.append(_task("cn_sync_due", [], f"중국 구간 동기화 필요 ({why})",
                               "cn-sync.md 수집 코드 → POST /ops/cn-sync (집운 목록 mtop 2~3번, 구매마다 화면 열지 않음)",
                               target={"kind": "cn_sync", "id": None, "code": "cn-sync"}, since=_iso(last_at)))
        for o, p in active_p:
            bought = p.purchased_at or p.created_at
            hrs = (now_utc - bought).total_seconds() / 3600 if bought else 0
            chg = p.cn_last_changed_at
            why = None
            if p.cn_stage == "ABNORMAL":
                why = "이상 소포 (물류 화면 확인)"
            elif p.cn_stage and p.cn_stage != "WAREHOUSE_PROCESS" and chg and now_utc - chg > timedelta(hours=CN_STALLED_H):
                why = f"{CN_STALLED_H // 24}일 이상 이동 없음"
            elif (p.cn_status == "ordered" or p.cn_stage == "SELLER_NOT_SHIPPED") and hrs > CN_SELLER_LATE_H:
                why = f"판매처 미발송 {int(hrs)}시간"
            elif p.cn_stage is None and last_at and hrs > 6:
                why = "동기화 목록에 안 나옴 (창고에 이미 있거나 누락)"
            if not why:
                continue
            txt = _re.sub(r"\d{7,}", "***", p.cn_last_text or "")[:120] or None   # 택배 기사 전화 등 숫자열은 가림
            items.append(_task("cn_exception", [o], why, txt, target={"kind": "purchase", "id": p.id, "code": p.taobao_order_no},
                               since=_iso(chg or p.status_checked_at or p.updated_at)))
    # 10) 집운 출고 확인 · 송장 → 마켓 발송처리
    for o in real:
        for j in jy.get(o.id, []):
            if j.status == "requested":
                items.append(_task("dispatch_check", [o], "집운 결제됨 · 출고 전", f"{j.jiyun_no}",
                                   target={"kind": "jiyun", "id": j.id, "code": j.jiyun_no}, since=_iso(j.requested_at)))
            elif j.status == "dispatched" and not has_invoice(o) \
                    and not (o.market in ("shop", "internal") and j.kr_tracking_no):
                # 자사몰·내부(TS) 주문은 마켓 발송처리가 없으므로 국내 송장이 집운 기록에 있으면 끝 (2026-11-29)
                why = f"국내 송장 {j.kr_courier or ''} {j.kr_tracking_no} → 마켓 발송처리" if j.kr_tracking_no \
                    else f"출고됨 · 국내 송장 없음 (B/L {j.hbl or '-'})"
                items.append(_task("invoice", [o], why, None, target={"kind": "jiyun", "id": j.id, "code": j.jiyun_no},
                                   since=_iso(j.dispatched_at)))

    # 11) 발송기한 (테스트 주문 포함, 마켓에 송장 없는 것)
    for o in orders:
        if o.claim_type or has_invoice(o):
            continue
        st = deadline_stage(o.ship_due_at, now)
        if not st:
            continue
        alerted = stage_rank(o.deadline_stage) >= stage_rank(st["stage"])
        items.append(_task("deadline", [o], f"{DEADLINE_LABEL.get(st['stage'], st['stage'])} · 기한 {st['due_on']}",
                           ("이미 알림" if alerted else "알릴 차례 — 알린 뒤 POST /ops/orders/{id}/mark {deadline_stage}")
                           + (" · 테스트 주문" if o.is_test else ""),
                           due_on=st["due_on"], stage=st["stage"], alerted=alerted))

    # 12) 집운 재고 14일 넘음 · 13) 환불 결과 대기
    for s in await JiyunStock.filter(deleted_at=None, status="available", created_at__lte=now - timedelta(days=STOCK_AGING_DAYS)):
        items.append(_task("stock_aging", [], f"보관 {(now - s.created_at).days}일 · {s.label[:40]}",
                           "반품(returned) 또는 손실(written_off)은 사용자 결정",
                           target={"kind": "stock", "id": s.id, "code": s.sku}))
    for p in await TaobaoPurchase.filter(deleted_at=None, refund_status="requested").prefetch_related("order"):
        if p.order.is_test and not include_test:
            continue
        items.append(_task("refund_wait", [p.order], f"退款 신청 {_kst(p.refund_requested_at)} · 결과 대기",
                           f"退款编号 {p.refund_no or '-'}", target={"kind": "purchase", "id": p.id, "code": p.taobao_order_no},
                           since=_iso(p.refund_requested_at)))

    items.sort(key=lambda t: (t["priority"], t.get("due_on") or "9999", t["order_codes"][0] if t["order_codes"] else ""))
    counts: dict[str, int] = {}
    for t in items:
        counts[t["type"]] = counts.get(t["type"], 0) + 1
    return {"generated_at": now.isoformat(), "total": len(items),
            "action": sum(1 for t in items if t["group"] == "action" and not t.get("alerted")),
            "counts": counts, "items": items}


# ------------------------------------------------------------ 회차 모드 (비용 줄이기, 2026-11-19 Manager2·사용자 "ㅇㅋ")
# 루틴은 회차 맨 앞에서 GET /ops/check-mode 를 부르고, full 일 때만 플레이북을 읽고 정식 점검을 한다.
URGENT_TYPES = ("claim", "pccc_ask", "pccc_track", "confirm", "naver_delay", "import_decl", "cancel_followup", "purchase", "us_purchase",
                "jiyun_pay_notice", "invoice", "jiyun_record")
US_TRACK_H = (9, 13, 17, 21)   # 아마존 발송 전 주문의 Track package 확인 회차 (KST)
RUN_EVERY_MIN = 120      # 루틴 간격 (12-10 사용자: 2시간마다, 낮 07·09·11·13·15·17·19·21시에만 — 밤에는 돌리지 않음)
NEW_WINDOW_MIN = 135     # 새 주문·클레임을 full 로 잡는 창 — 회차 간격(2시간)보다 넉넉히
DAILY_FULL_H = 7         # 강제 정식 점검은 하루 한 번, 그날 첫 회차 07시대 (12-10 사용자: 밤 회차 폐지로 04:30 → 07:00) — 서버가 모르는 브라우저 변화 확인
CN_SYNC_EVERY_MIN = 100   # 중국 구간 동기화 주기 — 루틴 간격(2시간)보다 짧게: 130분이면 격회로 건너뛰어 4시간 간격이 됨 (2026-12-11)
CN_STALLED_H = 72        # 소포 문구가 이만큼 안 바뀌면 예외
CN_SELLER_LATE_H = 48     # 판매처 미발송이 이만큼 넘으면 예외
NIGHT = range(1, 8)       # 01~07시: 할 일 없으면 skip (idle 과 같음, 표시만 다름)


async def check_mode(now: datetime | None = None) -> dict:
    """full(정식 점검) · idle(할 일 없음, 메모 없이 끝) · skip(밤 쉬는 회차) 중 하나와 이유."""
    from models.ops.alert import AgentAlert
    now = now or datetime.now(timezone.utc)
    k = now.astimezone(KST)
    t = await compute(False)
    reasons: list[str] = []
    urgent = [x for x in t["items"] if x["type"] in URGENT_TYPES]
    if t["counts"].get("stock_aging"):
        keys = {f"stock_aging:{x['target']['id']}" for x in t["items"] if x["type"] == "stock_aging"}
        seen = set(await AgentAlert.filter(key__in=list(keys)).values_list("key", flat=True))
        urgent += [x for x in t["items"] if x["type"] == "stock_aging" and f"stock_aging:{x['target']['id']}" not in seen]
    urgent += [x for x in t["items"] if x["type"] == "deadline" and not x.get("alerted")]
    # 아마존 배송 확인 (2026-12-19 사용자 "이번에꺼 잘 추적해야할듯") — 발송됐는데 국내 송장이 없으면 매 회차(수입신고 · 발송처리가 늦지 않게),
    #   아직 발송 전이면 09·13·17·21시 회차에만 Track package 확인
    urgent += [x for x in t["items"] if x["type"] == "us_track" and (not x["reason"].startswith("아마존 발송 전") or k.hour in US_TRACK_H)]
    if urgent:
        c: dict[str, int] = {}
        for x in urgent:
            c[x["type"]] = c.get(x["type"], 0) + 1
        reasons.append("할 일 " + " · ".join(f"{TASK_TYPE[a][0]} {n}" for a, n in c.items()))
    unrep = await AgentAlert.filter(reported_at=None, resolved_at=None).count()
    if unrep:
        reasons.append(f"안 전한 알림 {unrep}")
    since = now - timedelta(minutes=NEW_WINDOW_MIN)
    new_orders = await MarketOrder.filter(created_at__gte=since, is_test=False).count()
    new_claims = await MarketOrder.filter(claim_at__gte=since, is_test=False).count()
    if new_orders:
        reasons.append(f"새 주문 {new_orders}")
    if new_claims:
        reasons.append(f"새 클레임 {new_claims}")
    sent_decl = await ImportDeclaration.filter(deleted_at=None, status="sent").count()   # 전송 뒤 접수 전 — 오류통보는 통관 전에 고쳐야 함
    if reasons:
        mode = "full"
    elif k.hour == DAILY_FULL_H:
        mode, reasons = "full", ["하루 한 번 정식 점검 (07시 첫 회차, 브라우저로만 보이는 변화 확인)"]
    elif (t["counts"].get("jiyun_pay_wait") or t["counts"].get("dispatch_check") or sent_decl):
        why = [w for w, n in (("집운 결제 대기", t["counts"].get("jiyun_pay_wait")), ("출고 대기", t["counts"].get("dispatch_check")),
                               ("수입신고 접수 전", sent_decl)) if n]
        mode, reasons = "full", [" · ".join(why) + f" 있음 → 이번 회차({RUN_EVERY_MIN}분 간격)에 확인"]
    elif k.hour in NIGHT:
        mode, reasons = "skip", ["밤 회차 — 할 일 없음"]
    else:
        mode, reasons = "idle", ["할 일 · 새 주문 · 클레임 · 안 전한 알림 없음"]
    return {"mode": mode, "reasons": reasons, "at": now.isoformat(), "kst": k.strftime("%m-%d %H:%M"),
            "counts": t["counts"], "unreported": unrep, "new_orders": new_orders, "new_claims": new_claims}

