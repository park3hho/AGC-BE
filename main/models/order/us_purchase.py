from tortoise import fields

from models.base import BaseModel


class UsPurchase(BaseModel):
    """미국 구매 1건 = 아마존 주문번호 1개. 고객 주문(MarketOrder)에 붙는 기록 (2026-12-19).
    타오바오 구매(TaobaoPurchase)의 미국판 — 점검 루틴이 '구매 기록 없음' 으로 다시 사지 않게 하고, 단계를 처리중으로 만든다."""

    order = fields.ForeignKeyField("models.MarketOrder", related_name="us_purchases", on_delete=fields.RESTRICT)
    platform = fields.CharField(max_length=20, default="amazon")
    platform_order_no = fields.CharField(max_length=40)          # 아마존 주문번호 (예: 114-xxxxxxx-xxxxxxx)
    asin = fields.CharField(max_length=20, null=True)
    item_usd = fields.DecimalField(max_digits=10, decimal_places=2, null=True)    # 상품값
    ship_usd = fields.DecimalField(max_digits=10, decimal_places=2, null=True)    # 아마존 배송비
    tax_usd = fields.DecimalField(max_digits=10, decimal_places=2, null=True)
    total_usd = fields.DecimalField(max_digits=10, decimal_places=2, null=True)   # 카드 결제 합계
    status = fields.CharField(max_length=20, default="ordered")   # ordered · shipped · delivered · cancelled
    tracking_no = fields.CharField(max_length=60, null=True)
    eta = fields.CharField(max_length=40, null=True)              # 도착 예정 (원문)
    purchased_at = fields.DatetimeField(null=True)
    note = fields.TextField(null=True)
    deleted_at = fields.DatetimeField(null=True)
    class Meta:
        table = "us_purchase"


