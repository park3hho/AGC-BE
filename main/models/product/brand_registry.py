from tortoise import fields

from models.base import BaseModel


class BrandRegistry(BaseModel):
    """브랜드 · 상표 관리 (2026-12-16) — 쿠팡 신규 브랜드 신청에 상표 출원번호가 필수라 브랜드마다 상표 · 쿠팡 브랜드 상태를 모은다.
    시드: cp_brand_blocked.txt 의 '브랜드 ID 필요' 브랜드 + Wing '내 브랜드' 등록분. 설정 화면은 나중 (FE)."""

    name_ko = fields.CharField(max_length=100, unique=True)      # 쿠팡에 쓰는 한글 표기
    name_zh = fields.CharField(max_length=100, null=True)        # 한자
    name_en = fields.CharField(max_length=100, null=True)        # 영문
    product_count = fields.IntField(null=True)                   # 브랜드 때문에 막힌 상품 수 (참고)
    tm_office = fields.CharField(max_length=10, null=True)       # 특허청 KIPRIS · CNIPA · USPTO · TIPO · JPO · EUIPO
    tm_app_no = fields.CharField(max_length=60, null=True)       # 상표 출원번호
    tm_reg_no = fields.CharField(max_length=60, null=True)       # 등록번호
    tm_class = fields.CharField(max_length=60, null=True)        # 상품류 (예 29·30·32)
    tm_owner = fields.CharField(max_length=200, null=True)       # 상표권자
    tm_status = fields.CharField(max_length=10, default="조회전")   # 조회전 · 확인 · 없음
    tm_source_url = fields.TextField(null=True)
    tm_checked_at = fields.DatetimeField(null=True)
    official_site_url = fields.TextField(null=True)
    logo_path = fields.TextField(null=True)
    photo1_path = fields.TextField(null=True)
    photo2_path = fields.TextField(null=True)
    coupang_brand_id = fields.CharField(max_length=30, null=True)   # KR-…
    coupang_status = fields.CharField(max_length=10, default="미신청")   # 미신청 · 신청중 · 승인 · 반려
    coupang_applied_at = fields.DatetimeField(null=True)
    coupang_note = fields.TextField(null=True)
    memo = fields.TextField(null=True)
    origin = fields.CharField(max_length=10, default="coupang")   # coupang (쿠팡 브랜드 신청 때문에 넣음) · auto (상세페이지 브랜드 글에서 자동 생성, 2026-12-18)
    deleted_at = fields.DatetimeField(null=True)

    class Meta:
        table = "brand_registry"
