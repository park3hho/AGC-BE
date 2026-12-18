from datetime import date
from decimal import Decimal
from typing import Optional

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator

from core.source_config import check_source_platform
from schemas.common import check_photo_url, check_url, clean_str


class PriceSurveyOptionIn(BaseModel):
    option1: str = Field(max_length=200)
    option2: Optional[str] = Field(default=None, max_length=200)
    # 위안 가격 — 구매 국가가 CN 등인 제품은 필수, 미국(US) 제품은 안 보내도 된다 (서비스가 제품 구매 국가로 확인, 2026-12-13)
    price_cny: Optional[Decimal] = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    # 달러 기준 원가 (2026-12-13, 미국 아마존 상품) — 상품가 · 아마존이 보여 주는 한국행 배송비 (상품 1개 기준). 없어도 됨
    price_usd: Optional[Decimal] = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    ship_usd: Optional[Decimal] = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    photo_url: Optional[str] = Field(default=None, max_length=1000)     # 옵션별 사진 (예: 맛별 사진)
    barcode: Optional[str] = Field(default=None, max_length=20)          # 바코드 (GTIN 숫자 8~14자리), 모르면 비움

    @model_validator(mode="after")
    def validate_price(self):
        if self.price_cny is None and self.price_usd is None:
            raise ValueError("가격(위안 또는 달러)을 입력해주세요.")
        return self

    @field_validator("option1")
    @classmethod
    def validate_option1(cls, v):
        v = clean_str(v)
        if not v:
            raise ValueError("옵션1을 입력해주세요.")
        return v

    @field_validator("barcode")
    @classmethod
    def validate_barcode(cls, v):
        return check_barcode(v)

    @field_validator("option2")
    @classmethod
    def validate_option2(cls, v):
        return clean_str(v)

    @field_validator("photo_url")
    @classmethod
    def validate_photo_url(cls, v):
        return check_photo_url(v)


class PriceSurveyCreate(BaseModel):
    product_code: str = Field(max_length=50)
    # code 는 BE 가 조사일 기준으로 발급한다 (RS-YYMMDD-XXXX, utils/code_gen.py)
    survey_date: date
    photo_url: Optional[str] = Field(default=None, max_length=1000)
    # 구매처 링크 — 중립 별칭 purchase_url 도 받는다 (2026-12-13, 컬럼 이름은 taobao_url 그대로)
    taobao_url: str = Field(max_length=1000, validation_alias=AliasChoices("taobao_url", "purchase_url"))
    coupang_min_price: Optional[int] = Field(default=None, ge=0)
    coupang_url: Optional[str] = Field(default=None, max_length=1000)
    naver_min_price: Optional[int] = Field(default=None, ge=0)
    naver_url: Optional[str] = Field(default=None, max_length=1000)
    # 매입 링크 우선순위 (2026-12-18) — 1 = 지금 사는 곳 (현재 원가 · 구매 흐름 기준), 2·3 = 차순위. 차순위 조사는 현재 원가를 바꾸지 않는다
    priority: int = Field(default=1, ge=1, le=9)
    source_platform: Optional[str] = Field(default=None, max_length=20)   # 이 링크의 매입처 코드 — 비면 제품 값
    shop_name: Optional[str] = Field(default=None, max_length=200)        # 판매자 (상점 이름)
    options: list[PriceSurveyOptionIn] = Field(min_length=1)

    @field_validator("product_code")
    @classmethod
    def validate_product_code(cls, v):
        v = clean_str(v)
        if not v:
            raise ValueError("제품 코드를 입력해주세요.")
        return v

    @field_validator("taobao_url")
    @classmethod
    def validate_taobao_url(cls, v):
        v = check_url(v)
        if not v:
            raise ValueError("타오바오 링크를 입력해주세요.")
        return v

    @field_validator("photo_url")
    @classmethod
    def validate_photo_url(cls, v):
        return check_photo_url(v)

    @field_validator("coupang_url", "naver_url")
    @classmethod
    def validate_urls(cls, v):
        return check_url(v)

    @field_validator("source_platform")
    @classmethod
    def validate_source_platform(cls, v):
        return check_source_platform(clean_str(v) or None)

    @field_validator("shop_name")
    @classmethod
    def validate_shop_name(cls, v):
        return clean_str(v) or None

    @model_validator(mode="after")
    def check_duplicate_options(self):
        _check_duplicate_options(self.options)
        return self


def _check_duplicate_options(options) -> None:
    seen = set()
    for o in options:
        key = (o.option1, o.option2)
        if key in seen:
            raise ValueError(f"같은 옵션이 두 번 들어 있습니다: {o.option1} / {o.option2 or '-'}")
        seen.add(key)


