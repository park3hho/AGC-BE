"""미국(US) 상품 판매가 일괄 +3% (2026-12-19 사용자: "달러인거 가격들 3퍼센트씩은 올려도 될듯 전부 수정")

  python scripts/market/us_price_up.py plan              # 읽기 전용: DB 변경 전 값 저장 + 쿠팡·11번가 라이브 가격 읽어 새 가격 계산
  python scripts/market/us_price_up.py db      [--apply] # AGC option_price(전 판매처) · shop_sale_price(price · list_price) 갱신 (before.json 기준, 여러 번 돌려도 같은 결과)
  python scripts/market/us_price_up.py coupang [--apply] # 쿠팡 승인완료 상품 vendor-item 가격 (PUT .../vendor-items/{id}/prices/{price})
  python scripts/market/us_price_up.py st      [--apply] # 11번가 판매가 (ELEVENST_WRITE=1 필요)
  python scripts/market/us_price_up.py verify            # 마켓 가격을 다시 읽어 새 가격과 비교

새 가격 = 변경 전 가격 × 1.03, 100원 올림. 변경 전 값 = /private/market/w/us3/before.json (정본). 되돌리기: before.json 의 값으로 같은 경로를 되돌림.
G마켓·옥션은 등록 장부(sent:)뿐이라 API 변경 없음 — DB 가격만 바뀌고, 다음 업로드부터 새 가격.
"""
import asyncio, json, math, os, re, sys, time
from decimal import Decimal
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _coupang_call
from services.order import elevenst_client as ec
from scripts.market.price_bump import capi, SP, VI

RATE = Decimal("1.03")
W = "/private/market/w/us3"
BEFORE, PLAN = f"{W}/before.json", f"{W}/plan.json"
DONE = f"{W}/done.jsonl"
APPLY = "--apply" in sys.argv
os.makedirs(W, exist_ok=True)
SKU_RE = re.compile(r"-(\d+)(?:x(\d+))?$")


def up(p):
    return int(math.ceil(Decimal(int(p)) * RATE / 100)) * 100


def rec(r):
    r["t"] = time.strftime("%m-%d %H:%M:%S")
    open(DONE, "a", encoding="utf-8").write(json.dumps(r, ensure_ascii=False) + "\n")


def done_keys():
    s = set()
    if os.path.exists(DONE):
        for l in open(DONE, encoding="utf-8"):
            try:
                r = json.loads(l)
            except Exception:
                continue
            if r.get("ok"):
                s.add(r["key"])
    return s


async def db_before():
    c = Tortoise.get_connection("default")
    if os.path.exists(BEFORE):
        return json.load(open(BEFORE))
    op = await c.execute_query_dict(
        """select op.id, op.sale_price, pp.platform, po.id option_id, p.id product_id from option_price op
           join product_pricing pp on pp.id = op.pricing_id join product_option po on po.id = op.option_id
           join product p on p.id = po.product_id where p.source_country = 'US' and p.deleted_at is null and po.deleted_at is null""")
    sh = await c.execute_query_dict(
        """select s.option_id, s.product_id, s.price, s.list_price from shop_sale_price s join product p on p.id = s.product_id
           where p.source_country = 'US' and p.deleted_at is null""")
    d = {"option_price": op, "shop_sale_price": sh}
    json.dump(d, open(BEFORE, "w"), ensure_ascii=False)
    return d


async def listings(platform):
    c = Tortoise.get_connection("default")
    return await c.execute_query_dict(
        """select l.id, l.market_product_id, l.status, l.product_id, p.code from market_listing l join product p on p.id = l.product_id
           where l.deleted_at is null and p.deleted_at is null and p.source_country = 'US' and l.platform = $1 order by l.id""", [platform])


async def cp_items(spid):
    j = await capi("GET", f"{SP}/{spid}")
    d = j.get("data", j)
    return d.get("items", []) or []


