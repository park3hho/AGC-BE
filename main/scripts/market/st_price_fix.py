"""11번가 등록 상품 판매가 맞춤 (2026-12-15 사용자 승인: 판매가만 바꾸면 되는 상품만).
기준표 /private/market/st_price_fix_before.json (조회 전 가격 · 목표 가격). 옵션 추가금이 바뀌어야 하는 상품은 건너뜀.
실행: docker exec -e ELEVENST_WRITE=1 ... python scripts/market/st_price_fix.py [pid ...] [--send]"""
import asyncio, json, sys
from services.order import elevenst_client as ec

P = "/private/market/st_price_fix_before.json"
LOG = "/private/market/st_price_fix_result.json"


def plan(r):
    if "error" in r:
        return None, "조회 실패"
    if r.get("single"):
        a = r["single_after"]
        return (a, None) if a and a != r["selPrc"] else (None, "같음")
    base = min(o["after"] for o in r["options"])
    if [o["after"] - base for o in r["options"]] != [o["add"] for o in r["options"]]:
        return None, "옵션 추가금 변경 필요"
    return (base, None) if base != r["selPrc"] else (None, "같음")


async def main(argv):
    send = "--send" in argv
    only = {int(a) for a in argv if a.isdigit()}
    d = json.load(open(P))
    res = []
    for r in d:
        if only and r["pid"] not in only:
            continue
        new, why = plan(r)
        row = {"pid": r["pid"], "prdNo": r["prdNo"], "before": r.get("selPrc"), "after": new, "skip": why}
        if new and send:
            for attempt in range(3):     # 연결 시간 초과는 다시 (가격 수정은 같은 값이면 그대로라 다시 보내도 안전)
                try:
                    ok, msg = await ec.update_price(r["prdNo"], new)
                    row.update(ok=ok, msg=msg)
                    f = ec._flat(await ec._call("GET", f"/prodmarketservice/prodmarket/{r['prdNo']}"))
                    row["recheck"] = int(f.get("selPrc") or 0)
                    break
                except Exception as e:
                    row.update(ok=False, msg=str(e)[:120])
                    await asyncio.sleep(3)
        res.append(row)
    if send:
        old = json.load(open(LOG)) if __import__("os").path.exists(LOG) else []
        json.dump(old + res, open(LOG, "w"), ensure_ascii=False, indent=1)
    todo = [x for x in res if x["after"]]
    print("rows", len(res), "to change", len(todo), "skip", {k: sum(1 for x in res if x["skip"] == k) for k in {x["skip"] for x in res if x["skip"]}})
    if send:
        print("ok", sum(1 for x in todo if x.get("ok")), "match", sum(1 for x in todo if x.get("recheck") == x["after"]),
              "fail", [(x["pid"], x.get("msg")) for x in todo if not x.get("ok")][:10])
    for x in todo[:3]: print(x)

asyncio.run(main(sys.argv[1:]))
