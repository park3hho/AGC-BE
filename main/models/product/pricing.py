from tortoise import fields
from tortoise.models import Model

from core.pricing_config import DEFAULT_FX_MARKUP_PCT, DEFAULT_FX_RATE, DEFAULT_SHIPPING_FEE, Platform
from models.base import BaseModel


class ProductPricing(BaseModel):
    """제품 1개의 판매처별 가격 설정. 제품 1 : 판매처별 1개.
    차익·마진율은 저장하지 않고 판매가 · 원가 · 수수료로 계산한다."""

    product = fields.ForeignKeyField("models.Product", related_name="pricings", on_delete=fields.CASCADE)
    # 기준으로 쓴 가격 조사 — RESTRICT (2026-11-18): 조사를 실제로 지우면(하드) 가격 책정·판매가가 통째로 CASCADE 되던 것을 막는다.
    #   앱은 조사를 소프트 삭제만 한다
    survey = fields.ForeignKeyField("models.PriceSurvey", related_name="pricings", on_delete=fields.RESTRICT)
    platform = fields.CharEnumField(Platform, max_length=20)

    # 환율 — 가격을 정한 시점 값으로 고정 (나중에 환율이 바뀌면 차익 변화를 비교할 수 있게)
    fx_rate = fields.DecimalField(max_digits=12, decimal_places=4, default=DEFAULT_FX_RATE)  # 고시 환율 (원/위안)
    fx_date = fields.DateField(null=True)                                       # 그 환율의 기준일 — 고정값이면 없음
    fx_markup_pct = fields.DecimalField(max_digits=5, decimal_places=2, default=DEFAULT_FX_MARKUP_PCT)  # 실결제 가산율 %

    shipping_fee = fields.IntField(default=DEFAULT_SHIPPING_FEE)                # 배송비 (원/개)
    platform_fee_rate = fields.DecimalField(max_digits=5, decimal_places=2)     # 플랫폼 수수료 %
    payment_fee_rate = fields.DecimalField(max_digits=5, decimal_places=2, default=0)  # 결제 수수료 %

    # 대표 옵션 — 네이버처럼 "대표가 + 옵션 추가금"으로 등록하는 판매처에서 추가금 0원인 옵션.
    # 비어 있으면 자동 (FE 가 추가금 한도를 만족하는 옵션을 고른다). 옵션이 지워지면 비운다
    base_option = fields.ForeignKeyField(
        "models.ProductOption", related_name="base_of_pricings", null=True, on_delete=fields.SET_NULL
    )

    class Meta:
        table = "product_pricing"
        unique_together = (("product", "platform"),)


class OptionPrice(BaseModel):
    """판매 옵션 1개의 판매처별 판매가 (원). 판매 옵션 = 제품 옵션(product_option, id 고정) × 묶음 수.
    묶음 수 1 = 옵션 그대로. 2 이상 = 그 옵션을 N개 묶어 한 상품으로 판다 (core/shipping_config 묶음 판매)."""

    pricing = fields.ForeignKeyField("models.ProductPricing", related_name="option_prices", on_delete=fields.CASCADE)
    option = fields.ForeignKeyField("models.ProductOption", related_name="prices", on_delete=fields.CASCADE)
    bundle_qty = fields.SmallIntField(default=1)     # 묶음 수 — 타오바오에서 이 옵션을 몇 개 사서 한 상품으로 파는지
    sale_price = fields.IntField()

    # 네이버처럼 "대표가 + 추가금" 판매처에서 추가금 한도를 넘는 옵션을 상품 여러 개로 나눠 등록할 때의 직접 지정값.
    # 자동 묶음(용량·입수별 → 가격)은 FE utils/pricing.naverListingPlan 이 계산하고, 여기엔 사람이 바꾼 것만 남는다.
    listing_group = fields.SmallIntField(null=True)   # 이 옵션을 넣을 상품 번호 (1부터) · null = 자동
    is_base = fields.BooleanField(default=False)      # 그 상품의 대표 옵션(추가금 0원)으로 직접 지정

    class Meta:
        table = "option_price"
        unique_together = (("pricing", "option", "bundle_qty"),)


class ExchangeRate(BaseModel):
    """외부 API 에서 받은 위안 환율 캐시 — 하루 1건. 외부 API 가 죽어도 마지막 값으로 계산한다."""

    date = fields.DateField(unique=True)
    cny_krw = fields.DecimalField(max_digits=12, decimal_places=4)
    source = fields.CharField(max_length=50)                                    # 받은 API 이름
    # 달러 · 엔화 (2026-12-13) — 같은 날 행에 함께. 못 받은 날은 비어 있고, 계산은 값이 있는 가장 최근 행을 쓴다
    usd_krw = fields.DecimalField(max_digits=12, decimal_places=4, null=True)   # 1달러당 원
    usd_source = fields.CharField(max_length=50, null=True)
    jpy100_krw = fields.DecimalField(max_digits=12, decimal_places=4, null=True)  # 100엔당 원 (1엔 기준 아님)
    jpy_source = fields.CharField(max_length=50, null=True)

    class Meta:
        table = "exchange_rate"


