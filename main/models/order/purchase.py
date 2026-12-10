from tortoise import fields

from models.base import BaseModel


class TaobaoPurchase(BaseModel):
    """타오바오 구매 1건 = 타오바오 주문번호 1개. 고객 주문(MarketOrder) 1건에 붙는 기록.
    기본은 고객 주문 1건 = 타오바오 주문 1건 (같은 고객 주문에 여러 개 붙는 것도 막지 않는다).
    중국 내 배송(판매처 → 집운 창고)까지 담는다. 집운 쪽 매칭(입고 번호 등)은 나중에 따로.
    바꿀 때마다 그 고객 주문의 OrderEvent 에 이전값 → 새값을 남긴다."""

    order = fields.ForeignKeyField("models.MarketOrder", related_name="taobao_purchases", on_delete=fields.RESTRICT)
    taobao_order_no = fields.CharField(max_length=40)               # 타오바오 주문번호 (订单号) — 살아 있는 구매끼리 겹치지 않게 (서비스에서 409)

    # 구매 (선택 입력)
    shop_name = fields.CharField(max_length=200, null=True)         # 판매처(가게) 이름
    item_url = fields.CharField(max_length=500, null=True)          # 산 상품 페이지
    items = fields.JSONField(default=list)                          # [{name, qty, price_cny}] — 옵션(맛·용량)·수량·단가
    paid_cny = fields.DecimalField(max_digits=12, decimal_places=2, null=True)   # 실제 결제 위안 (할인·배송비 반영 합계)
    # 주문서 付款详情 할인 줄 (2026-11-27 Manager2 "보완 ㄱ") — [{name, cny, multi}]. multi=수량 조건 할인(满N件·N件折·第二件).
    # null = 기록 안 함(모름), [] = 할인 없음. 매입가 1단위가 = (paid_cny + Σ multi 할인) ÷ 단위 수 (services/order/cost_sync.py)
    discounts = fields.JSONField(null=True)
    purchased_at = fields.DatetimeField(null=True)

    # 실제 결제 — 결제창 금액(통화 그대로)과 카드사·카카오페이가 실제로 청구한 원화 (2026-10-25)
    pay_method = fields.CharField(max_length=20, null=True)         # core/purchase_config.PAY_METHOD — card · kakaopay · alipay · other
    pay_currency = fields.CharField(max_length=3, null=True)        # 결제창 통화 USD · KRW · CNY
    pay_amount = fields.DecimalField(max_digits=12, decimal_places=2, null=True)  # 결제창 금액 (타오바오 결제 수수료 포함)
    charged_krw = fields.IntField(null=True)                        # 실제 청구 원화 (카드 해외수수료 등 포함)
    charged_status = fields.CharField(max_length=10, default="none")  # none 모름 · approved 승인 금액 · settled 청구 확정
    charged_at = fields.DatetimeField(null=True)                    # 승인(결제) 일시
    charged_source = fields.CharField(max_length=100, null=True)    # 어디서 확인했는지 (카드사 승인내역 · 카카오페이 결제내역 등)
    purchased_by = fields.ForeignKeyField(
        "models.User", related_name="taobao_purchases", null=True, on_delete=fields.SET_NULL
    )

    # 중국 내 배송 (판매처 → 집운 창고, 선택 입력)
    cn_status = fields.CharField(max_length=20, default="ordered")  # core/purchase_config.CN_STATUS
    shipped_at = fields.DatetimeField(null=True)                    # 판매처 발송
    cn_courier = fields.CharField(max_length=50, null=True)         # 중국 택배사 (中通·圆通·顺丰 …)
    cn_tracking_no = fields.CharField(max_length=60, null=True)     # 중국 운송장 번호
    arrived_at = fields.DatetimeField(null=True)                    # 집운 창고 입고
    status_source = fields.CharField(max_length=10, default="manual")   # manual(사람·에이전트 입력) · poll(나중에 폴링이 채움)
    status_checked_at = fields.DatetimeField(null=True)             # 폴링이 마지막으로 확인한 때
    cn_stage = fields.CharField(max_length=24, null=True)           # 서버 cn-sync 가 정하는 물류 단계 — SELLER_NOT_SHIPPED · IN_TRANSIT · NEAR_WAREHOUSE · WAREHOUSE_PROCESS · ABNORMAL (2026-12-10)
    cn_eta = fields.CharField(max_length=80, null=True)             # 타오바오가 알려 준 예상 도착 문구 (예: 预计12月12日前送至集运仓)
    cn_last_changed_at = fields.DatetimeField(null=True)            # 최신 물류 문구·단계가 마지막으로 바뀐 때 (3일 이상 이동 없음 판정용)
    cn_last_text = fields.CharField(max_length=500, null=True)      # 마지막으로 본 물류 문구 (예: "已安检待入库 08:53") — 점검이 메모 대신 여기 (2026-11-19)
    package_count = fields.IntField(null=True)                      # 판매처가 나눠 보낸 소포 수 ("N个包裹") — 모르면 비움, 소포 기록(purchase_package) 수보다 크면 입고 덜 됨

    # 환불 (타오바오 退款) — 메모 태그 '[退款 신청 …]' 대신 (2026-11-19)
    refund_status = fields.CharField(max_length=12, default="none")   # core/purchase_config.REFUND_STATUS
    refund_no = fields.CharField(max_length=40, null=True)          # 退款编号
    refund_cny = fields.DecimalField(max_digits=12, decimal_places=2, null=True)
    refund_requested_at = fields.DatetimeField(null=True)
    refund_done_at = fields.DatetimeField(null=True)                # 退款成功 · 거절 확인 시각

    memo = fields.TextField(null=True)
    created_by = fields.ForeignKeyField(
        "models.User", related_name="created_taobao_purchases", null=True, on_delete=fields.SET_NULL
    )
    deleted_at = fields.DatetimeField(null=True)                    # 소프트 삭제 — 추적 기록은 남는다

    class Meta:
        table = "taobao_purchase"


