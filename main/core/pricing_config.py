# core/pricing_config.py
# 가격 책정 상수 — 판매처 목록 · 기본값. 진실의 원천은 여기.

import math
from decimal import Decimal
from enum import Enum


class Platform(str, Enum):
    COUPANG = "coupang"
    NAVER = "naver"
    SHOP = "shop"          # 자사몰 eidofood.com (2026-10-29) — 마켓이 아니라 가격만 정한다. SHOP-BE 가 읽는다
    ELEVENST = "11st"      # 11번가 (2026-12-15) — 판매처 설정(sales_channel)으로 수수료 · 완료 기준
    GMARKET = "gmarket"    # G마켓 (ESM 수수료 확정 전 — 설정 꺼짐)
    AUCTION = "auction"    # 옥션 (ESM 수수료 확정 전 — 설정 꺼짐)


# 마켓 = 상품 등록 · 주문 수집 · "가격 책정 완료" 기준이 되는 판매처 (자사몰 제외)
MARKET_PLATFORMS = (Platform.COUPANG, Platform.NAVER)


# 배송비 기본값 (원/개) — 더 이상 계산에 쓰지 않는다 (2026-10-20).
#   배송비는 옵션 용량으로 무게를 잡아 집운 요금표로 계산한다 (core/shipping_config.py).
#   product_pricing.shipping_fee 컬럼을 채우는 기본값으로만 남아 있다.
DEFAULT_SHIPPING_FEE = 10000

# 환율 기본값 (원/위안) — exchange_rate 에 한 건도 없을 때 쓴다 (2026-10-19 사용자 지정)
DEFAULT_FX_RATE = 200


class FxSource(str, Enum):
    """exchange_rate.source — 환율을 어디서 받았는지. FE pricingConst.FX_SOURCE_LABEL 과 같아야 한다."""
    MANUAL = "manual"      # 환율 설정 화면에서 사람이 넣음 — 그날은 자동으로 덮어쓰지 않는다
    HANA = "hana"          # 하나은행 고시 매매기준율 (자동)
    OPEN_ER = "open_er_api"  # open.er-api (자동, 하나은행을 못 받을 때 예비)
    DEFAULT = "default"    # 저장된 환율이 없어 DEFAULT_FX_RATE 를 씀 (DB 에는 저장하지 않는 값)


# 환율 자동 받기 (2026-10-21) — services/pricing/fx_fetch.py
#   1순위 하나은행 고시 매매기준율: 네이버 금융 데이터 (키 불필요, 비공식 경로라 바뀔 수 있음)
#   2순위 open.er-api (키 불필요, 하루 1번 갱신)
#   한국수출입은행 공식 API 는 인증키가 필요해서 쓰지 않음
FX_HANA_URL = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_CNYKRW"
FX_OPEN_ER_URL = "https://open.er-api.com/v6/latest/CNY"
# 추이 그래프 — GET /exchange-rate?days= 최대 (서버가 저장한 기록 exchange_rate_log)
FX_TREND_MAX_DAYS = 400
FX_TREND_DAILY_AFTER_DAYS = 31  # 이보다 긴 기간은 하루 마지막 값 하나씩 (매시간 기록이라 1년이면 8천 줄)
FX_FETCH_TIMEOUT_SEC = 10
# 매일 이 시각(KST)에 오늘 환율을 한 번 받는다 — 하나은행 1회차 고시가 8시 25분쯤 나온다 (2026-10-21 확인)
FX_DAILY_HOUR = 9
FX_DAILY_MINUTE = 0
FX_RETRY_SEC = 600               # 못 받으면 10분 뒤 다시
FX_RETRY_MAX = 6                 # 최대 6번 (1시간) — 그래도 안 되면 다음 날, 그동안은 마지막 저장값
FX_SANE_MIN = 100               # 이 범위를 벗어난 값은 잘못 받은 것으로 보고 버린다 (원/위안)
FX_SANE_MAX = 400


