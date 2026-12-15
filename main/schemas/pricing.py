from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field

from core.pricing_config import DEFAULT_FX_MARKUP_PCT
from core.shipping_config import BUNDLE_MAX_QTY

INT32_MAX = 2_147_483_647   # DB IntField(int4) 한계 — 넘으면 DB 오류(500)가 나므로 스키마에서 막는다


class OptionPriceIn(BaseModel):
    option_id: int
    bundle_qty: int = Field(default=1, ge=1, le=BUNDLE_MAX_QTY)               # 묶음 수 (1 = 조사 옵션 그대로)
    sale_price: int = Field(ge=1, le=INT32_MAX)                              # 판매가 (원)
    # 네이버 상품 나누기 직접 지정 (대표가+추가금 판매처만 의미 있음) — 안 보내면 자동
    listing_group: Optional[int] = Field(default=None, ge=1, le=50)          # 넣을 상품 번호
    is_base: bool = False                                                    # 그 상품의 대표 옵션


class ExchangeRateSave(BaseModel):
    """PUT /exchange-rate — 오늘 환율 직접 입력."""

    cny_krw: Decimal = Field(gt=0, le=10000, max_digits=12, decimal_places=4)            # 원/위안


class PricingSave(BaseModel):
    """PUT /products/{product_id}/pricing/{platform} — 그 판매처 설정 + 옵션 판매가 통째로 교체.
    Decimal 필드는 문자열("10.8")·숫자(10.8) 둘 다 받는다.
    옵션 중복 · 다른 조사 옵션은 contract 상 400 이라 여기(422)가 아니라 서비스에서 막는다."""

    survey_id: int
    fx_rate: Decimal = Field(gt=0, max_digits=12, decimal_places=4)                      # 저장 시점 환율 (원/위안) — 기록용
    fx_markup_pct: Decimal = Field(default=Decimal(DEFAULT_FX_MARKUP_PCT), ge=0, le=100, max_digits=5, decimal_places=2)
    # 배송비 (원) — 더 이상 쓰지 않는다 (옵션별 무게로 계산). 예전 FE 가 보내도 받아서 저장만 한다
    shipping_fee: Optional[int] = Field(default=None, ge=0, le=INT32_MAX)
    platform_fee_rate: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)     # 플랫폼 수수료 %
    payment_fee_rate: Decimal = Field(default=Decimal(0), ge=0, le=100, max_digits=5, decimal_places=2)
    option_prices: list[OptionPriceIn]                                                   # 빠진 옵션 = 판매가 없음
    # 대표 옵션 (네이버 추가금 0원) — option_prices 에 판매가가 있는 옵션이어야 한다. null = 자동
    base_option_id: Optional[int] = None


class BundleIn(BaseModel):
    """묶음 판매 옵션 채택 — 조사 옵션 × 묶음 수 (2 이상)."""
    option_id: int
    bundle_qty: int = Field(ge=2, le=BUNDLE_MAX_QTY)

class SalesChannelUpdate(BaseModel):
    """PUT /sales-channels/{key} — 판매처 설정 수정 (보낸 칸만). 수수료 null = 계산 꺼짐 (G마켓 · 옥션 확정 전)."""

    label: Optional[str] = Field(default=None, min_length=1, max_length=30)
    platform_fee_rate: Optional[Decimal] = Field(default=None, ge=0, lt=100, max_digits=5, decimal_places=2)
    payment_fee_rate: Optional[Decimal] = Field(default=None, ge=0, lt=100, max_digits=5, decimal_places=2)
    min_markup: Optional[Decimal] = Field(default=None, ge=1, le=10, max_digits=5, decimal_places=3)
    min_profit: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    round_unit: Optional[int] = Field(default=None, ge=1, le=10_000)
    card_fx_buffer: Optional[Decimal] = Field(default=None, ge=1, le=2, max_digits=6, decimal_places=4)
    required: Optional[dict[str, bool]] = None          # {"CN": true, "US": false}
    enabled: Optional[bool] = None
    sort: Optional[int] = Field(default=None, ge=0, le=999)
    memo: Optional[str] = Field(default=None, max_length=300)