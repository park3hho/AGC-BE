from tortoise import fields

from models.base import BaseModel


class OverseasShipRule(BaseModel):
    """해외 직배송 운임 규칙 (2026-12-15) — 아마존 글로벌(미국 → 한국) 운임을 실측해 정한 규칙. 설정 › 배송 화면에서 보고 고친다.
    운임 = 주문(발송) 1건당 기본료 + 상품 1개마다 개당 운임. 개당 운임 = 옵션의 1개 주문 배송비(product_option.ship_usd) − 기본료.
    수량에 선형 (무게 비례, 50파운드까지 확인). 한 주문에 여러 상품을 담아도 기본료는 한 번.
    예: 블룸 12캔 1→2→3→5개 $18.79→$31.28→$43.77→$68.74 (개당 +$12.49), 블룸+몬스터 한 주문 $39.23 = 18.79+26.74−6.30."""

    key = fields.CharField(max_length=30, unique=True)            # amazon_us_kr
    name = fields.CharField(max_length=60)                        # 아마존 글로벌 (미국 → 한국)
    base_usd = fields.DecimalField(max_digits=8, decimal_places=2)    # 주문 1건당 기본료 ($) — 실측 6.30
    duty_free_usd = fields.DecimalField(max_digits=8, decimal_places=2, null=True)   # 목록통관 면세 한도 ($, 미국산 200) — 넘으면 표시만
    est_item_base_usd = fields.DecimalField(max_digits=8, decimal_places=2, null=True)   # 배송비 모를 때 개당 운임 추정 = 이 값 + 파운드당 × 무게
    est_per_lb_usd = fields.DecimalField(max_digits=8, decimal_places=2, null=True)      # (12/16, 187개 회귀: 2.46 + 1.10/lb, 과자처럼 부피 큰 상품은 적게 나옴)
    measured_on = fields.DateField(null=True)                    # 실측일
    evidence = fields.TextField(null=True)                       # 근거 (실측 화면 · 공식 안내)

    class Meta:
        table = "overseas_ship_rule"
