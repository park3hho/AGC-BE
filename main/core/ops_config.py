"""30분 점검 규칙화 (2026-11-19) — 할 일 종류 · 알림 종류. 루틴 메모 대신 서버가 계산·기록한다."""

# AI·서버 알림 종류 (agent_alert.kind)
ALERT_KIND = {
    "order_new": "새 주문", "purchase_blocked": "구매 막힘", "alipay_low": "알리페이 잔액",
    "login_needed": "로그인 필요", "jiyun_pay_needed": "집운 결제 필요", "bundle_partial": "묶음 일부 입고",
    "package_partial": "소포 일부 입고", "jiyun_paid": "집운 결제 기록", "dispatched": "집운 출고",
    "invoice_sent": "송장 등록", "import_sent": "수입신고 전송", "import_error": "수입신고 오류",
    "claim": "취소·반품", "refund": "환불", "deadline_d3": "발송기한 D-3", "deadline_d1": "발송기한 D-1",
    "deadline_over": "출고지연", "stock_aging": "재고 오래됨", "card_confirmed": "카드값 확정", "shop_digest": "자사몰 유입", "risk": "놓침 위험 (매일 점검)", "cn_shipped": "판매처 발송", "cn_near": "창고 입고 직전", "cn_abnormal": "이상 소포",
    "cn_seller_late": "판매처 미발송 지연", "taobao_risk": "타오바오 호출 경고", "cn_stalled": "물류 정체", "cn_arrived": "창고 입고 확인", "cn_unmatched_parcel": "주문 안 붙은 입고 소포", "market_api": "마켓 연동 이상", "inquiry": "고객 문의", "other": "기타",
}
ALERT_LEVEL = {"info": "알림", "action": "할 일", "blocked": "막힘"}

# 할 일 종류 — (라벨, group, priority). group: action 지금 할 일 · wait 기다림(확인만)
TASK_TYPE = {
    "claim": ("클레임 확인", "action", 10),
    "pccc_ask": ("고객에게 통관부호 문자 보내기", "action", 12),     # 2026-12-23 — 통관부호 불일치·없음 → 폰으로 문자 (pccc-ask.md)
    "pccc_track": ("통관부호 답장 확인 (폰 문자함)", "action", 13),   # 2026-12-23 — 문자 보낸 뒤 답장 올 때까지 매 회차 읽기
    "confirm": ("발주확인", "action", 20),
    "naver_delay": ("네이버 발송지연", "action", 25),
    "import_decl": ("수입신고 내기", "action", 30),
    "import_status": ("수입신고 처리 확인", "action", 35),
    "cancel_followup": ("취소 뒤 환불·재고", "action", 40),
    "purchase": ("타오바오 구매", "action", 50),
    "us_purchase": ("미국 구매 (아마존)", "action", 50),
    "us_track": ("아마존 배송 확인 (Track package)", "wait", 92),   # 2026-12-19 — 발송 · 운송장 · 국내 송장 읽어 PATCH /ops/us-purchases/{id}
    "jiyun_record": ("사용자 집운 결제 기록", "action", 55),
    "jiyun_pay_notice": ("집운 결제 안내", "action", 60),
    "invoice": ("송장 → 마켓 발송처리", "action", 70),
    "deadline": ("발송기한", "action", 75),
    "dispatch_check": ("집운 출고 확인", "wait", 80),
    "stock_aging": ("재고 14일 넘음", "action", 85),
    "jiyun_pay_wait": ("집운 결제 대기 (사용자)", "wait", 88),
    "refund_wait": ("환불 결과 대기", "wait", 90),
    "cn_track": ("중국 물류 확인 (묶음 일부 입고)", "wait", 95),
    "cn_sync_due": ("중국 구간 동기화", "wait", 93),
    "cn_exception": ("중국 물류 예외 확인", "wait", 94),
}
STOCK_AGING_DAYS = 14
CANCEL_LOOKBACK_DAYS = 7