async def do_plan():
    d = await db_before()
    prices = {}
    for r in d["option_price"]:
        prices.setdefault(r["platform"], []).append(r["sale_price"])
    for pf, v in prices.items():
        print("DB", pf, len(v), "행", min(v), "~", max(v), "→", up(min(v)), "~", up(max(v)))
    sh = [r["price"] for r in d["shop_sale_price"]]
    print("shop_sale_price", len(sh), "행", min(sh), "~", max(sh))
    dbp = {(r["platform"], r["option_id"]): r["sale_price"] for r in d["option_price"]}
    out = {"coupang": [], "st": []}
    cp = await listings("coupang")
    for x in cp:
        if x["status"] != "승인완료":
            out["coupang"].append({"listing_id": x["id"], "code": x["code"], "status": x["status"], "skip": "승인완료 아님"}); continue
        try:
            items = await cp_items(x["market_product_id"])
        except Exception as e:
            out["coupang"].append({"listing_id": x["id"], "code": x["code"], "skip": "읽기 실패 " + str(e)[:60]}); continue
        for it in items:
            m = SKU_RE.search(it.get("externalVendorSku") or it.get("sku") or "")
            oid = int(m.group(1)) if m else None
            cur = int(it.get("salePrice") or 0)
            out["coupang"].append({"listing_id": x["id"], "code": x["code"], "spid": x["market_product_id"], "vendorItemId": it.get("vendorItemId"),
                                   "option_id": oid, "onSale": it.get("onSaleStatus", it.get("onSale")), "before": cur, "new": up(cur),
                                   "db": dbp.get(("coupang", oid))})
        await asyncio.sleep(0.3)
    st = await listings("11st")
    for x in st:
        try:
            f = ec._flat(await ec._call("GET", f"/prodmarketservice/prodmarket/{x['market_product_id']}"))
            cur = int(f.get("selPrc") or 0)
            out["st"].append({"listing_id": x["id"], "code": x["code"], "prdNo": x["market_product_id"], "before": cur, "new": up(cur), "stat": f.get("selStatNm") or f.get("selStatCd"),
                              "optYn": f.get("optionAllQty") is not None})
        except Exception as e:
            out["st"].append({"listing_id": x["id"], "code": x["code"], "skip": "읽기 실패 " + str(e)[:60]})
        await asyncio.sleep(0.3)
    json.dump(out, open(PLAN, "w"), ensure_ascii=False)
    for k in ("coupang", "st"):
        rows = out[k]
        ok = [r for r in rows if "new" in r]
        print(k, "대상", len(ok), "건 / 건너뜀", len(rows) - len(ok), [r.get("skip") for r in rows if "skip" in r][:3])
        if k == "coupang":
            mism = [r for r in ok if r["db"] is not None and r["db"] != r["before"]]
            print("  라이브≠DB", len(mism), [(r["code"], r["before"], r["db"]) for r in mism[:5]])
        print("  예", [(r["before"], r["new"]) for r in ok[:5]])


async def do_db():
    d = json.load(open(BEFORE))
    c = Tortoise.get_connection("default")
    n1 = n2 = 0
    for r in d["option_price"]:
        new = up(r["sale_price"])
        if APPLY:
            await c.execute_query("update option_price set sale_price = $1, updated_at = now() where id = $2", [new, r["id"]])
        n1 += 1
    for r in d["shop_sale_price"]:
        if APPLY:
            await c.execute_query("update shop_sale_price set price = $1, list_price = $2, updated_at = now() where option_id = $3",
                                  [up(r["price"]), up(r["list_price"]) if r["list_price"] else r["list_price"], r["option_id"]])
        n2 += 1
    print("DB", "적용" if APPLY else "dry", "option_price", n1, "shop_sale_price", n2)


