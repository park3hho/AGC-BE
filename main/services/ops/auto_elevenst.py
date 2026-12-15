"""11번가 자동 감시 (2026-12-15 사용자 "내가 신경 안 쓰게") — OPS_AUTO_MINUTES 마다 (auto_loop).

- 수집 실패: 11번가 주문 수집(OrderSyncRun)이 연속 3회 실패 → 알림 market_api (key market_api:11st:collect). 다시 성공하면 끝남.
- API 키 만료: ELEVENST_KEY_EXPIRES(기본 2027-06-12, 추정) 30일 전부터 알림 (key market_api:11st:key_expiry:{날짜}).
- 상품 문의: 최근 3일 미답변 문의 → 알림 inquiry (key inquiry:11st:{문의번호}). 답변은 하지 않는다 (고객에게 보이는 일).
- 정산: 첫 정산 데이터가 오면 칸 이름을 알림으로 남긴다 (정산 반영 칸 확정용, 값은 안 남김).
알림은 GET /ops/alerts 에 쌓이고 2시간 점검 루틴이 보고한다."""
import os
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
KEY_EXPIRES = os.getenv("ELEVENST_KEY_EXPIRES", "2027-06-12")
FAIL_STREAK = 3
WARN_DAYS = 30


async def run_once() -> dict:
    from models.order.order import OrderSyncRun
    from services.ops.alerts import raise_alert, resolve_key
    from services.order import elevenst_client as ec
    out = {}
    # 1) 수집 연속 실패
    runs = await OrderSyncRun.filter(market="11st", finished_at__not_isnull=True).order_by("-id").limit(FAIL_STREAK)
    if len(runs) == FAIL_STREAK and all(not r.ok for r in runs):
        await raise_alert("market_api:11st:collect", "market_api", f"11번가 주문 수집 {FAIL_STREAK}회 연속 실패",
                          (runs[0].error or "")[:300], "blocked", source="auto:11st")
        out["collect"] = "fail"
    else:
        await resolve_key("market_api:11st:collect", "auto:11st")
        out["collect"] = "ok"
    # 2) 키 만료
    try:
        left = (date.fromisoformat(KEY_EXPIRES) - datetime.now(KST).date()).days
        out["key_days_left"] = left
        if left <= WARN_DAYS:
            await raise_alert(f"market_api:11st:key_expiry:{KEY_EXPIRES}", "market_api",
                              f"11번가 API 키 만료 {left}일 전 ({KEY_EXPIRES}, 추정)",
                              "11번가 OPEN API CENTER에서 키 연장 후 HQ elevenst_openapi 갱신", "action", source="auto:11st")
    except ValueError:
        pass
    now = datetime.now(KST)
    # 3) 미답변 상품 문의
    try:
        qs = await ec.questions(now - timedelta(days=3), now, "02")
        for q in qs:
            qid = q.get("brdInfoNo") or q.get("qnaNo") or q.get("brdInfoSeq") or q.get("prdQnaNo")
            if not qid:
                continue
            title = (q.get("brdInfoSbjct") or q.get("qnaTitle") or q.get("brdInfoCont") or "")[:80]
            await raise_alert(f"inquiry:11st:{qid}", "inquiry", f"11번가 상품 문의 (미답변)",
                              f"{(q.get('prdNm') or '')[:60]} · {title}", "action", target=f"11st:qna:{qid}", source="auto:11st")
        out["questions"] = len(qs)
    except Exception as e:
        out["questions_error"] = type(e).__name__
    # 4) 첫 정산 칸
    try:
        rows = await ec.settlements((now - timedelta(days=30)).strftime("%Y%m%d"), now.strftime("%Y%m%d"))
        out["settlements"] = len(rows)
        if rows:
            await raise_alert("market_api:11st:first_settlement", "market_api", "11번가 정산 데이터 첫 수신 — 칸 확인",
                              "받은 칸: " + ", ".join(sorted(rows[0].keys()))[:1500], "info", source="auto:11st")
    except Exception as e:
        out["settlements_error"] = type(e).__name__
    return out