class ExchangeRateLog(BaseModel):
    """서버가 저장한 환율 기록 — 매시간 자동 · 지금 받아오기 · 직접 입력마다 한 줄씩 쌓는다 (추이 그래프).
    저장 시각 = created_at. 계산에 쓰는 값은 exchange_rate(하루 1건)이고, 이 표는 기록만."""

    cny_krw = fields.DecimalField(max_digits=12, decimal_places=4)
    source = fields.CharField(max_length=50)                                    # hana · open_er_api · manual
    observed_at = fields.CharField(max_length=40, null=True)                    # 출처가 알려준 기준 시각 (문자열 그대로)

    class Meta:
        table = "exchange_rate_log"


class ProductBundle(BaseModel):
    """판매 옵션으로 채택한 묶음 (제품 옵션 × N) — 판매가와 따로 남긴다 (2026-10-26).
    판매가는 사람이 가격 책정에서 정하므로, 채택만 하고 판매가가 빈 묶음이 있을 수 있다.
    빼면 deleted_at 을 채운다 (기록은 남긴다). 다시 넣으면 같은 줄을 살린다."""

    product = fields.ForeignKeyField("models.Product", related_name="bundles", on_delete=fields.CASCADE)
    option = fields.ForeignKeyField("models.ProductOption", related_name="bundles", on_delete=fields.CASCADE)
    bundle_qty = fields.SmallIntField()
    source = fields.CharField(max_length=10, default="manual")    # rule(10kg 제안 일괄) · manual(화면에서 추가)
    created_by = fields.ForeignKeyField("models.User", related_name="created_bundles", null=True,
                                        on_delete=fields.SET_NULL)
    deleted_at = fields.DatetimeField(null=True)

    class Meta:
        table = "product_bundle"
        unique_together = (("option", "bundle_qty"),)

class ShopSalePrice(Model):
    """자사몰 판매가 — 배송비 별도 (2026-11-27 사용자: "전부 한번에"). services/pricing/shop_calc.apply() 가 채운다.
    옵션 1개 = 기본 단위 1개, 묶음 없음. 가격 = 원가(price_cny × 환율) × 1.1 ÷ (1 − 3.52%), 100원 올림.
    SHOP-BE catalog 가 읽는다 (shop_app SELECT). 배송비는 주문 때 장바구니 전체로 따로 (jiyun_estimate.pack)."""
    option_id = fields.IntField(primary_key=True)
    product_id = fields.IntField(index=True)
    price = fields.IntField()
    cost_cny = fields.DecimalField(max_digits=10, decimal_places=2)
    fx = fields.DecimalField(max_digits=8, decimal_places=2)
    score = fields.DecimalField(max_digits=8, decimal_places=1, null=True)   # 운임부담점수 1개 기준 (2026-12-01, 상품별 표시)
    # 정가(무료배송가) = 100원 올림(price + 이 상품 1개만 보낼 때 집운 운임) (2026-12-01 사용자 — 자사몰에 보이는 가격.
    #   여러 개 담으면 정가 합 − 실제 판매가 만큼 다건구매 할인. 배송비 3,000원 · 상품 금액 3만 원 이상 무료는 SHOP-BE)
    list_price = fields.IntField(null=True)
    freight = fields.IntField(null=True)   # 이 상품 1개만 보낼 때 집운 운임(원) — AGC 화면 기초 데이터
    # 다건구매 할인점수 0~10 (2026-12-01 사용자) — 다른 상품과 함께 담을 때 이 상품 1개에서 빠지는 금액 ÷ 정가 × 10.
    #   빠지는 금액 = 1개 운임 − 함께 보낼 때 늘어나는 운임(점당 ¥4 × 환율 × 운임부담점수). 가벼울수록 높고 액체는 낮다
    discount_score = fields.DecimalField(max_digits=4, decimal_places=1, null=True)
    # 미국(아마존) 상품 (2026-12-13) — 원가 달러(상품가 + 배송비). 이 줄은 cost_cny = 0, fx = 달러 환율, freight = 0, list_price = price
    cost_usd = fields.DecimalField(max_digits=12, decimal_places=2, null=True)
    updated_at = fields.DatetimeField(auto_now=True)

    class Meta:
        table = "shop_sale_price"
