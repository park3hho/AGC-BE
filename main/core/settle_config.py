# core/settle_config.py
# 쿠팡 빠른정산 (2026-12-11) — 하나은행 정산채권 팩토링. 구매확정된 매출(판매자배송)의 정산대상액 90%가
# 구매확정 다음 날 셀러월렛에 먼저 들어오고, 나머지 10%는 기존 정산일(주정산 70/30 유보 지급일 · 월정산일)에 지급된다.
# 쿠팡 OpenAPI(매출내역 revenue-history · 지급내역 settlement-histories)에는 선지급·셀러월렛 정보가 없다(2026-12-11 확인)
#   → 화면의 빠른정산 금액·입금일은 '구매확정 다음 날 + 정산액 90%' 계산값(예상). 실제 입금액은 광고비·수수료 공제로 다를 수 있다.
# 켜고 끄는 곳: 아래 상수 FAST_SETTLE_ENABLED (운영 .env 의 FAST_SETTLE_ENABLED=0 이 있으면 그게 우선). 끄면 기존 70/30 정산 표시 그대로(FAST_SETTLE_SINCE 무시).
# 정산 단계(2026-12-11 사용자 설계): 구매확정 → 정산 70%(시작일 이전 구매확정분, 기존 주정산) 또는 정산 90%(시작일 이후 구매확정분, 다음 날부터) → 정산완료.
import os

FAST_SETTLE_ENABLED = os.getenv("FAST_SETTLE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
FAST_SETTLE_RATE_PCT = 90        # 먼저 들어오는 비율 (%)
FAST_SETTLE_LAG_DAYS = 1         # 구매확정(매출인식) 다음 날 입금
# 빠른정산 시작일 — 구매확정일(settle_recognized_on)이 이 날짜 이후(포함)인 쿠팡 주문은 '정산 90%' 방식, 이전은 기존 70/30 주정산.
# 2026-12-11 셀러월렛 빠른정산금 이용내역으로 정함: 12/8 10:04 입금 +23,215원 = 12-07 구매확정 1건의 90% 계산값(23,215)과 일치,
#   12/9 17:42 입금 +290,151원 vs 12-08 구매확정 11건의 90% 계산 합계 291,384원(차이 1,233원 · 0.4% — 공제·환불 추정, 그래서 화면은 '예상').
#   12-05 구매확정 건은 예상 입금일 12/6 에 빠른정산 입금이 없었음(가입 12/5 시점 신청 진행중). 가입일을 더 정확히 알게 되면 이 한 줄만 바꾼다.
from datetime import date
FAST_SETTLE_SINCE = date(2026, 12, 7)


# 자사몰 결제대행(PG) 정산일 (2026-12-19) — 자사몰은 PG 가 결제일 기준으로 모아서 한 번에 보낸다 (구매확정과 상관없음).
#   portone = 포트원 → NHN KCP 카드: 월 1회, 결제한 달의 다음 달 8일 (KCP 계약 11-03 · 11월분 27,800원 → 12-08 26,822원 입금 확인)
#   kakao   = 카카오페이 단건결제: 월 정산 M+5영업일 = 결제한 달의 다음 달 5번째 영업일 (카카오페이 계약 안내 11-17)
#   naver   = 네이버페이: 아직 가맹 전 — 정산일 없음
#   8일이 주말·공휴일이면 다음 영업일로 본다(추정 — 실제 입금일이 다르면 여기만 고친다).
from datetime import date as _date, timedelta as _td

SHOP_PG_SETTLE = {"portone": ("day", 8), "kakao": ("bizday", 5)}
SHOP_PG_FEE_PCT = {"portone": 3.52, "kakao": 3.52}      # 3.2% + 부가세 (영중소 우대) — 예상 정산액용
KR_HOLIDAYS = {
    _date(2026, 12, 25), _date(2027, 1, 1), _date(2027, 2, 6), _date(2027, 2, 7), _date(2027, 2, 8), _date(2027, 2, 9),
    _date(2027, 3, 1), _date(2027, 3, 3), _date(2027, 5, 5), _date(2027, 5, 13), _date(2027, 6, 6), _date(2027, 8, 15), _date(2027, 8, 16),
    _date(2027, 9, 14), _date(2027, 9, 15), _date(2027, 9, 16), _date(2027, 10, 3), _date(2027, 10, 4), _date(2027, 10, 9),
    _date(2027, 10, 11), _date(2027, 12, 25),
}


def _biz(d: _date) -> bool:
    return d.weekday() < 5 and d not in KR_HOLIDAYS


def shop_settle_date(provider: str | None, paid_on: _date | None) -> _date | None:
    """자사몰 주문의 PG 정산(예정)일 — 결제일(KST) 기준. 규칙이 없는 PG 면 None."""
    rule = SHOP_PG_SETTLE.get((provider or "").lower())
    if not rule or not paid_on:
        return None
    first = _date(paid_on.year + (paid_on.month == 12), paid_on.month % 12 + 1, 1)
    kind, n = rule
    if kind == "day":
        d = first.replace(day=n)
        while not _biz(d):
            d += _td(days=1)
        return d
    d, cnt = first, 0
    while True:
        if _biz(d):
            cnt += 1
            if cnt == n:
                return d
        d += _td(days=1)

# 오픈마켓 정산일 (2026-12-19 사용자 "넣어") — 구매확정(구매결정)일 + N영업일, 주말·공휴일 건너뜀.
#   11번가 일반정산: 구매확정 +2영업일 전액 (파트너 1·2등급은 +1 — 등급 오르면 여기만 1로). 빠른정산은 가입 3개월 뒤 대상이라 아직 없음.
#   G마켓: 구매결정 다음 영업일. 옥션: 계좌송금이면 다음 영업일(판매예치금이면 즉시 — 송금 방식 바꾸면 0으로).
#   자동 구매확정: 셋 다 배송완료 8일째(주말 포함) — order_service.AUTO_DECIDE_DAYS.
MARKET_SETTLE_BIZDAYS = {"11st": 2, "gmarket": 1, "auction": 1}


def market_settle_date(market: str, decided_on: _date | None) -> _date | None:
    """구매확정일 → 정산(예정)일. 규칙이 없는 마켓이면 None."""
    n = MARKET_SETTLE_BIZDAYS.get(market)
    if n is None or not decided_on:
        return None
    d = decided_on
    while n > 0 or not _biz(d):
        d += _td(days=1)
        if _biz(d):
            n -= 1
    return d
