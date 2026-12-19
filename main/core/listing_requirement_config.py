# core/listing_requirement_config.py
# 판매처별 등록 요건 — 진실의 원천 (2026-12-18 사용자: "판매처마다 필요한 자료 기준을 한 곳에").
#   화면(데이터베이스 · GET /product-db)과 등록 스크립트가 같은 표를 본다 (services/product/readiness.py 가 계산).
#   요건을 바꾸면 여기만 고친다. 등록 스크립트 안에 같은 검사를 다시 쓰지 않는다.
#   출처: scripts/market/cp_base.py · nv_base.py · st_new.py · esm_bulk.py · services/product/elevenst_listing.py (2026-12-18 대조)
from core.pricing_config import Platform

# 화면에 보이는 판매처 열 — 순서 = 등록이 이어지는 순서. platforms = market_listing.platform 값
#   esm = G마켓·옥션: 엑셀 일괄등록 한 번에 두 곳에 올라가고 장부도 하나라 한 칸으로 본다
CHANNELS = (
    {"key": "coupang", "label": "쿠팡", "platforms": (Platform.COUPANG.value,)},
    {"key": "naver", "label": "네이버", "platforms": (Platform.NAVER.value,)},
    {"key": "11st", "label": "11번가", "platforms": (Platform.ELEVENST.value,)},
    {"key": "esm", "label": "G마켓·옥션", "platforms": (Platform.GMARKET.value, Platform.AUCTION.value)},
    {"key": "shop", "label": "자사몰", "platforms": (Platform.SHOP.value,)},
)

# 요건 코드 → 화면에 보이는 사유 글 (명사형)
CHECKS = {
    "title": "판매용 제품명 없음",
    "photo": "대표 사진 없음",
    "detail": "상세페이지 승인 전",
    "export": "상세 이미지 없음",
    "price": "판매가 없음",
    "price_band": "운영 규칙(기본 옵션 1만 원 이상 15만 원 미만) 밖",
    "option_spread": "옵션가 차이 범위 밖 (-50%~+100% · 옵션 분리 필요)",
    "coupang_listed": "쿠팡 미등록",
    "coupang_sold": "쿠팡 판매 이력 없음",
    "st_listed": "11번가 미등록",
    "shop_hidden": "자사몰 숨김",
    "market_listed": "마켓 등록 없음",
    "detail_marks": "상세페이지 확인 안 된 칸 있음",
    # 막지는 않고 알려만 주는 것 (soft)
    "brand_coupang": "쿠팡 브랜드 승인 전",
}

# 판매처별 요건
#   countries  이 판매처에 올리는 구매 국가 (아니면 '대상 아님' — 막힘으로 세지 않는다)
#   export     상세 이미지를 어느 판매처용 내보내기에서 가져오나 (detail_page_export.platform)
#   price      판매가를 어느 판매처 가격에서 가져오나 (product_pricing.platform)
#   price_band 기본 옵션(가장 싼 낱개 옵션) 판매가 허용 범위 (원) — 우리 운영 규칙 (사용자 12/7 2만~15만, 12/19 "1만 원 이상 15만 원 미만" 으로 재조정)
#   needs      꼭 있어야 하는 것 (하나라도 빠지면 등록 불가)
#   needs_by_country  구매 국가에 따라 더 필요한 것 ('*' = 그 밖의 국가)
#   soft       빠져도 올라가지만 알려 주는 것
REQUIREMENTS = {
    "coupang": {
        "countries": ("CN", "US"), "export": "coupang", "price": "coupang",
        "price_band": (10000, 149999),   # 사용자 12/19 재조정: 1만 원 이상 15만 원 미만 (12/7 은 2만~15만)
        "needs": ("title", "photo", "detail", "export", "price", "price_band"),
        "soft": ("brand_coupang",),
    },
    "naver": {       # 2026-11-30 사용자 규칙: 쿠팡에서 실제로 팔린 상품만 네이버에 올린다
        "countries": ("CN",), "export": "naver", "price": "naver",
        "price_band": (10000, 149999),   # 12/19 사용자: 모든 마켓 기본 옵션 1만 원 이상 15만 원 미만
        "needs": ("title", "photo", "detail", "export", "price", "coupang_sold", "price_band"),
        "soft": (),
    },
    "11st": {        # 상세는 네이버용 이미지. 2026-12-18 사용자 "11번가 지마켓 옥션은 쿠팡에 판매 이력 없어도 올려도됨" — 다른 몰 등록에 묶지 않는다
        #   미국 상품도 대상 (2026-12-18 사용자 "다 올릴거야", Manager 3 전달 · 11번가 미국 상품 판매중 확인)
        "countries": ("CN", "US"), "export": "naver", "price": "11st",
        "price_band": (10000, 149999),   # 12/19 사용자: 모든 마켓 1만 원 이상 15만 원 미만
        "needs": ("title", "photo", "detail", "export", "price", "option_spread", "price_band"),   # 옵션 추가금 -50%~+100% (11번가 규칙, elevenst_listing.build_xml)
        "soft": (),
    },
    "esm": {         # 가격 = 11번가 판매가. 2026-12-18 사용자: 11번가 · 쿠팡 등록 여부와 무관
        #   옵션가 2만~15만 제외는 Manager2 판단(사용자 결정 아님, 12-18)이라 요건에 넣지 않는다 — 스크립트가 뺀 사유는 listing_block 으로 보인다
        "countries": ("CN", "US"), "export": "naver", "price": "11st",
        "price_band": (10000, 149999),   # 12/19 사용자: 모든 마켓 1만 원 이상 15만 원 미만 (G마켓·옥션도 같은 규칙)
        "needs": ("title", "photo", "detail", "export", "price", "price_band"),
        "soft": (),
    },
    "shop": {        # 자사몰 — 노출 조건은 SHOP/BE/main/services/catalog.py _ON_SALE 과 같게 둔다 (2026-12-18 대조)
        #   숨김이 아니고 자사몰 판매가가 있고, 미국 상품은 상세 승인 + 확인 안 된 [[칸]] 없음, 그 밖은 마켓 등록이 하나라도 있음
        "countries": ("CN", "US", "JP"), "export": None, "price": "shop",
        "needs": ("title", "photo", "price", "shop_hidden"),
        "needs_by_country": {"US": ("detail", "detail_marks"), "*": ("market_listed",)},
        "soft": (),
    },
}

