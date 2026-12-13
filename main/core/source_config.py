# core/source_config.py
# 구매처(소싱처) 상수 — 상품의 '구매 국가'와 '구매 플랫폼' 허용 값. 진실의 원천은 여기 (2026-12-13).
#   FE constants 의 같은 이름 목록과 코드가 같아야 한다. 코드는 영문 고정, 화면 이름만 바꿔도 된다.
#   기본값 CN · taobao = 기존 타오바오 구매 흐름. 구매 흐름·배송비·가격 계산은 이 값을 아직 보지 않는다 (후속 작업).

DEFAULT_SOURCE_COUNTRY = "CN"
DEFAULT_SOURCE_PLATFORM = "taobao"

SOURCE_COUNTRIES: dict[str, str] = {
    "CN": "중국",
    "US": "미국",
    "JP": "일본",
}

SOURCE_PLATFORMS: dict[str, str] = {
    "taobao": "타오바오",
    "amazon": "아마존",
    "rakuten": "라쿠텐",
    "other": "기타",
}


def check_source_country(v):
    if v is not None and v not in SOURCE_COUNTRIES:
        raise ValueError(f"구매 국가는 {' · '.join(SOURCE_COUNTRIES)} 중에서 골라 주세요.")
    return v


def check_source_platform(v):
    if v is not None and v not in SOURCE_PLATFORMS:
        raise ValueError(f"구매 플랫폼은 {' · '.join(SOURCE_PLATFORMS)} 중에서 골라 주세요.")
    return v