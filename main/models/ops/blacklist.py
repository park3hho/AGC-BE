from tortoise import fields
from tortoise.models import Model


class CustomerBlacklist(Model):
    """블랙리스트 (2026-12-01 사용자 "블랙리스트도 데이터베이스화 · 개발자 모드에서 볼 수 있게 · 무슨 제품 때문에 올라갔나")
    — 고객 귀책 취소·반품을 반복한 고객. 개인정보는 두지 않고 receiver_hash(수취인 해시)와 가린 이름만.
    incidents: 올라간 이유가 된 주문들 [{order_code, market, product_name, option_name, claim_type, claim_reason, claim_at, total_price, loss_krw}].
    status: active(등록) · released(해제). 새 주문의 receiver_hash 가 active 에 있으면 발주확인만 하고 구매는 보류."""
    id = fields.IntField(primary_key=True)
    receiver_hash = fields.CharField(max_length=64, unique=True)
    name_masked = fields.CharField(max_length=30, null=True)
    status = fields.CharField(max_length=10, default="active", index=True)
    reason = fields.CharField(max_length=300, null=True)
    incidents = fields.JSONField(default=list)
    severity = fields.CharField(max_length=2, default="하")   # 하·중·상 (2026-12-19 사용자) — 아래 SEVERITY 규칙은 services/ops/blacklist.py
    memo = fields.TextField(null=True)
    released_at = fields.DatetimeField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    updated_at = fields.DatetimeField(auto_now=True)

    class Meta:
        table = "customer_blacklist"
