"""차파이 판매가 +1,500원 되돌리기 (2026-12-03 사용자 "차파이 1500원 올렸던거 내려도 될듯, 63위안에 배송 되는 곳 있는 거잖아")

  python scripts/market/price_revert.py coupang [--apply]
  python scripts/market/price_revert.py naver   [--apply]
  python scripts/market/price_revert.py db      [--apply]
  python scripts/market/price_revert.py check            # 라이브 가격이 변경 전 값인지 읽기만

기준: price_bump.py 가 남긴 변경 전 파일(SNAP, DONE, option_price 백업). 현재가가 '변경 전 + 1,500' 인 옵션만 되돌리고 다르면 건드리지 않고 보고한다.
"""
import asyncio, json, os, sys, time
sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:]]
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
import scripts.market.price_bump as pb
from scripts.market.price_bump import capi, napi, cp_prices, gsig, wait_update, SNAP, BUMP, VI, PIDS, _coupang_call

APPLY = "--apply" in sys.argv
BEFORE_REVERT = "/private/market/w/chapai_price_before_revert_20261203.json"
REV = "/private/market/w/chapai_price_revert_done.jsonl"
OPBAK = "/private/market/w/chapai_option_price_before_20261203.json"
NG = ("58517298", "58517299", "59181409")


def rec(r):
    r["t"] = time.strftime("%m-%d %H:%M:%S")
    with open(REV, "a") as f:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")


def done_keys():
    s = set()
    if os.path.exists(REV):
        for l in open(REV):
            try:
                r = json.loads(l)
            except Exception:
                continue
            if r.get("ok"):
                s.add(r["key"])
    return s


def naver_before():
    out = {}
    for l in open(pb.DONE):
        r = json.loads(l)
        if r.get("key", "").startswith("ng") and r.get("ok") and r.get("before"):
            out[r["key"][2:]] = {str(k): v for k, v in r["before"].items()}
    return out


async def save_current(cp, nv):
    cur = {"coupang": {}, "naver": {}}
    for spid in cp:
        cur["coupang"][spid] = await cp_prices(spid)
        await asyncio.sleep(0.4)
    for g in NG:
        st, j = await napi("GET", f"/v2/standard-group-products/{g}")
        cur["naver"][g] = {str(s["originProductNo"]): s["salePrice"] for s in j["groupProduct"]["specificProducts"]} if st == 200 else {"error": st}
    if not os.path.exists(BEFORE_REVERT):
        json.dump(cur, open(BEFORE_REVERT, "w"), ensure_ascii=False, indent=1)
    return cur


async def do_check():
    snap = json.load(open(SNAP))["coupang"]
    nb = naver_before()
    cpb = {}
    for spid, v in snap.items():
        cur = await cp_prices(spid)
        for it in v["items"]:
            c = cur.get(str(it["vendorItemId"]))
            cpb[str(it["vendorItemId"])] = (it["salePrice"], c, "원가" if c == it["salePrice"] else ("+1500" if c == it["salePrice"] + BUMP else "다름"))
        await asyncio.sleep(0.4)
    print("coupang", cpb)
    for g in NG:
        st, j = await napi("GET", f"/v2/standard-group-products/{g}")
        cur = {str(s["originProductNo"]): s["salePrice"] for s in j["groupProduct"]["specificProducts"]}
        print("naver", g, {k: (nb[g].get(k), v) for k, v in cur.items()})


async def do_coupang():
    snap = json.load(open(SNAP))["coupang"]
    done = done_keys()
    await save_current(snap, None) if APPLY else None
    ok = bad = 0
    for spid, v in snap.items():
        for it in v["items"]:
            key = f"cp{it['vendorItemId']}"
            target = it["salePrice"]
            if key in done:
                continue
            cur = (await cp_prices(spid)).get(str(it["vendorItemId"]))
            if cur == target:
                print(key, "이미 원래 가격", cur); rec({"key": key, "ok": True, "mode": "already", "price": cur}); ok += 1; continue
            if cur != target + BUMP:
                rec({"key": key, "ok": False, "err": f"현재가 {cur} 가 변경 전+1500({target + BUMP}) 아님"}); bad += 1; print(key, "SKIP 현재가", cur); continue
            if not APPLY:
                print("dry", spid, it["vendorItemId"], cur, "->", target); continue
            try:
                await asyncio.wait_for(_coupang_call("PUT", f"{VI}/{it['vendorItemId']}/prices/{target}", "forceSalePriceUpdate=true"), 60)
            except Exception as e:
                rec({"key": key, "ok": False, "err": str(e)[:300]}); bad += 1; print(key, "FAIL", str(e)[:200]); await asyncio.sleep(2); continue
            await asyncio.sleep(1.5)
            after = (await cp_prices(spid)).get(str(it["vendorItemId"]))
            if after == target:
                rec({"key": key, "ok": True, "mode": "put", "before": cur, "after": after, "spid": spid}); ok += 1; print(key, "OK", cur, "->", after)
            else:
                rec({"key": key, "ok": False, "err": f"읽어 보니 {after} (목표 {target})"}); bad += 1; print(key, "MISMATCH", after)
            await asyncio.sleep(1)
    print("coupang ok", ok, "bad", bad)


