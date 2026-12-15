from tortoise import fields

from models.base import BaseModel


class SalesChannel(BaseModel):
    """판매처 설정 (2026-12-15) — 가격 책정 계산값 · 완료 기준을 판매처마다 설정으로. 키는 core/pricing_config.Platform 값.
    required: 구매 국가별 '가격 책정 완료 · 디자인 대상'에 이 판매처 판매가가 꼭 있어야 하는지 {"CN": true, "US": false}.
    없는 나라 = false. 수수료가 비어 있으면(null) 계산 안 함 (G마켓 · 옥션 수수료 확정 전)."""

    key = fields.CharField(max_length=20, unique=True)
    label = fields.CharField(max_length=30)
    platform_fee_rate = fields.DecimalField(max_digits=5, decimal_places=2, null=True)   # 플랫폼 수수료 % (VAT 포함)
    payment_fee_rate = fields.DecimalField(max_digits=5, decimal_places=2, default=0)     # 결제 수수료 %
    min_markup = fields.DecimalField(max_digits=5, decimal_places=3, default="1.1")      # 판매가 하한 = 원가 × 이 값
    min_profit = fields.IntField(default=2000)                                           # 판매가 하한 = 원가 + 이 값 (원)
    round_unit = fields.IntField(default=100)                                            # 판매가 올림 단위 (원)
    card_fx_buffer = fields.DecimalField(max_digits=6, decimal_places=4, default="1.015")  # 카드 환차 보정 (판매가에 곱함, 1 = 없음)
    required = fields.JSONField(default=dict)                                            # {"CN": true, ...}
    enabled = fields.BooleanField(default=True)                                          # 가격 책정 화면에 보임
    is_market = fields.BooleanField(default=True)                                        # 마켓(등록 · 주문 수집) 여부 — 자사몰 false
    sort = fields.SmallIntField(default=0)
    memo = fields.CharField(max_length=300, null=True)

    class Meta:
        table = "sales_channel"