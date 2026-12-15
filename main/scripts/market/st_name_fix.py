"""11번가 등록 상품 상품명 바꾸기 (2026-12-15 사용자 승인: 27번 시험 뒤 전체).
상품명만 바꾸는 API 가 없어 상품 수정(PUT, 등록과 같은 XML)으로 보낸다 — 가격 · 옵션 추가금은 AGC 11번가 판매가 그대로.
전 상태(상품명 · 판매가 · 옵션 재고번호 · 추가금 · 재고)는 /private/market/st_name_fix_before.json, 결과는 st_name_fix_result.json.
실행: docker exec -e ELEVENST_WRITE=1 ... python scripts/market/st_name_fix.py [pid ...] [--send]"""
import asyncio, json, os, sys
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order import elevenst_client as ec

SENT = "/private/market/st_sent.json"
BEFORE = "/private/market/st_name_fix_before.json"
RESULT = "/private/market/st_name_fix_result.json"
SOFT = ("판매가 · 수수료", "쿠팡 판매 이력 없음", "쿠팡 고시정보 없음")
KEEP_PRICE = set(json.load(open("/private/market/st_option_add_pids.json"))) | {144}   # 옵션 추가금 수정 대상 — 판매가 유지


async def snap(prd):
    f = ec._flat(await ec._call("GET", f"/prodmarketservice/prodmarket/{prd}"))
    st = await ec._call("GET", f"/prodmarketservice/prodmarket/stck/{prd}")
    opts = [{ec._local(c.tag): (c.text or "").strip() for c in e} for e in st.iter() if ec._local(e.tag) == "ProductStock"]
    return {"prdNm": f.get("prdNm"), "selPrc": int(f.get("selPrc") or 0), "stat": f.get("selStatNm"), "ctg": f.get("dispCtgrNo"),
            "opts": [{"stck": o.get("prdStckNo"), "name": o.get("mixDtlOptNm"), "add": int(float(o.get("addPrc") or 0)),
                      "qty": o.get("stckQty"), "sku": o.get("sellerStockCd")} for o in opts]}


async def retry(fn, *a):
    for i in range(3):
        try:
            return await fn(*a)
        except Exception:
            if i == 2:
                raise
            await asyncio.sleep(3)


async def main(argv):
    send = "--send" in argv
    only = {a for a in argv if a.isdigit()}
    await Tortoise.init(config=TORTOISE_ORM)
    from services.product import elevenst_listing as el
    sent = json.load(open(SENT))
    before = json.load(open(BEFORE)) if os.path.exists(BEFORE) else {}
    result = json.load(open(RESULT)) if os.path.exists(RESULT) else {}
    n = 0
    for pid, s in sent.items():
        if only and pid not in only:
            continue
        if result.get(pid, {}).get("ok"):
            continue
        prd = s["prdNo"]
        row = {"prdNo": prd}
        try:
            r = await el.full_preview(int(pid))
            hard = [p for p in r.get("problems", []) if not any(p.startswith(x) for x in SOFT)] + list(r.get("xml_problems") or [])
            if not r.get("ok") or hard:
                row.update(ok=False, skip="점검 문제: " + " · ".join(hard or [r.get("reason", "")])[:200]); result[pid] = row; continue
            b = await retry(snap, prd)
            before.setdefault(pid, b)
            row.update(old=b["prdNm"], new=r["name"])
            if b["prdNm"] == r["name"]:
                row.update(ok=True, skip="같음"); result[pid] = row; continue
            if not send:
                print(pid, b["prdNm"], "=>", r["name"]); result.pop(pid, None); continue
            xml = r["xml"]
            if b.get("ctg"):   # 등록된 카테고리 그대로 (상위 카테고리는 수정 권한 없음 — 143 · 418 · 567)
                import re as _re
                xml = _re.sub(r"<dispCtgrNo>[^<]*</dispCtgrNo>", f"<dispCtgrNo>{b['ctg']}</dispCtgrNo>", xml)
            ok, msg = await retry(ec.update_product, prd, xml)
            # 옵션 추가금이 AGC 값과 다른 상품(108개): 상품 수정은 판매가만 바꾸고 추가금은 그대로 둔다 → 옵션가가 어긋나므로
            # 판매가를 수정 전 값으로 되돌린다 (가격은 옵션 수정 API 확인 뒤 따로). 2026-12-15 첫 실행에서 6건 발견 · 복구
            if ok and int(pid) in KEEP_PRICE:
                await retry(ec.update_price, prd, b["selPrc"])
            a = await retry(snap, prd)
            stck_same = sorted(o["stck"] for o in a["opts"]) == sorted(o["stck"] for o in b["opts"])
            row.update(ok=ok and a["prdNm"] == r["name"], msg=msg[:150], name_match=a["prdNm"] == r["name"],
                       price_before=b["selPrc"], price_after=a["selPrc"], stck_same=stck_same,
                       adds_before=[o["add"] for o in b["opts"]], adds_after=[o["add"] for o in a["opts"]])
        except Exception as e:
            row.update(ok=False, error=str(e)[:200])
        result[pid] = row
        n += 1
        if n % 20 == 0:
            json.dump(before, open(BEFORE, "w"), ensure_ascii=False, indent=1)
            json.dump(result, open(RESULT, "w"), ensure_ascii=False, indent=1)
    json.dump(before, open(BEFORE, "w"), ensure_ascii=False, indent=1)
    json.dump(result, open(RESULT, "w"), ensure_ascii=False, indent=1)
    vals = list(result.values())
    print("done", len(vals), "ok", sum(1 for v in vals if v.get("ok")), "name_match", sum(1 for v in vals if v.get("name_match")),
          "stck_changed", sum(1 for v in vals if v.get("stck_same") is False), "price_changed",
          sum(1 for v in vals if v.get("price_before") is not None and v.get("price_before") != v.get("price_after")),
          "skip", sum(1 for v in vals if v.get("skip") and v.get("skip") != "같음"), "err", sum(1 for v in vals if v.get("error")))
    await Tortoise.close_connections()

asyncio.run(main(sys.argv[1:]))