# 달러 · 엔화 환율 (2026-12-13) — 위안과 같은 하나은행 고시(네이버 금융) 방식으로 매일 같은 시각에 함께 받는다 (못 받으면 open.er-api).
#   exchange_rate 의 같은 날 행에 usd_krw(1달러당 원) · jpy100_krw(100엔당 원 — 하나은행 고시 표기 그대로, 1엔 기준 아님)로 쌓는다.
#   USD 는 미국(아마존) 상품 자사몰 원가 계산에 쓴다 (shop_calc). JPY 는 수집 · 저장 · 조회까지만 (가격 계산 연결은 아직 안 함).
#   DEFAULT_USD_FX_RATE 는 한 번도 못 받았을 때만 쓰는 임시 대체값 (2026-12-13 사용자 지정 1,325.5).
DEFAULT_USD_FX_RATE = Decimal("1325.5")
FX_USD_HANA_URL = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_USDKRW"
FX_JPY_HANA_URL = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_JPYKRW"
FX_USD_OPEN_ER_URL = "https://open.er-api.com/v6/latest/USD"
FX_JPY_OPEN_ER_URL = "https://open.er-api.com/v6/latest/JPY"
FX_USD_SANE = (Decimal("800"), Decimal("2500"))       # 1달러당 원 — 벗어나면 잘못 받은 값
FX_JPY100_SANE = (Decimal("400"), Decimal("1500"))    # 100엔당 원


# 환율 설정 화면에 보여줄 최근 기록 수
FX_HISTORY_SIZE = 30

# 실결제 환율 가산율 (%) — 고시 환율 대비 카드·알리페이 수수료. 실제 결제 내역으로 확정 전까지 0
DEFAULT_FX_MARKUP_PCT = 0

# 카드 결제 환차 보정 (2026-12-11 사용자 지시: "즈푸바오 잔액결제에서 카드값(알리페이 연동 카드)으로 바꾼 게 1% 넘게 나가니까,
#   반영해서 기존 판매 가격에서 1.5%씩 다 올려라.") — 타오바오 결제를 알리페이 잔액에서 카드로 바꾸며 실제 결제 환율이 1% 넘게 불어난 만큼을 판매가에 얹는다.
#   판매가 = 100원 올림한 정책가 × CARD_FX_BUFFER 를 다시 100원 올림 (apply_card_fx_buffer). 매입가(price_cny)·환율·fx_markup_pct 는 그대로 —
#   fx_markup_pct 에 또 넣으면 이중으로 오른다. 값을 바꾸면 FE constants/pricingConst.js 의 CARD_FX_BUFFER 도 같이 바꾼다.
#   쓰는 곳: services/pricing/shop_calc.shop_price (자사몰), FE utils/pricing.js (쿠팡·네이버 가격 책정), competitor_service 마진 바닥.
CARD_FX_BUFFER = Decimal("1.015")


def apply_card_fx_buffer(price: int, unit: int = 100) -> int:
    """이미 unit 단위로 올림한 판매가에 카드 환차 보정을 곱하고 다시 unit 단위로 올림. 12-11 일괄 인상(현재가 × 1.015)과 같은 결과."""
    return int(math.ceil(Decimal(int(price)) * CARD_FX_BUFFER / unit)) * unit


# 판매처별 수수료 기본값 (%, VAT 포함) — 아직 저장 안 된 판매처 설정에 자동으로 넣는다 (2026-10-19 사용자 지정)
#   쿠팡: 플랫폼 = 식품 카테고리 판매수수료 10.6% + VAT → 11.66. 결제 = 0 (공식 안내상 판매수수료에 포함, 별도 결제수수료 없음)
#   네이버: 플랫폼 = 스마트스토어 판매수수료 3% (일반 유입, VAT 포함). 결제 = Npay 주문관리 수수료 일반 등급 3.63% (VAT 포함)
DEFAULT_FEE_RATES = {
    Platform.COUPANG: {"platform_fee_rate": "11.66", "payment_fee_rate": "0"},
    Platform.NAVER: {"platform_fee_rate": "3", "payment_fee_rate": "3.63"},
    # 자사몰: 판매수수료 없음. 결제 = 네이버페이 결제형 · 카카오페이 온라인 영세 등급 약 0.9~0.96% → 1%로 어림 (2026-10-26 조회)
    Platform.ELEVENST: {"platform_fee_rate": "13", "payment_fee_rate": "0"},   # 판매처 설정이 없을 때만 (시드와 같음)
    Platform.GMARKET: {"platform_fee_rate": None, "payment_fee_rate": "0"},
    Platform.AUCTION: {"platform_fee_rate": None, "payment_fee_rate": "0"},
    Platform.SHOP: {"platform_fee_rate": "0", "payment_fee_rate": "3.52"},   # KCP 일반가맹점 카드 3.2% + VAT (계약 메일 11-03, 영세 우대 1.72% 적용 전)
}