async def do_coupang():
    rows = [r for r in json.load(open(PLAN))["coupang"] if "new" in r]
    done = done_keys(); ok = bad = 0
    for r in rows:
        key = f"cp{r['vendorItemId']}"
        if key in done:
            continue
        if not APPLY:
            print("dry", r["code"], r["vendorItemId"], r["before"], "->", r["new"]); continue
        cur = next((int(i.get("salePrice") or 0) for i in await cp_items(r["spid"]) if str(i.get("vendorItemId")) == str(r["vendorItemId"])), None)
        if cur == r["new"]:
            rec({"key": key, "ok": True, "mode": "already"}); ok += 1; continue
        if cur != r["before"]:
            rec({"key": key, "ok": False, "err": f"가격이 plan 과 다름 {cur} != {r['before']}"}); bad += 1; continue
        try:
            await asyncio.wait_for(_coupang_call("PUT", f"{VI}/{r['vendorItemId']}/prices/{r['new']}", "forceSalePriceUpdate=true"), 60)
        except Exception as e:
            rec({"key": key, "ok": False, "err": str(e)[:300]}); bad += 1; print(key, "FAIL", str(e)[:160]); await asyncio.sleep(2); continue
        await asyncio.sleep(1.5)
        after = next((int(i.get("salePrice") or 0) for i in await cp_items(r["spid"]) if str(i.get("vendorItemId")) == str(r["vendorItemId"])), None)
        good = after == r["new"]
        rec({"key": key, "ok": good, "before": r["before"], "after": after, "spid": r["spid"]}); ok += good; bad += not good
        await asyncio.sleep(1)
    print("coupang ok", ok, "bad", bad)


async def do_st():
    rows = [r for r in json.load(open(PLAN))["st"] if "new" in r]
    done = done_keys(); ok = bad = 0
    for r in rows:
        key = f"st{r['prdNo']}"
        if key in done:
            continue
        if not APPLY:
            print("dry", r["code"], r["prdNo"], r["before"], "->", r["new"]); continue
        cur = int(ec._flat(await ec._call("GET", f"/prodmarketservice/prodmarket/{r['prdNo']}")).get("selPrc") or 0)
        if cur == r["new"]:
            rec({"key": key, "ok": True, "mode": "already"}); ok += 1; continue
        if cur != r["before"]:
            rec({"key": key, "ok": False, "err": f"가격이 plan 과 다름 {cur} != {r['before']}"}); bad += 1; continue
        good, msg = False, ""
        for _ in range(3):
            try:
                good, msg = await ec.update_price(r["prdNo"], r["new"]); break
            except Exception as e:
                msg = str(e)[:120]; await asyncio.sleep(3)
        after = int(ec._flat(await ec._call("GET", f"/prodmarketservice/prodmarket/{r['prdNo']}")).get("selPrc") or 0)
        good = after == r["new"]
        rec({"key": key, "ok": good, "before": r["before"], "after": after, "msg": msg[:100]}); ok += good; bad += not good
        await asyncio.sleep(0.5)
    print("11st ok", ok, "bad", bad)


async def do_verify():
    out = json.load(open(PLAN)); bad = 0
    for r in [r for r in out["coupang"] if "new" in r]:
        cur = next((int(i.get("salePrice") or 0) for i in await cp_items(r["spid"]) if str(i.get("vendorItemId")) == str(r["vendorItemId"])), None)
        if cur != r["new"]:
            bad += 1; print("coupang 다름", r["code"], cur, r["new"])
    for r in [r for r in out["st"] if "new" in r]:
        cur = int(ec._flat(await ec._call("GET", f"/prodmarketservice/prodmarket/{r['prdNo']}")).get("selPrc") or 0)
        if cur != r["new"]:
            bad += 1; print("11st 다름", r["code"], cur, r["new"])
    print("verify 다른 것", bad)


async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "plan"
    await {"plan": do_plan, "db": do_db, "coupang": do_coupang, "st": do_st, "verify": do_verify}[cmd]()
    await Tortoise.close_connections()

asyncio.run(main())
