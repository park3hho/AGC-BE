"""차파이(농부산천 茶π) 판매가 일괄 +N원 (2026-12-03 사용자 "차파이 가격 기본적으로 1500원은 다 올려야할듯" → "먼저 다 올려")

  python scripts/market/price_bump.py snapshot          # 현재 마켓 판매가를 /private/market/w/chapai_price_before_20261203.json 에 저장
  python scripts/market/price_bump.py plan              # 옵션별 변경 계획(현재가 → +1500) 출력만
  python scripts/market/price_bump.py coupang [--apply] # 쿠팡 vendorItem 가격 변경
  python scripts/market/price_bump.py naver   [--apply] # 네이버 그룹/원상품 가격 변경 (판매중만)
  python scripts/market/price_bump.py db      [--apply] # AGC option_price (coupang·naver 가격표만) +N
"""
import asyncio, json, os, re, sys, time, urllib.request, urllib.error
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _coupang_call, _coupang_get, _naver_auth, NAVER_BASE

BUMP = 1500
PIDS = (27, 439, 440)
SNAP = "/private/market/w/chapai_price_before_20261203.json"
DONE = "/private/market/w/chapai_price_done.jsonl"
SP = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
VI = "/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items"
APPLY = "--apply" in sys.argv
TOKEN = {"v": None, "t": 0}


async def token():
    if not TOKEN["v"] or time.time() - TOKEN["t"] > 1500:
        TOKEN["v"] = await _naver_auth(); TOKEN["t"] = time.time()
    return TOKEN["v"]


def _req(method, url, headers, body):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


async def napi(method, path, body=None):
    st, j = 0, {}
    for i in range(8):
        tk = await token()
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        st, j = await asyncio.to_thread(_req, method, NAVER_BASE + path, {"Authorization": f"Bearer {tk}", "Content-Type": "application/json"}, data)
        if st in (429, 0) or (st == 400 and "ALREADY_RESERVED" in json.dumps(j)):
            await asyncio.sleep(3 + 3 * i); continue
        return st, j
    return st, j


async def capi(method, path, query="", body=None):
    for i in range(6):
        try:
            r = await asyncio.wait_for(_coupang_call(method, path, query, body), 60)
        except Exception as e:
            await asyncio.sleep(3 + 3 * i); continue
        return r
    raise RuntimeError("coupang call failed")


def rec(r):
    r["t"] = time.strftime("%m-%d %H:%M:%S")
    with open(DONE, "a") as f:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")


def done_keys():
    s = set()
    if os.path.exists(DONE):
        for l in open(DONE):
            try:
                r = json.loads(l)
            except Exception:
                continue
            if r.get("ok"):
                s.add(r["key"])
    return s


async def listings():
    c = Tortoise.get_connection("default")
    return await c.execute_query_dict("select id, platform, product_id, market_product_id, status, memo from market_listing where product_id = any($1) and deleted_at is null order by platform, product_id, id", [list(PIDS)])


async def snapshot():
    out = {"coupang": {}, "naver": {}}
    ls = await listings()
    for r in ls:
        if r["platform"] == "coupang":
            j = await capi("GET", f"{SP}/{r['market_product_id']}")
            d = j.get("data", j)
            out["coupang"][r["market_product_id"]] = {"product_id": r["product_id"], "name": d.get("sellerProductName"), "status": d.get("statusName"),
                "items": [{"vendorItemId": it.get("vendorItemId"), "itemName": it.get("itemName"), "salePrice": it.get("salePrice")} for it in d.get("items", [])]}
        else:
            if r["status"] != "판매중":
                continue
            st, j = await napi("GET", f"/v2/products/channel-products/{r['market_product_id']}")
            if st != 200:
                out["naver"][r["market_product_id"]] = {"error": st}; continue
            op = j.get("originProduct", {})
            out["naver"][r["market_product_id"]] = {"product_id": r["product_id"], "originProductNo": op.get("originProductNo") or re.search(r"originProductNo (\d+)", r["memo"] or "") and re.search(r"originProductNo (\d+)", r["memo"] or "").group(1),
                "name": op.get("name"), "statusType": op.get("statusType"), "salePrice": op.get("salePrice"), "memo": (r["memo"] or "")[:40]}
        await asyncio.sleep(0.3)
    os.makedirs(os.path.dirname(SNAP), exist_ok=True)
    if os.path.exists(SNAP):
        print("스냅샷이 이미 있어서 덮어쓰지 않음:", SNAP); json.dump(out, open(SNAP + ".again", "w"), ensure_ascii=False, indent=1)
    else:
        json.dump(out, open(SNAP, "w"), ensure_ascii=False, indent=1)
    print("coupang", len(out["coupang"]), "naver", len(out["naver"]))
    return out


async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    cmd = sys.argv[1]
    if cmd == "snapshot":
        await snapshot()
    elif cmd == "plan":
        s = json.load(open(SNAP))
        for k, v in s["coupang"].items():
            print("CP", k, v["product_id"], v["status"], [(i["itemName"][:18], i["salePrice"], i["salePrice"] + BUMP) for i in v["items"]])
        for k, v in s["naver"].items():
            print("NV", k, v.get("product_id"), v.get("originProductNo"), (v.get("name") or "")[:30], v.get("salePrice"), "->", (v.get("salePrice") or 0) + BUMP)
    elif cmd == "coupang":
        await do_coupang()
    elif cmd == "naver":
        await do_naver()
    elif cmd == "db":
        await do_db()
    else:
        print("unknown")


async def cp_prices(spid):
    j = await capi("GET", f"{SP}/{spid}")
    d = j.get("data", j)
    return {str(it.get("vendorItemId")): it.get("salePrice") for it in d.get("items", [])}