class PurchasePackage(BaseModel):
    """판매처가 한 구매를 여러 소포로 나눠 보낸 경우의 소포 하나 (2026-11-19 — 첫 소포만 입고됐는데 집운 결제 안내된 사고 뒤).

    소포가 하나라도 기록돼 있으면 구매의 창고 입고(cn_status=arrived)는 '모든 소포 입고 + package_count 이상'일 때만 된다."""

    purchase = fields.ForeignKeyField("models.TaobaoPurchase", related_name="packages", on_delete=fields.CASCADE)
    courier = fields.CharField(max_length=50, null=True)            # 중국 택배사
    tracking_no = fields.CharField(max_length=60)                   # 중국 운송장
    status = fields.CharField(max_length=12, default="shipped")     # shipped 운송 중 · arrived 창고 입고 · problem 이상 · returned 반송·환불 끝(입고 판단에서 뺌)
    shipped_at = fields.DatetimeField(null=True)
    arrived_at = fields.DatetimeField(null=True)
    last_text = fields.CharField(max_length=500, null=True)         # 마지막 물류 문구 (cn-sync 는 원문 — 택배 기사 이름·전화 포함 가능, 채팅·로그 출력 금지)
    stage = fields.CharField(max_length=24, null=True)              # cn-sync 단계 (TaobaoPurchase.cn_stage 와 같은 값)
    eta = fields.CharField(max_length=80, null=True)                # 예상 도착 문구
    abnormal_reason = fields.CharField(max_length=200, null=True)   # 이상 소포 사유 (拒收·破损·取消订单 등 원문 일부)
    first_seen_at = fields.DatetimeField(null=True)                 # 서버가 처음 본 때
    last_seen_at = fields.DatetimeField(null=True)                  # 서버가 마지막으로 본 때
    last_changed_at = fields.DatetimeField(null=True)               # 최신 문구·단계가 바뀐 때
    source = fields.CharField(max_length=16, null=True)             # mtop_inbound · manual
    memo = fields.CharField(max_length=300, null=True)

    class Meta:
        table = "purchase_package"


class OptionCostLog(BaseModel):
    """매입가 자동 갱신 이력 (2026-11-27 사용자 "마지막 매입가 연동해", Manager2 전달).
    타오바오 구매 1건 → 그 주문 옵션의 1단위가 = paid_cny ÷ (seller_code 묶음 × 주문 수량).
    applied=True 면 product_option.price_cny 를 old → new 로 바꿈, False 면 reason(제외 사유)만 남김."""
    option_id = fields.IntField(null=True, index=True)
    purchase_id = fields.IntField(index=True)
    order_id = fields.IntField(null=True)
    old_cny = fields.DecimalField(max_digits=12, decimal_places=2, null=True)
    new_cny = fields.DecimalField(max_digits=12, decimal_places=2, null=True)
    applied = fields.BooleanField(default=False)
    reason = fields.CharField(max_length=100, null=True)
    source = fields.CharField(max_length=10, default="auto")   # auto(구매 저장) · backfill

    class Meta:
        table = "option_cost_log"
