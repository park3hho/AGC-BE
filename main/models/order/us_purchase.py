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
    # 배송 · 통관 · 국내 송장 (2026-12-19, migration 81) — 점검 루틴이 아마존 Track package 를 읽어 PATCH /ops/us-purchases/{id}
    carrier = fields.CharField(max_length=40, null=True)          # Apex·ECMS · Hanjin · UPS … (아마존 화면 그대로)
    hbl = fields.CharField(max_length=60, null=True)              # UNI-PASS 에서 조회된 H B/L (수입신고 B/L). 비면 tracking_no 로 조회
    shipped_at = fields.DatetimeField(null=True)
    delivered_at = fields.DatetimeField(null=True)
    customs_status = fields.CharField(max_length=40, null=True)   # UNI-PASS 통관진행상태
    customs_checked_at = fields.DatetimeField(null=True)
    customs_cleared_at = fields.DatetimeField(null=True)
    kr_courier = fields.CharField(max_length=20, null=True)       # core/shipping_config.COURIERS 키 (epost · lotte · hanjin …)
    kr_tracking_no = fields.CharField(max_length=60, null=True)   # 국내 택배 송장 — 들어오면 국내 배송 기록(DomesticShipment) · 마켓 발송처리
    note = fields.TextField(null=True)
    deleted_at = fields.DatetimeField(null=True)
    class Meta:
        table = "us_purchase"


