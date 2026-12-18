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
SENT = Path("/private/market/st_sent.json")   # 보낸 기록 {pid: {prdNo, at, price}} — 다시 실행해도 같은 제품을 두 번 올리지 않는다
# 보내도 되는 문제 (가정값 · 판매 이력 — 2026-12-15 사용자 "다 올려 최대한") / 나머지는 막는다
SOFT = ("판매가 · 수수료", "쿠팡 판매 이력 없음", "쿠팡 고시정보 없음")


def _load_sent():
    try:
        return json.loads(SENT.read_text(encoding="utf-8"))
    except Exception:
        return {}


async def main(argv):
    send = "--send" in argv
    every = "--all" in argv          # 쿠팡에 올라간 모든 제품 (기본은 쿠팡 판매 이력 있는 것만)
    limit = next((int(a.split("=")[1]) for a in argv if a.startswith("--limit=")), 500)   # 11번가 하루 등록 한도 500
    pids = [int(a) for a in argv if a.isdigit()]
    await Tortoise.init(config=TORTOISE_ORM)
    if not pids:
        qs = MarketListing.filter(platform="coupang", deleted_at=None)
        if not every:
            spids = {o.market_product_id for o in await MarketOrder.filter(market="coupang", is_test=False).exclude(stage="cancelled") if o.market_product_id}
            qs = qs.filter(market_product_id__in=list(spids))
        pids = sorted({l.product_id for l in await qs})
        if "--coupang-only" not in argv:   # 2026-12-18 사용자: "검증 상품만" 규칙은 네이버만 — 11번가는 쿠팡 등록 여부와 무관하게 상세 승인된 상품 전부
            from models.product.detail_page import DetailPage
            pids = sorted(set(pids) | set(await DetailPage.filter(status="approved").values_list("product_id", flat=True)))
    # 2026-12-15: 미국 · 일본은 자사몰만 — 11번가 가격 행이 있어도 등록 대상에서 뺀다 (대상은 쿠팡 등록 상품 기준, 가격 행으로 고르지 않음)
    from models.product.product import Product
    cn = set(await Product.filter(id__in=pids, deleted_at=None, source_country__in=["CN", "US"]).values_list("id", flat=True))
    pids = [p for p in pids if p in cn]
    OUT.mkdir(parents=True, exist_ok=True)
    sent = _load_sent()
    summary, n_sent, fails = [], 0, 0
    for pid in pids:
        if str(pid) in sent:
            continue
        if send and n_sent >= limit:
            print("limit reached", limit); break
        try:
            r = await el.full_preview(pid)
        except Exception as e:
            row = {"pid": pid, "skip": f"미리보기 오류 {type(e).__name__} {str(e)[:120]}"}
            summary.append(row); print(json.dumps(row, ensure_ascii=False)); continue
        if not r.get("ok"):
            summary.append({"pid": pid, "skip": r.get("reason")}); print(pid, "skip", r.get("reason")); continue
        d, xml, name, brand, cat, probs = r["data"], r["xml"], r["name"], r["brand"], r["cat"], r["problems"]
        (OUT / f"{pid}.xml").write_text(xml, encoding="utf-8")
        hard = [p for p in probs if not p.startswith(SOFT)]
        row = {"pid": pid, "name": name, "brand": brand, "cat": cat, "price": d["price"], "opts": len(d["options"]),
               "noti": r["notices"], "problems": probs, "blocked": hard}
        if send and not hard:
            from services.order import elevenst_client as ec
            ec.WRITE_ENABLED = True
            try:
                ok, msg, no = await ec.register_product(xml)
            except Exception as e:
                ok, msg, no = False, str(e)[:300], None
            row.update({"sent": ok, "msg": msg, "prdNo": no})
            if ok and no:
                n_sent += 1
                fails = 0
                sent[str(pid)] = {"prdNo": no, "at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
                                  "price": d["price"], "name": name}
                SENT.write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding="utf-8")
            else:
                fails += 1
                if fails >= 5:
                    summary.append(row); print(json.dumps(row, ensure_ascii=False)); print("stop: 5 fails in a row"); break
            await asyncio.sleep(0.5)
        summary.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SENT", n_sent, "TOTAL_LEDGER", len(sent))
    await Tortoise.close_connections()


asyncio.run(main(sys.argv[1:]))