class PriceSurveyUpdate(BaseModel):
    """보낸 필드만 바꾼다 (model_dump(exclude_unset=True)).
    survey_date · product_code 는 조사 코드번호와 묶여 있어 바꿀 수 없다.
    options 를 보내면 이 조사의 옵션 목록을 그것으로 맞춘다 (2026-11-18 옵션 구조 정규화): 같은 (옵션1, 옵션2)
    (공백·대소문자 무시)는 제품 옵션 id 를 그대로 두고 가격·표기만 고친다. 목록에서 빠진 옵션만 지운다(소프트, 판매가 삭제) —
    빠진 옵션을 살아 있는 마켓 등록이 쓰면 409. 이름·사진만 고칠 때는
    PATCH /price-surveys/{id}/options/{option_id} (PriceSurveyOptionPatch) 를 쓴다."""

    photo_url: Optional[str] = Field(default=None, max_length=1000)
    taobao_url: Optional[str] = Field(default=None, max_length=1000, validation_alias=AliasChoices("taobao_url", "purchase_url"))
    coupang_min_price: Optional[int] = Field(default=None, ge=0)
    coupang_url: Optional[str] = Field(default=None, max_length=1000)
    naver_min_price: Optional[int] = Field(default=None, ge=0)
    naver_url: Optional[str] = Field(default=None, max_length=1000)
    # 매입 링크 우선순위 (2026-12-18) — 1 = 지금 사는 곳 (현재 원가 · 구매 흐름 기준), 2·3 = 차순위. 차순위 조사는 현재 원가를 바꾸지 않는다
    priority: Optional[int] = Field(default=None, ge=1, le=9)
    source_platform: Optional[str] = Field(default=None, max_length=20)   # 이 링크의 매입처 코드 — 비면 제품 값
    shop_name: Optional[str] = Field(default=None, max_length=200)        # 판매자 (상점 이름)
    options: Optional[list[PriceSurveyOptionIn]] = Field(default=None, min_length=1)

    @field_validator("taobao_url")
    @classmethod
    def validate_taobao_url(cls, v):
        v = check_url(v)
        if not v:
            raise ValueError("타오바오 링크는 비울 수 없습니다.")
        return v

    @field_validator("photo_url")
    @classmethod
    def validate_photo_url(cls, v):
        return check_photo_url(v)

    @field_validator("coupang_url", "naver_url")
    @classmethod
    def validate_urls(cls, v):
        return check_url(v)

    @field_validator("source_platform")
    @classmethod
    def validate_source_platform(cls, v):
        return check_source_platform(clean_str(v) or None)

    @field_validator("shop_name")
    @classmethod
    def validate_shop_name(cls, v):
        return clean_str(v) or None

    @field_validator("options")
    @classmethod
    def validate_options(cls, v):
        if v is None:
            raise ValueError("옵션은 비울 수 없습니다.")
        _check_duplicate_options(v)
        return v

class PriceSurveyOptionPatch(BaseModel):
    """옵션 1개를 그 자리에서 고친다 (id 유지 → 저장된 판매가·마켓 등록 연결이 그대로 남는다).
    price_cny 는 여기서 바꾸지 않는다 (가격이 바뀌면 판매가 재계산이 필요하므로 별도 작업)."""

    option1: Optional[str] = Field(default=None, max_length=200)
    option2: Optional[str] = Field(default=None, max_length=200)
    photo_url: Optional[str] = Field(default=None, max_length=1000)
    barcode: Optional[str] = Field(default=None, max_length=20)          # "" 나 null 이면 비움
    # 규격 구조 칸 (2026-11-22) — 보내면 spec_source='manual', spec_checked=true 로 저장 (자동 해석이 더는 덮어쓰지 않음).
    # spec_source='auto' 를 보내면 option2 로 다시 자동 해석. spec_checked 만 보내면 확인 표시만 바뀜
    unit_amount: Optional[Decimal] = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    unit: Optional[str] = Field(default=None, max_length=8)
    unit_count: Optional[int] = Field(default=None, ge=1, le=100000)
    count_word: Optional[str] = Field(default=None, max_length=8)
    pack_count: Optional[int] = Field(default=None, ge=1, le=10000)
    total_count: Optional[int] = Field(default=None, ge=1, le=1000000)
    spec_note: Optional[str] = Field(default=None, max_length=200)
    spec_checked: Optional[bool] = None
    spec_source: Optional[str] = None

    @field_validator("unit")
    @classmethod
    def validate_unit(cls, v):
        if v is None or v == "":
            return None
        u = {"g": "g", "kg": "kg", "ml": "ml", "l": "L"}.get(v.strip().lower())
        if not u:
            raise ValueError("단위는 g · kg · ml · L 중 하나입니다.")
        return u

    @field_validator("spec_source")
    @classmethod
    def validate_spec_source(cls, v):
        if v is not None and v not in ("auto", "manual"):
            raise ValueError("spec_source 는 auto · manual 중 하나입니다.")
        return v

    @field_validator("count_word", "spec_note")
    @classmethod
    def validate_spec_text(cls, v):
        return clean_str(v)

    @field_validator("option1")
    @classmethod
    def validate_option1(cls, v):
        v = clean_str(v)
        if not v:
            raise ValueError("옵션1은 비울 수 없습니다.")
        return v

    @field_validator("barcode")
    @classmethod
    def validate_barcode(cls, v):
        return check_barcode(v)

    @field_validator("option2")
    @classmethod
    def validate_option2(cls, v):
        return clean_str(v)

    @field_validator("photo_url")
    @classmethod
    def validate_photo_url(cls, v):
        return check_photo_url(v)


def check_barcode(v: Optional[str]) -> Optional[str]:
    """바코드(GTIN) — 공백·하이픈은 지우고 숫자 8~14자리만 받는다. 빈 값은 None."""
    v = clean_str(v)
    if v is None:
        return None
    v = v.replace(" ", "").replace("-", "")
    if not v.isdigit() or not 8 <= len(v) <= 14:
        raise ValueError("바코드는 숫자 8~14자리로 입력해주세요.")
    return v
