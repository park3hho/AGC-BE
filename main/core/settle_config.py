# core/settle_config.py
# 쿠팡 빠른정산 (2026-12-11) — 하나은행 정산채권 팩토링. 구매확정된 매출(판매자배송)의 정산대상액 90%가
# 구매확정 다음 날 셀러월렛에 먼저 들어오고, 나머지 10%는 기존 정산일(주정산 70/30 유보 지급일 · 월정산일)에 지급된다.
# 쿠팡 OpenAPI(매출내역 revenue-history · 지급내역 settlement-histories)에는 선지급·셀러월렛 정보가 없다(2026-12-11 확인)
#   → 화면의 빠른정산 금액·입금일은 '구매확정 다음 날 + 정산액 90%' 계산값(예상). 실제 입금액은 광고비·수수료 공제로 다를 수 있다.
# 켜고 끄는 곳: 아래 상수 FAST_SETTLE_ENABLED (운영 .env 의 FAST_SETTLE_ENABLED=0 이 있으면 그게 우선). 끄면 기존 70/30 정산 표시 그대로.
import os

FAST_SETTLE_ENABLED = os.getenv("FAST_SETTLE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
FAST_SETTLE_RATE_PCT = 90        # 먼저 들어오는 비율 (%)
FAST_SETTLE_LAG_DAYS = 1         # 구매확정(매출인식) 다음 날 입금