async def do_naver():
    nb = naver_before()
    done = done_keys()
    if APPLY:
        await save_current(json.load(open(SNAP))["coupang"], None)
    for g in NG:
        key = f"ng{g}"
        if key in done:
            continue
        st, j = await napi("GET", f"/v2/standard-group-products/{g}")
        if st != 200:
            rec({"key": key, "ok": False, "err": f"GET {st}"}); print(g, "GET FAIL", st); continue
        gp = j["groupProduct"]
        cur = {str(s["originProductNo"]): s["salePrice"] for s in gp["specificProducts"]}
        want = nb[g]
        bad = {k: (cur.get(k), want[k]) for k in want if cur.get(k) != want[k] + BUMP}
        if bad:
            rec({"key": key, "ok": False, "err": f"현재가가 변경 전+1500 아님 {bad}"}); print(g, "SKIP", bad); continue
        sig0 = gsig(gp)
        if not APPLY:
            print("dry", g, [(k, cur[k], want[k]) for k in want]); continue
        for s in gp["specificProducts"]:
            k = str(s["originProductNo"])
            if k in want:
                s["salePrice"] = want[k]
        st, j2 = await napi("PUT", f"/v2/standard-group-products/{g}", {"groupProduct": gp})
        if st != 200:
            rec({"key": key, "ok": False, "err": f"PUT {st} {json.dumps(j2, ensure_ascii=False)[:400]}"}); print(g, "PUT FAIL", st); continue
        req_id = j2.get("requestId")
        res, jj = await wait_update(req_id) if req_id else ("NOREQ", j2)
        if res != "COMPLETED":
            rec({"key": key, "ok": False, "err": f"update {res} {json.dumps(jj, ensure_ascii=False)[:300]}"}); print(g, "UPDATE", res); continue
        st, j3 = await napi("GET", f"/v2/standard-group-products/{g}")
        gp3 = j3["groupProduct"]
        after = {str(s["originProductNo"]): s["salePrice"] for s in gp3["specificProducts"]}
        okp = all(after.get(k) == v for k, v in want.items())
        same = gsig(gp3) == sig0
        rec({"key": key, "ok": bool(okp and same), "before": cur, "after": after, "same_rest": same})
        print(g, "OK" if okp and same else "CHECK", "prices", okp, "rest same", same)
        await asyncio.sleep(2)


async def do_db():
    c = Tortoise.get_connection("default")
    bak = json.load(open(OPBAK))
    print("rows", len(bak))
    n = skip = 0
    for r in bak:
        if not APPLY:
            cur = await c.execute_query_dict("select sale_price from option_price where id=$1", [r["id"]])
            print("dry", r["id"], cur[0]["sale_price"] if cur else None, "->", r["sale_price"]); continue
        res = await c.execute_query("update option_price set sale_price = $1, updated_at = now() where id = $2 and sale_price = $3", [r["sale_price"], r["id"], r["sale_price"] + BUMP])
        cnt = res[0] if isinstance(res, tuple) else 0
        if cnt: n += 1
        else: skip += 1
    print("updated", n, "skipped(현재가가 변경 전+1500 아님)", skip)


async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "check":
        await do_check()
    elif cmd == "coupang":
        await do_coupang()
    elif cmd == "naver":
        await do_naver()
    elif cmd == "db":
        await do_db()
    else:
        print("unknown")

if __name__ == "__main__":
    asyncio.run(main())
