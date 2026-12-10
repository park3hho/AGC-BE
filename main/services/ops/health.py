"""타오바오 호출·경고 기록 서비스 (2026-12-10) — 얼마나 불렀고 접속 이상 문구가 몇 번 나왔는지 센다.

수집 코드는 호출 한 번마다 {kind, ok, ret, count, ms} 를 모아 같은 요청(health 필드)이나 POST /ops/taobao-health 로 보낸다.
서버가 키워드로 접속 이상을 판정하고, 24시간 안에 3번 이상이거나 연속 2회 수집 실패면 'taobao_risk' 알림을 하루 한 번 만든다."""

from datetime import datetime, timedelta, timezone

from models.ops.health import TaobaoHealth

KST = timezone(timedelta(hours=9))
KINDS = ("jiyun_list", "jiyun_detail", "cn_header", "cn_inbound", "cn_consign", "page_open", "warning")
RISK_WORDS = ("FAIL_SYS_USER_VALIDATE", "RGV587", "FAIL_SYS_ILLEGAL_ACCESS", "被挤爆啦", "punish", "访问异常", "滑块", "x5secdata", "验证")
RISK_ALERT_COUNT = 3        # 24시간 안 접속 이상 문구 이 횟수 이상이면 알림
FAIL_STREAK = 2             # 수집(목록·헤더) 연속 실패 이 횟수면 알림
SOURCE = "auto:taobao_health"


def is_risk(*texts: str | None) -> bool:
    s = " ".join(t for t in texts if t)
    return any(w.lower() in s.lower() for w in RISK_WORDS)


async def record(rows: list[dict], source: str = "routine") -> dict:
    """여러 줄을 한 번에 저장. 알 수 없는 kind 는 'warning' 이 아닌 것만 건너뛴다. 응답에 개인정보 없음."""
    saved = 0
    risky = 0
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        kind = str(r.get("kind") or "")[:20]
        if kind not in KINDS:
            continue
        ret = (str(r["ret"]) if r.get("ret") is not None else None)
        risk = bool(r.get("risk")) or is_risk(ret, r.get("note"))
        ok = bool(r.get("ok", True)) and not (kind == "warning")
        if kind == "warning":
            risk = True
        await TaobaoHealth.create(
            kind=kind, ok=ok, risk=risk, ret_summary=(ret[:80] if ret else None),
            item_count=_int(r.get("count")), elapsed_ms=_int(r.get("ms")),
            source=str(r.get("source") or source)[:10], note=(str(r["note"])[:200] if r.get("note") else None))
        saved += 1
        risky += 1 if risk else 0
    alert = await check_alert() if saved else None
    return {"saved": saved, "risk": risky, "alert": alert}


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


async def summary(hours: int = 24) -> dict:
    now = datetime.now(timezone.utc)
    hours = max(1, min(int(hours or 24), 168))
    since = now - timedelta(hours=hours)
    prev_since = since - timedelta(hours=hours)
    rows = await TaobaoHealth.filter(created_at__gte=since).order_by("created_at").values(
        "created_at", "kind", "ok", "risk")
    prev = await TaobaoHealth.filter(created_at__gte=prev_since, created_at__lt=since).values("risk", "ok")
    by_kind: dict[str, dict] = {}
    for r in rows:
        k = by_kind.setdefault(r["kind"], {"calls": 0, "fail": 0, "risk": 0})
        k["calls"] += 1
        k["fail"] += 0 if r["ok"] else 1
        k["risk"] += 1 if r["risk"] else 0
    # 시간대별(KST) 막대 — 최근 hours 시간, 오래된 것부터
    top = now.astimezone(KST).replace(minute=0, second=0, microsecond=0)
    buckets = []
    for i in range(hours - 1, -1, -1):
        s = top - timedelta(hours=i)
        buckets.append({"hour": s.strftime("%m-%d %H"), "calls": 0, "risk": 0})
    idx = {b["hour"]: b for b in buckets}
    for r in rows:
        b = idx.get(r["created_at"].astimezone(KST).strftime("%m-%d %H"))
        if b:
            b["calls"] += 1
            b["risk"] += 1 if r["risk"] else 0
    last_risk = await TaobaoHealth.filter(risk=True).order_by("-created_at").first()
    calls = len(rows)
    risk = sum(1 for r in rows if r["risk"])
    return {
        "hours": hours, "since": since.isoformat(), "calls": calls, "fail": sum(1 for r in rows if not r["ok"]), "risk": risk,
        "by_kind": by_kind, "hourly_kst": buckets,
        "last_risk_at": last_risk.created_at.isoformat() if last_risk else None,
        "prev": {"calls": len(prev), "risk": sum(1 for r in prev if r["risk"]), "fail": sum(1 for r in prev if not r["ok"])},
        "line": f"타오바오 상태: {hours}시간 호출 {calls} · 접속 이상 {risk}",
    }


async def check_alert() -> dict | None:
    """24시간 접속 이상 3회 이상 또는 수집 연속 2회 실패 → 'taobao_risk' 알림 (같은 날 한 번)."""
    from services.ops.alerts import raise_alert
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=24)
    risk_n = await TaobaoHealth.filter(created_at__gte=since, risk=True).count()
    last = await TaobaoHealth.filter(kind__in=["jiyun_list", "cn_header", "cn_inbound", "cn_consign"]).order_by("-created_at").limit(FAIL_STREAK).values("ok")
    streak = len(last) == FAIL_STREAK and all(not r["ok"] for r in last)
    if risk_n < RISK_ALERT_COUNT and not streak:
        return None
    day = now.astimezone(KST).strftime("%Y%m%d")
    why = f"24시간 접속 이상 문구 {risk_n}회" if risk_n >= RISK_ALERT_COUNT else f"수집 연속 {FAIL_STREAK}회 실패"
    r = await raise_alert(
        f"taobao_risk:{day}", "taobao_risk", f"타오바오 호출 경고 — {why}",
        "타오바오가 호출이 잦다는 신호를 보내고 있어요. 호출 횟수·간격을 줄이고 막힌 요청은 재시도하지 않는 게 좋아요. "
        "상세: GET /ops/taobao-health/summary", level="action", source=SOURCE)
    return {"new": r.get("new"), "why": why}