# 마켓이 알려 준 상태(market_listing.status) 묶음 — 판매처 칸의 상태를 정한다. 비어 있으면(장부에서 옴) 판매중으로 본다
LIVE_STATUSES = ("승인완료", "판매중", "부분승인완료")
PENDING_STATUSES = ("승인대기중", "심사중", "임시저장", "임시저장중", "승인요청")
REJECTED_STATUSES = ("승인반려",)
STOPPED_STATUSES = ("판매중지", "판매종료", "상품삭제")

# 판매처 칸 상태 코드 → 화면 글
STATES = {
    "selling": "판매중",
    "pending": "승인 대기",
    "rejected": "반려",
    "stopped": "판매중지",
    "ready": "등록 가능",
    "blocked": "막힘",
    "na": "대상 아님",
}

# 고시정보 — 상세페이지 내용(detail_page.content.info.rows)이 정본. product 의 원재료·소비기한 칸은 판정에 쓰지 않는다
NOTICE_LABELS = ("브랜드 · 제조사", "원산지", "원재료", "소비기한", "보관 방법")
NOTICE_EMPTY = ("", "-", "상세페이지 참조", "상품 상세페이지 참조", "상세 참조")

# 자료 칸 — 화면 '빠진 자료' 필터 (코드 → 이름). 판매처 요건과 별개로 제품마다 있어야 하는 것
MATERIALS = {
    "link1": "1순위 매입링크",
    "link2": "차순위 매입링크",
    "price": "기록가격",
    "cost": "실매입가",
    "brand": "상표 연결",
    "tm": "상표번호",
    "barcode": "바코드",
    "notice": "고시정보",
    "detail": "상세 승인",
    "measure": "실측 무게·크기",
}

# 등록 금지 제품 (마켓 전부, 자사몰 제외) — {제품 id: 사유}
EXCLUDED_PRODUCTS = {872: "등록 금지 상품 (치이카와 캐릭터)"}

# 장부 파일 (등록 스크립트가 쓰는 곳) — services/product/product_db_sync.py 가 DB 로 옮긴다
LEDGER_ST = "/private/market/st_sent.json"          # 11번가 {제품 id: {prdNo, at, price, name}}
LEDGER_ESM = "/private/market/esm_sent.json"        # G마켓·옥션 {'제품 id' | '제품 id:옵션 id': {batch, name, at, g_no?, removed?}}
ESM_PREP = "/private/market/esm/prep.json"          # {rows, excluded:[{pid, reason}]}
ESM_PREPOPT = "/private/market/esm/prepopt.json"    # {rows, excluded:[{pid, key, reason, price}]}
CP_BLOCKED = "/private/market/cp_brand_blocked.txt"  # 쿠팡 브랜드 · GTIN 거절 {code|맛}\t브랜드\t메시지 (cp_new.py)
CP_DONE = "/private/market/cp_done.txt"             # 쿠팡 등록 완료 {code|맛|spid}
LISTING_SOURCE_LEDGER = "ledger"                    # market_listing.source — 장부에서 옮긴 줄


