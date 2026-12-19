import os

TORTOISE_ORM = {
    "connections": {
        "default": os.getenv("DATABASE_URL"),
    },
    "apps": {
        "models": {
            "models": [
                # 새 모델 모듈은 여기에 추가해야 인식된다
                # product — 제품 + 가격 조사
                "models.product.product",
                "models.product.price_survey",
                "models.product.pricing",       # 판매처별 가격 설정 · 옵션 판매가 · 환율 캐시
                "models.product.sales_channel", "models.product.brand_registry", # 판매처 설정 — 수수료 · 완료 필수 (2026-12-15)
                "models.product.detail_page",   # 상세페이지(디자인) · 검수 기록 · S6 공통 안내
                "models.product.listing",       # 마켓 등록 기록 (쿠팡·네이버에 올린 상품)
                "models.product.competitor",    # 마켓 최저가 경쟁 확인 (2026-11-07)
                # user — 로그인 계정 · API 키(X-API-Key). 회사 계정·API 키·기본 정보는 HQ 로 옮김 (2026-10-30, services/hq_client.py)
                "models.user.user",
                                        "models.shipping.address", "models.shipping.overseas",   # 해외 직배송 운임 규칙 (아마존, 2026-12-15)   # 출고지·반품지 주소록 (마켓 주소 코드)
                "models.order.order",   # 마켓 주문 · 추적 기록(OrderEvent) · 수집 기록(OrderSyncRun)
                "models.order.purchase",   # 타오바오 구매 · 중국 내 배송 (마켓 주문과 다대다)
                "models.order.jiyun",   # 집운 기록 — 배송 요청 · 배송비 결제 · 출고 · 국제 운송장 · 국내 송장
                "models.order.domestic",   # 국내 배송 기록 — 국내 송장 · 마켓 발송처리 · 배송 조회 (2026-11-03)
                "models.order.document",   # 주문 증빙 파일 — 타오바오 영수증 · 집운 결제 내역 · 마켓 정산 내역
                "models.order.import_decl",   # 수입식품 구매대행 수입신고 (2026-11-11)
                "models.order.bundle",   # 집운 묶음 PRE_LP… — 받는 사람별 한 상자, 결제하면 LP 번호 (2026-11-16)
                "models.order.stock",   # 집운 가용재고 — 취소됐지만 환불 못 받은 소포를 다음 같은 주문에 씀 (2026-11-18)
"models.order.us_purchase",   # 미국 구매 (아마존) (2026-12-19)
                "models.order.measure",
                "models.ops.alert",
                "models.ops.health",    # 타오바오 호출·경고 기록 (2026-12-10)
                "models.ops.issue",       # 이슈 리포트 (2026-11-27)
    "models.ops.blacklist",   # 블랙리스트 (2026-12-01)
                "models.order.alipay",   # 알리페이 잔액 장부 — 충전 위안·원화, 결제는 선입선출 환율로 원화 계산 (2026-11-20)   # AI·서버 알림 기록 — 같은 알림 두 번 안 보내기 (2026-11-19)   # 옵션별 실측 — 보낸 상자의 무게·크기, 배송비 계산용 비공개 (2026-11-18)
                "aerich.models",
            ],
            "default_connection": "default",
        }
    },
    # 저장은 UTC, 조회도 UTC aware → isoformat() 으로 내려주면 FE 가 KST 로 표시
    "use_tz": True,
    "timezone": "UTC",
}


