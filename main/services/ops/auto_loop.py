"""서버 자동 처리 루프 — AI 가 30분 점검에서 손으로 하던 일 중 규칙만으로 되는 것 (2026-11-19, 사용자: '서버로 규칙화할 건 규칙화').

OPS_AUTO_MINUTES(기본 10)마다 차례로:
  card   카드 결제 자동 대조 (services/ops/auto_card.py) — 항상 켬 (우리 DB 만 고침)
  shop_digest 자사몰 유입 하루 요약 → AI 알림 (auto_shop_digest.py, 매일 9시 지나 한 번)
  elevenst 11번가 수집 연속 실패 · 키 만료 30일 전 · 미답변 문의 → 알림 (auto_elevenst.py)
  product_db 등록 장부 파일(11번가 · G마켓·옥션) → market_listing · listing_block, 최근 실매입가 6시간마다 (product_db_sync.py)
  claims 쿠팡 출고중지 요청 · 반품 접수 · 취소 완료인데 출고중지 미처리 감지 → AI 알림 (auto_claims.py, 30분마다, 처리는 안 함)
마켓에 쓰는 일(네이버 발송지연 · 송장 발송처리)은 고객에게 보이므로 따로 스위치(기본 꺼짐)로 단다.
최근 결과는 LAST 에 두고 GET /ops/auto 로 본다."""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
MINUTES = int(os.getenv("OPS_AUTO_MINUTES", "10") or 0)
LAST: dict[str, dict] = {}


async def _job(name: str, fn) -> None:
    started = datetime.now(KST)
    try:
        res = await fn()
        LAST[name] = {"at": started.strftime("%Y-%m-%d %H:%M"), "ok": True, "result": res}
    except Exception as e:
        logger.exception(f"자동 처리 실패: {name}")
        LAST[name] = {"at": started.strftime("%Y-%m-%d %H:%M"), "ok": False, "error": type(e).__name__}


async def run_all() -> dict:
    from services.ops import auto_card, auto_claims, auto_elevenst, auto_shop_digest
    await _job("card", auto_card.run_once)
    await _job("claims", auto_claims.run_once)
    await _job("shop_digest", auto_shop_digest.run_once)
    await _job("elevenst", auto_elevenst.run_once)   # 11번가 수집 실패 · 키 만료 · 미답변 문의 · 첫 정산 (2026-12-15)
    from services.pricing import us_set
    await _job("us_set", us_set.apply)   # 미국 상품 세트 수량 N 빈 칸 채우기 · 옵션명/상품명 표기 (2026-12-15)
    from services.product import product_db_sync
    await _job("product_db", product_db_sync.run_once)   # 등록 장부(11번가 · G마켓·옥션) → DB, 최근 실매입가 (2026-12-18, 우리 DB 만)
    return LAST


async def ops_auto_loop() -> None:
    if MINUTES <= 0:
        return
    await asyncio.sleep(90)          # 서버 기동 직후 몰리지 않게
    while True:
        await run_all()
        await asyncio.sleep(MINUTES * 60)