async def do_coupang():
    snap = json.load(open(SNAP))["coupang"]
    done = done_keys()
    ok = bad = 0
    for spid, v in snap.items():
        for it in v["items"]:
            key = f"cp{it['vendorItemId']}"
            target = it["salePrice"] + BUMP
            if key in done:
                continue
            if not APPLY:
                print("dry", spid, it["vendorItemId"], it["salePrice"], "->", target); continue
            cur = (await cp_prices(spid)).get(str(it["vendorItemId"]))
            if cur == target:
                rec({"key": key, "ok": True, "mode": "already", "price": cur}); ok += 1; continue
            if cur != it["salePrice"]:
                rec({"key": key, "ok": False, "err": f"가격이 스냅샷과 다름 {cur} != {it['salePrice']}"}); bad += 1; continue
            try:
                await asyncio.wait_for(_coupang_call("PUT", f"{VI}/{it['vendorItemId']}/prices/{target}", "forceSalePriceUpdate=true"), 60)
            except Exception as e:
                rec({"key": key, "ok": False, "err": str(e)[:300]}); bad += 1; print(key, "FAIL", str(e)[:200]); await asyncio.sleep(2); continue
            await asyncio.sleep(1.5)
            after = (await cp_prices(spid)).get(str(it["vendorItemId"]))
            if after == target:
                rec({"key": key, "ok": True, "mode": "put", "before": it["salePrice"], "after": after, "spid": spid}); ok += 1; print(key, "OK", it["salePrice"], "->", after)
            else:
                rec({"key": key, "ok": False, "err": f"읽어 보니 {after} (목표 {target})"}); bad += 1; print(key, "MISMATCH", after)
            await asyncio.sleep(1)
    print("coupang ok", ok, "bad", bad)


def gsig(gp):
    return [(s.get("originProductNo"), s.get("stockQuantity"), s.get("sellerCodeInfo"), json.dumps(s.get("standardPurchaseOptions"), sort_keys=True), json.dumps(s.get("images"), sort_keys=True)) for s in gp.get("specificProducts") or []]


async def wait_update(req_id):
    last = None
    for i in range(40):
        await asyncio.sleep(2)
        st, j = await napi("GET", f"/v2/standard-group-products/status?type=UPDATE&requestId={req_id}")
        last = (st, j)
        s = j.get("progress") or j.get("status") or ""
        if isinstance(s, dict):
            s = s.get("state") or ""
        if st == 200 and str(s).upper() in ("COMPLETED", "FAILED"):
            return str(s).upper(), j
    return "TIMEOUT", (last[1] if last else {})


async def do_naver():
    only = sys.argv[sys.argv.index("--groups") + 1].split(",") if "--groups" in sys.argv else None
    done = done_keys()
    for g in ("58517298", "58517299", "59181409"):
        if only and g not in only:
            continue
        key = f"ng{g}"
        if key in done:
            continue
        st, j = await napi("GET", f"/v2/standard-group-products/{g}")
        if st != 200:
            rec({"key": key, "ok": False, "err": f"GET {st}"}); print(g, "GET FAIL", st); continue
        gp = j["groupProduct"]
        before_prices = {s["originProductNo"]: s["salePrice"] for s in gp["specificProducts"]}
        sig0 = gsig(gp)
        if not APPLY:
            print("dry", g, [(k, v, v + BUMP) for k, v in before_prices.items()]); continue
        for s in gp["specificProducts"]:
            s["salePrice"] = s["salePrice"] + BUMP
        st, j2 = await napi("PUT", f"/v2/standard-group-products/{g}", {"groupProduct": gp})
        if st != 200:
            rec({"key": key, "ok": False, "err": f"PUT {st} {json.dumps(j2, ensure_ascii=False)[:400]}"}); print(g, "PUT FAIL", st, json.dumps(j2, ensure_ascii=False)[:300]); continue
        req_id = j2.get("requestId")
        res, jj = await wait_update(req_id) if req_id else ("NOREQ", j2)
        if res != "COMPLETED":
            rec({"key": key, "ok": False, "err": f"update {res} {json.dumps(jj, ensure_ascii=False)[:400]}"}); print(g, "UPDATE", res); continue
        st, j3 = await napi("GET", f"/v2/standard-group-products/{g}")
        gp3 = j3["groupProduct"]
        after = {s["originProductNo"]: s["salePrice"] for s in gp3["specificProducts"]}
        okp = all(after.get(k) == v + BUMP for k, v in before_prices.items())
        same = gsig(gp3) == sig0
        rec({"key": key, "ok": bool(okp and same), "before": before_prices, "after": after, "same_rest": same})
        print(g, "OK" if okp and same else "CHECK", "prices", okp, "rest same", same)
        await asyncio.sleep(2)


async def do_db():
    c = Tortoise.get_connection("default")
    rows = await c.execute_query_dict("select op.id, op.option_id, op.sale_price, pp.platform, pp.product_id, op.bundle_qty from option_price op join product_pricing pp on pp.id=op.pricing_id where pp.product_id = any($1) and pp.platform in ('coupang','naver') order by op.id", [list(PIDS)])
    print("rows", len(rows), "min", min(r["sale_price"] for r in rows), "max", max(r["sale_price"] for r in rows))
    if not APPLY:
        return
    bak = "/private/market/w/chapai_option_price_before_20261203.json"
    if not os.path.exists(bak):
        json.dump(rows, open(bak, "w"), ensure_ascii=False)
    n = 0
    for r in rows:
        res = await c.execute_query("update option_price set sale_price = $1, updated_at = now() where id = $2 and sale_price = $3", [r["sale_price"] + BUMP, r["id"], r["sale_price"]])
        n += 1
    print("updated", n)

if __name__ == "__main__":
    asyncio.run(main())