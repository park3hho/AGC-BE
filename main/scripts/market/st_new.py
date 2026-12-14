"""11번가 신규 등록 (2026-12-15) — 쿠팡 판매 이력 있는 검증 상품만.

기본은 드라이런: XML 을 만들어 /private/market/st_dry/ 에 저장하고 점검 결과만 출력한다.
실제 등록은 --send 를 줄 때만. 사용자 확정(판매가·반품/교환비·등록 승인) 전에는 쓰지 않는다.

XML · 가격 · 점검은 services/product/elevenst_listing.full_preview 하나로 (2026-12-15 Developer 3 합침 — 명세 항목은 Developer 2 확인분 그대로).
11번가 공식 명세(openapi.11st.co.kr 상품등록/신규상품등록, 2026-12-15 확인):
- 필수 추가: forAbrdBuyClf(02 해외판매대행) · rmaterialTypCd · suplDtyfrPrdClfCd · dlvClf(02 업체배송) · asDetail · rtngExchDetail
  · ProductNotification(가공식품 891031, 값은 쿠팡 라이브 상품의 고시정보 그대로)
- 옵션: 싱글옵션(optSelectYn · colTitle · ProductOption[useYn, colOptPrice, colValue0, colCount, colSellerStockCd]).
  옵션값 30자 · 특수문자 제한, 옵션가 기본가의 -50%~+100%.
- 사진: prdImage01~04 (05 없음). 검색 태그(ProductTag)는 로드샵·아울렛 셀러 전용이라 넣지 않는다.
- 카테고리: 과자·케이크·파이·라탸오 → 스낵/쿠키, 젤리 → 캔디/초콜릿/젤리 (preview 오분류 보정, 차파이는 음료).
- 배송: 무료, 제주/도서산간 제외(쿠팡 remoteAreaDeliverable=N 과 같게).

사용: PYTHONPATH=/app python scripts/market/st_new.py [pid ...] [--send]
"""
import asyncio, json, os, re, sys
from pathlib import Path

from tortoise import Tortoise
from database import TORTOISE_ORM
from models.order.order import MarketOrder
from models.product.listing import MarketListing
from services.product import elevenst_listing as el

OUT = Path("/private/market/st_dry")
async def main(argv):
    send = "--send" in argv
    pids = [int(a) for a in argv if a.isdigit()]
    await Tortoise.init(config=TORTOISE_ORM)
    if not pids:
        spids = {o.market_product_id for o in await MarketOrder.filter(market="coupang", is_test=False).exclude(stage="cancelled") if o.market_product_id}
        pids = sorted({l.product_id for l in await MarketListing.filter(platform="coupang", deleted_at=None, market_product_id__in=list(spids))})
    OUT.mkdir(parents=True, exist_ok=True)
    summary = []
    for pid in pids:
        r = await el.full_preview(pid)
        if not r.get("ok"):
            summary.append({"pid": pid, "skip": r.get("reason")}); print(pid, "skip", r.get("reason")); continue
        d, xml, name, brand, cat, probs = r["data"], r["xml"], r["name"], r["brand"], r["cat"], r["problems"]
        notices = range(r["notices"])
        (OUT / f"{pid}.xml").write_text(xml, encoding="utf-8")
        row = {"pid": pid, "name": name, "brand": brand, "cat": cat, "price": d["price"], "opts": len(d["options"]),
               "noti": len(notices), "problems": probs}
        if send:
            from services.order import elevenst_client as ec
            ec.WRITE_ENABLED = True
            ok, msg, no = await ec.register_product(xml)
            row.update({"sent": ok, "msg": msg, "prdNo": no})
        summary.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    await Tortoise.close_connections()


asyncio.run(main(sys.argv[1:]))



