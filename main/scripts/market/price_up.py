"""판매가 일괄 +1.5% (2026-12-11 사용자: "즈푸바오 잔액결제에서 카드값(알리페이 연동 카드)으로 바꾼 게 1% 넘게 나가니까,
반영해서 기존 판매 가격에서 1.5%씩 다 올려라.")

  python scripts/market/price_up.py snapshot [--resume]   # 읽기 전용: 쿠팡·네이버 라이브 가격·상태 → /private/market/w/pu/live_*.jsonl
  python scripts/market/price_up.py plan                  # 읽기 전용: 대상·새 가격 계산 → plan.json, before.json, 통계·예시
  python scripts/market/price_up.py db      [--apply]     # AGC DB: option_price(쿠팡·네이버) · shop_sale_price 갱신 (before.json 기준, 여러 번 돌려도 같은 결과)
  python scripts/market/price_up.py coupang [--apply]     # 쿠팡 vendor-item 가격 전용 API (PUT .../vendor-items/{id}/prices/{price})
  python scripts/market/price_up.py naver   [--apply]     # 네이버 멀티 상품 변경 (PATCH origin-products/multi-update, SALE_PRICE 만, 100건씩)
  python scripts/market/price_up.py verify                # 마켓 가격을 다시 읽어 새 가격과 비교

새 가격 = 변경 전 가격 × CARD_FX_BUFFER(core/pricing_config.py), 100원 올림 (apply_card_fx_buffer). 변경 전 값은 before.json 이 정본.
되돌리기: backups/price_up_20261211/README.txt
"""
import asyncio, json, os, re, sys, time
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from core.pricing_config import CARD_FX_BUFFER, apply_card_fx_buffer
from scripts.market.price_bump import napi, capi, SP, VI

W = "/private/market/w/pu"
LIVE_CP, LIVE_NV = f"{W}/live_coupang.jsonl", f"{W}/live_naver.jsonl"
PLAN, BEFORE = f"{W}/plan.json", f"{W}/before.json"
REVERT = "revert" in sys.argv[1:2]
DONE_CP, DONE_NV = (f"{W}/revert_coupang.jsonl", f"{W}/revert_naver.jsonl") if REVERT else (f"{W}/done_coupang.jsonl", f"{W}/done_naver.jsonl")
APPLY = "--apply" in sys.argv
os.makedirs(W, exist_ok=True)
SKU_RE = re.compile(r"-(\d+)(?:x(\d+))?$")


def jl_read(path):
    out = []
    if os.path.exists(path):
        for l in open(path, encoding="utf-8"):
            try:
                out.append(json.loads(l))
            except Exception:
                pass
    return out


def jl_add(path, r):
    r["t"] = time.strftime("%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")


def sku_parts(sku):
    m = SKU_RE.search(sku or "")
    return (int(m.group(1)), int(m.group(2) or 1)) if m else (None, 1)


async def listings():
    c = Tortoise.get_connection("default")
    return await c.execute_query_dict(
        """select l.id, l.platform, l.product_id, l.market_product_id, l.status, l.memo, l.items, p.code, p.shop_hidden
           from market_listing l join product p on p.id = l.product_id
           where l.deleted_at is null and p.deleted_at is null and l.platform in ('coupang','naver') order by l.id""")


async def pmap(fn, rows, n=4):
    sem = asyncio.Semaphore(n)

    async def run(r):
        async with sem:
            try:
                return await fn(r)
            except Exception as e:
                return {"error": str(e)[:200]}
    return await asyncio.gather(*[run(r) for r in rows])


async def snapshot():
    ls = await listings()
    resume = "--resume" in sys.argv
    # ---- 쿠팡
    done = {r["listing_id"] for r in jl_read(LIVE_CP)} if resume else set()
    if not resume:
        for p in (LIVE_CP, LIVE_NV):
            if os.path.exists(p):
                os.rename(p, p + time.strftime(".%H%M%S.bak"))
    cp = [x for x in ls if x["platform"] == "coupang" and x["id"] not in done]
    nv = [x for x in ls if x["platform"] == "naver"]
    ndone = {r["listing_id"] for r in jl_read(LIVE_NV)} if resume else set()
    nv = [x for x in nv if x["id"] not in ndone]
    print("coupang to read", len(cp), "naver to read", len(nv), flush=True)

    async def one_cp(x):
        try:
            j = await asyncio.wait_for(capi("GET", f"{SP}/{x['market_product_id']}"), 90)
        except Exception as e:
            jl_add(LIVE_CP, {"listing_id": x["id"], "spid": x["market_product_id"], "error": str(e)[:200]}); return
        d = j.get("data", j)
        status = d.get("statusName")
        items = []
        for it in d.get("items", []):
            rec = {"vendorItemId": it.get("vendorItemId"), "sku": it.get("externalVendorSku"), "name": it.get("itemName"),
                   "salePrice": it.get("salePrice"), "originalPrice": it.get("originalPrice")}
            if status == "승인완료" and it.get("vendorItemId"):
                try:
                    inv = await asyncio.wait_for(capi("GET", f"{VI}/{it['vendorItemId']}/inventories"), 60)
                    dd = inv.get("data", inv)
                    rec.update(onSale=dd.get("onSale"), invPrice=dd.get("salePrice"), stock=dd.get("amountInStock"))
                except Exception as e:
                    rec["invError"] = str(e)[:120]
            items.append(rec)
        jl_add(LIVE_CP, {"listing_id": x["id"], "spid": x["market_product_id"], "product_id": x["product_id"], "status": status,
                         "name": d.get("sellerProductName"), "items": items})

    async def read_nv():
        """네이버는 상품 목록 검색(POST /v1/products/search, 500개씩)으로 한 번에 읽는다 — 상품 하나씩 GET 하면 429 로 매우 느림."""
        by_ch, page, total = {}, 1, None
        while True:
            st, j = await napi("POST", "/v1/products/search", {"page": page, "size": 500, "orderType": "NO",
                                                              "productStatusTypes": ["SALE", "SUSPENSION", "OUTOFSTOCK", "WAIT", "UNADMISSION", "REJECTION", "CLOSE", "PROHIBITION"]})
            if st != 200:
                print("naver search fail", st, flush=True); break
            for c in j.get("contents") or []:
                for ch in c.get("channelProducts") or []:
                    by_ch[str(ch.get("channelProductNo"))] = {"originProductNo": c.get("originProductNo"), "group": c.get("groupProductNo"), **ch}
            total = j.get("totalPages") or 1
            if page >= total:
                break
            page += 1
            await asyncio.sleep(1)
        print("naver search read", len(by_ch), flush=True)
        for x in nv:
            ch = by_ch.get(str(x["market_product_id"]))
            if not ch:
                jl_add(LIVE_NV, {"listing_id": x["id"], "product_id": x["product_id"], "channel": x["market_product_id"], "missing": True}); continue
            jl_add(LIVE_NV, {"listing_id": x["id"], "product_id": x["product_id"], "originProductNo": ch.get("originProductNo"), "channel": x["market_product_id"],
                             "sku": ch.get("sellerManagementCode"), "statusType": ch.get("statusType"), "display": ch.get("channelProductDisplayStatusType"),
                             "salePrice": ch.get("salePrice"), "discountedPrice": ch.get("discountedPrice"), "stock": ch.get("stockQuantity"),
                             "name": (ch.get("name") or "")[:40]})
        return by_ch
    t0 = time.time()
    await asyncio.gather(pmap(one_cp, cp, 5), read_nv() if nv else asyncio.sleep(0))
    print("snapshot done", round(time.time() - t0), "sec; coupang", len(jl_read(LIVE_CP)), "naver", len(jl_read(LIVE_NV)), flush=True)


def new_price(old):
    return apply_card_fx_buffer(int(old), 100)


async def build_plan():
    """라이브 스냅샷 + DB 변경 전 값 → 대상·새 가격 (plan.json). 읽기 전용."""
    c = Tortoise.get_connection("default")
    dbb = json.load(open(f"{W}/db_before.json"))
    ls = {x["id"]: x for x in await listings()}
    prod = {r["id"]: r for r in await c.execute_query_dict("select id, code, shop_hidden, deleted_at from product")}
    opts = {r["id"]: r for r in await c.execute_query_dict("select id, product_id, option1, option2, deleted_at from product_option")}
    ops = {}
    for r in dbb["option_price"]:
        ops[(r["platform"], r["product_id"], r["option_id"], r["bundle_qty"])] = r
    skipped = {"coupang": {}, "naver": {}, "shop": {}}
    out = {"coupang": [], "naver": [], "shop": []}

    def skip(pf, why, n=1):
        skipped[pf][why] = skipped[pf].get(why, 0) + n

    def excluded(pid, sku):
        p = prod.get(pid)
        if not p or p["deleted_at"]:
            return "삭제된 상품"
        if str(p["code"]).upper().startswith("TS-") or str(sku or "").upper().startswith("TS-"):
            return "TS- 시험 상품"
        if p["shop_hidden"]:
            return "shop_hidden"
        return None

    seen = {}
    for r in jl_read(LIVE_CP):
        seen[r["listing_id"]] = r      # 같은 listing 이 두 번 기록돼 있으면 마지막 것
    for lid, r in seen.items():
        x = ls.get(lid)
        if not x:
            continue
        if r.get("error"):
            skip("coupang", "읽기 실패 " + r["error"][:40]); continue
        for it in r["items"]:
            oid, bq = sku_parts(it.get("sku"))
            why = excluded(x["product_id"], it.get("sku"))
            st = r["status"]
            if why:
                skip("coupang", why); continue
            if st == "승인완료":
                if it.get("onSale") is not True:
                    skip("coupang", "판매중지(onSale=false)" if it.get("onSale") is False else "판매상태 못 읽음"); continue
                bucket = "sale"
            elif st in ("승인대기중", "심사중", "임시저장", "승인요청"):
                bucket = "pending"
            elif st in ("승인반려", "부분승인완료"):
                bucket = "rejected"
            else:
                skip("coupang", f"상태 {st}"); continue
            row = ops.get(("coupang", x["product_id"], oid, bq))
            cur = it.get("salePrice")
            out["coupang"].append({"bucket": bucket, "listing_id": lid, "product_id": x["product_id"], "product_code": prod[x["product_id"]]["code"],
                                   "option_id": oid, "bundle_qty": bq, "sku": it.get("sku"), "name": it.get("name"), "sellerProductId": r["spid"],
                                   "vendorItemId": it.get("vendorItemId"), "status": st, "before": cur, "new": new_price(cur),
                                   "invPrice": it.get("invPrice"), "originalPrice": it.get("originalPrice"),
                                   "option_price_id": row["id"] if row else None, "db_before": row["sale_price"] if row else None})
    for r in jl_read(LIVE_NV):
        x = ls.get(r["listing_id"])
        if not x or r.get("missing"):
            continue
        oid, bq = sku_parts(r.get("sku"))
        why = excluded(x["product_id"], r.get("sku"))
        if why:
            skip("naver", why); continue
        if r["statusType"] != "SALE":
            skip("naver", f"판매중지({r['statusType']})"); continue
        row = ops.get(("naver", x["product_id"], oid, bq))
        out["naver"].append({"bucket": "sale", "listing_id": r["listing_id"], "product_id": x["product_id"], "product_code": prod[x["product_id"]]["code"],
                             "option_id": oid, "bundle_qty": bq, "sku": r.get("sku"), "name": r.get("name"), "originProductNo": r["originProductNo"],
                             "channelProductNo": r["channel"], "status": r["statusType"], "before": r["salePrice"], "new": new_price(r["salePrice"]),
                             "discountedPrice": r.get("discountedPrice"),
                             "option_price_id": row["id"] if row else None, "db_before": row["sale_price"] if row else None})
    for s in dbb["shop_sale_price"]:
        p = prod.get(s["product_id"]); o = opts.get(s["option_id"])
        why = excluded(s["product_id"], None) if p else "상품 없음"
        if not why and (not o or o["deleted_at"]):
            why = "삭제된 옵션"
        if why:
            skip("shop", why); continue
        out["shop"].append({"product_id": s["product_id"], "product_code": p["code"], "option_id": s["option_id"], "before": s["price"], "new": new_price(s["price"]),
                            "list_price": s["list_price"], "freight": s["freight"], "discount_score": s["discount_score"], "score": s["score"], "fx": s["fx"]})
    out["skipped"] = skipped
    out["taken"] = time.strftime("%Y-%m-%d %H:%M:%S")
    json.dump(out, open(PLAN, "w"), ensure_ascii=False, default=str)
    return out


def stats(xs, key_b="before", key_n="new"):
    if not xs:
        return {}
    d = [x[key_n] - x[key_b] for x in xs]
    pct = [(x[key_n] / x[key_b] - 1) * 100 for x in xs if x[key_b]]
    return {"n": len(xs), "avg_up_won": round(sum(d) / len(d), 1), "min_pct": round(min(pct), 2), "avg_pct": round(sum(pct) / len(pct), 2), "max_pct": round(max(pct), 2)}


async def plan_cmd():
    out = await build_plan()
    from collections import Counter
    cp, nv, sh = out["coupang"], out["naver"], out["shop"]
    print("쿠팡 bucket", dict(Counter(x["bucket"] for x in cp)), "| 네이버", dict(Counter(x["bucket"] for x in nv)), "| 자사몰", len(sh))
    print("제외", json.dumps(out["skipped"], ensure_ascii=False))
    for nm, xs in (("coupang sale", [x for x in cp if x["bucket"] == "sale"]), ("coupang pending", [x for x in cp if x["bucket"] == "pending"]),
                   ("coupang rejected", [x for x in cp if x["bucket"] == "rejected"]), ("naver", nv), ("shop", sh)):
        print(nm, stats(xs))
    mis = lambda xs: sum(1 for x in xs if x.get("db_before") is not None and x["db_before"] != x["before"])
    print("DB option_price != 마켓 현재가:", "쿠팡", mis(cp), "네이버", mis(nv), "| option_price 행 없음:", sum(1 for x in cp if x["option_price_id"] is None), sum(1 for x in nv if x["option_price_id"] is None))
    print("쿠팡 invPrice != salePrice:", sum(1 for x in cp if x.get("invPrice") is not None and x["invPrice"] != x["before"]), "| 쿠팡 vendorItemId 없음:", sum(1 for x in cp if not x["vendorItemId"]))
    print("쿠팡 새가격 > originalPrice:", sum(1 for x in cp if x.get("originalPrice") and x["new"] > x["originalPrice"]), "/ 현재도 salePrice > originalPrice:", sum(1 for x in cp if x.get("originalPrice") and x["before"] > x["originalPrice"]))
    import random
    random.seed(1)
    ex = random.sample(cp, min(7, len(cp))) + random.sample(nv, min(7, len(nv))) + random.sample(sh, min(6, len(sh)))
    for x in ex:
        mk = "쿠팡" if "sellerProductId" in x else ("네이버" if "originProductNo" in x else "자사몰")
        print("예시", mk, x["product_code"], x.get("sku") or x["option_id"], x["before"], "->", x["new"])


def write_before():
    """되돌리기 정본: 변경 전 가격 전부 (상품·옵션·마켓 상품번호·마켓별 현재가). 고객 정보 없음."""
    p = json.load(open(PLAN))
    dbb = json.load(open(f"{W}/db_before.json"))
    keep = ("bucket", "product_id", "product_code", "option_id", "bundle_qty", "sku", "name", "sellerProductId", "vendorItemId", "originProductNo", "channelProductNo",
            "status", "before", "new", "originalPrice", "option_price_id", "db_before", "listing_id")
    out = {"taken": p["taken"], "rule": "새 가격 = ceil100(현재가 x 1.015)  [core/pricing_config.CARD_FX_BUFFER]",
           "coupang": [{k: x.get(k) for k in keep if k in x} for x in p["coupang"]],
           "naver": [{k: x.get(k) for k in keep if k in x} for x in p["naver"]],
           "shop_sale_price": [{k: x.get(k) for k in ("product_id", "product_code", "option_id", "before", "new", "list_price", "freight", "discount_score") } for x in p["shop"]],
           "shop_sale_price_full_before": dbb["shop_sale_price"],
           "skipped": p["skipped"]}
    json.dump(out, open(BEFORE, "w"), ensure_ascii=False, default=str, indent=0)
    print("before.json", os.path.getsize(BEFORE), "bytes")


def _cnt(res):
    try:
        return int(str(res[0]).split()[-1])
    except Exception:
        return 0


async def db_cmd():
    from services.pricing.shop_calc import discount_score
    import math
    p = json.load(open(PLAN))
    c = Tortoise.get_connection("default")
    n_op = n_op_skip = n_sh = n_sh_skip = n_li = 0
    dbops = {}
    for x in p["coupang"] + p["naver"]:
        if x["option_price_id"] is not None and x["bucket"] == "sale":     # 승인반려 등은 마켓 가격을 못 바꾸므로 DB 도 그대로
            dbops[x["option_price_id"]] = x
    if APPLY:
        for oid, x in dbops.items():
            res = await c.execute_query("update option_price set sale_price = $1, updated_at = now() where id = $2 and sale_price in ($3, $1)", [x["new"], oid, x["db_before"]])
            if _cnt(res): n_op += 1
            else: n_op_skip += 1
    for s in p["shop"]:
        fr, sc, fx = s["freight"], s["score"], s["fx"]
        lp = s["list_price"]
        if fr is not None and lp is not None:
            lp = int(math.ceil((s["new"] + fr) / 100) * 100)
        ds = s["discount_score"]
        if fr is not None and lp:
            ds = discount_score(fr, sc, lp, fx)
        if not APPLY:
            continue
        res = await c.execute_query("update shop_sale_price set price = $1, list_price = $2, discount_score = $3, updated_at = now() where option_id = $4 and price in ($5, $1)",
                                    [s["new"], lp, ds, s["option_id"], s["before"]])
        if _cnt(res): n_sh += 1
        else: n_sh_skip += 1
    by_l = {}
    for x in p["coupang"] + p["naver"]:
        if x["bucket"] == "sale":
            by_l.setdefault(x["listing_id"], {})[x["sku"]] = x["new"]
    if APPLY:
        for lid, m in by_l.items():
            row = await c.execute_query_dict("select items from market_listing where id = $1", [lid])
            items = row[0]["items"]
            items = json.loads(items) if isinstance(items, str) else items
            ch = False
            for it in items or []:
                if it.get("sku") in m and it.get("sale_price") != m[it["sku"]]:
                    it["sale_price"] = m[it["sku"]]; ch = True
            if ch:
                await c.execute_query("update market_listing set items = $1::jsonb where id = $2", [json.dumps(items, ensure_ascii=False), lid]); n_li += 1
    print(("적용" if APPLY else "dry"), "option_price 대상", len(dbops), "갱신", n_op, "건너뜀(그 사이 값이 바뀜)", n_op_skip, "| shop_sale_price 대상", len(p["shop"]), "갱신", n_sh, "건너뜀", n_sh_skip, "| market_listing 복사본", n_li)


async def cp_prices_of(spid):
    j = await capi("GET", f"{SP}/{spid}")
    d = j.get("data", j)
    return {str(it.get("vendorItemId")): it.get("salePrice") for it in d.get("items", [])}


def load_plan():
    """보통은 plan.json. revert 는 before.json 의 변경 전/후를 뒤집어서 같은 코드로 되돌린다."""
    if not REVERT:
        return json.load(open(PLAN))
    b = json.load(open(sys.argv[sys.argv.index("--before") + 1] if "--before" in sys.argv else BEFORE))
    sw = lambda xs: [{**x, "before": x["new"], "new": x["before"]} for x in xs]
    return {"coupang": sw(b["coupang"]), "naver": sw(b["naver"]), "shop": [], "before_doc": b}


async def coupang_cmd():
    p = load_plan()
    only = [x for x in p["coupang"] if x["bucket"] == "sale" and x["vendorItemId"]]
    done = {r["key"] for r in jl_read(DONE_CP) if r.get("ok")}
    todo = [x for x in only if f"cp{x['vendorItemId']}" not in done]
    lim = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    if lim:
        todo = todo[:lim]
    print("쿠팡 대상", len(only), "남은", len(todo), flush=True)
    ok = bad = 0
    for b in range(0, len(todo), 100):
        batch = todo[b:b + 100]
        for x in batch:
            key = f"cp{x['vendorItemId']}"
            if not APPLY:
                continue
            try:
                inv = (await asyncio.wait_for(capi("GET", f"{VI}/{x['vendorItemId']}/inventories"), 60)).get("data", {})
                cur = inv.get("salePrice")
                if cur == x["new"]:
                    jl_add(DONE_CP, {"key": key, "ok": True, "mode": "already", "price": cur}); ok += 1; continue
                if cur != x["before"]:
                    jl_add(DONE_CP, {"key": key, "ok": False, "err": f"현재가 {cur} 가 변경 전 {x['before']} 와 다름", "sku": x["sku"]}); bad += 1; continue
                await asyncio.wait_for(capi("PUT", f"{VI}/{x['vendorItemId']}/prices/{x['new']}", ""), 60)
                jl_add(DONE_CP, {"key": key, "ok": True, "mode": "put", "before": x["before"], "after": x["new"], "sku": x["sku"]}); ok += 1
            except Exception as e:
                jl_add(DONE_CP, {"key": key, "ok": False, "err": str(e)[:300], "sku": x["sku"], "spid": x["sellerProductId"]}); bad += 1
            await asyncio.sleep(0.25)
        print("쿠팡 배치", b // 100 + 1, "누적 ok", ok, "실패", bad, flush=True)
        await asyncio.sleep(2)
    print("coupang ok", ok, "bad", bad)


async def naver_cmd():
    p = load_plan()
    only = [x for x in p["naver"] if x["bucket"] == "sale"]
    done = {r["key"] for r in jl_read(DONE_NV) if r.get("ok")}
    todo = [x for x in only if f"nv{x['originProductNo']}" not in done]
    lim = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    if lim:
        todo = todo[:lim]
    print("네이버 대상", len(only), "남은", len(todo), flush=True)
    ok = bad = 0
    for b in range(0, len(todo), 100):
        batch = todo[b:b + 100]
        if not APPLY:
            continue
        body = {"multiProductUpdateRequestVos": [{"originProductNo": int(x["originProductNo"]), "multiUpdateTypes": ["SALE_PRICE"],
                                                  "productSalePrice": {"salePrice": x["new"]}} for x in batch]}
        st, j = await napi("PATCH", "/v1/products/origin-products/multi-update", body)
        res = j if isinstance(j, dict) else {}
        jl_add(DONE_NV, {"key": f"batch{b}", "ok": st == 200, "status": st, "resp": json.dumps(res, ensure_ascii=False)[:800], "n": len(batch)})
        if st != 200:
            bad += len(batch); print("naver batch FAIL", st, json.dumps(res, ensure_ascii=False)[:300], flush=True); continue
        print("응답 키", list(res.keys()), json.dumps(res, ensure_ascii=False)[:200], flush=True)
        for x in batch:
            jl_add(DONE_NV, {"key": f"nv{x['originProductNo']}", "ok": True, "before": x["before"], "after": x["new"], "sku": x["sku"], "unverified": True}); ok += 1
        print("네이버 배치", b // 100 + 1, "누적 요청 ok", ok, "실패", bad, flush=True)
        await asyncio.sleep(2)
    print("naver requested", ok, "bad", bad, "(결과는 verify 로 다시 읽어 확인)")


async def verify_cmd():
    """마켓 가격을 다시 읽어 새 가격과 비교. 결과를 verify.json 에 남긴다."""
    p = json.load(open(PLAN))
    res = {"coupang": {"match": 0, "old": 0, "other": 0, "bad": []}, "naver": {"match": 0, "old": 0, "other": 0, "bad": []}}
    cp = [x for x in p["coupang"] if x["bucket"] == "sale" and x["vendorItemId"]]
    by_sp = {}
    for x in cp:
        by_sp.setdefault(x["sellerProductId"], []).append(x)
    sem = asyncio.Semaphore(4)

    async def one(spid, xs):
        async with sem:
            try:
                cur = await asyncio.wait_for(cp_prices_of(spid), 90)
            except Exception as e:
                for x in xs:
                    res["coupang"]["other"] += 1; res["coupang"]["bad"].append({"sku": x["sku"], "err": str(e)[:80]})
                return
            for x in xs:
                v = cur.get(str(x["vendorItemId"]))
                if v == x["new"]: res["coupang"]["match"] += 1
                elif v == x["before"]: res["coupang"]["old"] += 1; res["coupang"]["bad"].append({"sku": x["sku"], "spid": spid, "now": v, "want": x["new"]})
                else: res["coupang"]["other"] += 1; res["coupang"]["bad"].append({"sku": x["sku"], "spid": spid, "now": v, "want": x["new"]})
    await asyncio.gather(*[one(s, xs) for s, xs in by_sp.items()])
    by_ch = {}
    page = 1
    while True:
        st, j = await napi("POST", "/v1/products/search", {"page": page, "size": 500, "orderType": "NO", "productStatusTypes": ["SALE", "SUSPENSION", "OUTOFSTOCK"]})
        if st != 200:
            print("naver search fail", st); break
        for c in j.get("contents") or []:
            for ch in c.get("channelProducts") or []:
                by_ch[str(ch.get("channelProductNo"))] = ch
        if page >= (j.get("totalPages") or 1):
            break
        page += 1; await asyncio.sleep(1)
    for x in p["naver"]:
        ch = by_ch.get(str(x["channelProductNo"]))
        v = ch.get("salePrice") if ch else None
        if v == x["new"] and ch.get("statusType") == "SALE": res["naver"]["match"] += 1
        elif v == x["before"]: res["naver"]["old"] += 1; res["naver"]["bad"].append({"sku": x["sku"], "now": v, "want": x["new"]})
        else: res["naver"]["other"] += 1; res["naver"]["bad"].append({"sku": x["sku"], "now": v, "want": x["new"], "status": ch.get("statusType") if ch else None})
    c = Tortoise.get_connection("default")
    rows = {r["id"]: r["sale_price"] for r in await c.execute_query_dict("select id, sale_price from option_price")}
    dbm = sum(1 for x in p["coupang"] + p["naver"] if x["option_price_id"] and x["bucket"] == "sale" and rows.get(x["option_price_id"]) == x["new"])
    dbt = sum(1 for x in p["coupang"] + p["naver"] if x["option_price_id"] and x["bucket"] == "sale")
    sp = {r["option_id"]: r["price"] for r in await c.execute_query_dict("select option_id, price from shop_sale_price")}
    shm = sum(1 for s in p["shop"] if sp.get(s["option_id"]) == s["new"])
    res["db"] = {"option_price_match": dbm, "option_price_total": dbt, "shop_match": shm, "shop_total": len(p["shop"])}
    for k in ("coupang", "naver"):
        res[k]["total"] = res[k]["match"] + res[k]["old"] + res[k]["other"]
        res[k]["rate"] = round(res[k]["match"] / res[k]["total"] * 100, 2) if res[k]["total"] else None
    json.dump(res, open(f"{W}/verify.json", "w"), ensure_ascii=False, indent=1)
    print(json.dumps({k: ({kk: vv for kk, vv in v.items() if kk != "bad"} if isinstance(v, dict) and "bad" in v else v) for k, v in res.items()}, ensure_ascii=False))
    print("불일치 예시", json.dumps((res["coupang"]["bad"] + res["naver"]["bad"])[:8], ensure_ascii=False))


async def revert_db():
    """DB 되돌리기: before.json 의 변경 전 값으로. 지금 값이 이번에 올린 새 값일 때만 (그 사이 다른 사람이 바꾼 값은 건드리지 않음)."""
    p = load_plan(); b = p["before_doc"]
    c = Tortoise.get_connection("default")
    n1 = n2 = n3 = 0
    for x in p["coupang"] + p["naver"]:
        if x.get("bucket") != "sale" or x.get("option_price_id") is None:
            continue
        if APPLY:
            res = await c.execute_query("update option_price set sale_price = $1, updated_at = now() where id = $2 and sale_price = $3", [x["db_before"], x["option_price_id"], x["before"]])
            n1 += 1 if _cnt(res) else 0
    new_by = {s["option_id"]: s["new"] for s in b["shop_sale_price"]}
    for s in b["shop_sale_price_full_before"]:
        if s["option_id"] in new_by and APPLY:
            res = await c.execute_query("update shop_sale_price set price = $1, list_price = $2, discount_score = $3, updated_at = now() where option_id = $4 and price = $5",
                                        [s["price"], s["list_price"], s["discount_score"], s["option_id"], new_by[s["option_id"]]])
            n2 += 1 if _cnt(res) else 0
    by_l = {}
    for x in p["coupang"] + p["naver"]:
        if x.get("bucket") == "sale" and x.get("listing_id"):
            by_l.setdefault(x["listing_id"], {})[x["sku"]] = x["new"]     # swap 된 상태라 new = 원래 가격
    if APPLY:
        for lid, m in by_l.items():
            row = await c.execute_query_dict("select items from market_listing where id = $1", [lid])
            items = row[0]["items"]; items = json.loads(items) if isinstance(items, str) else items
            ch = False
            for it in items or []:
                if it.get("sku") in m and it.get("sale_price") != m[it["sku"]]:
                    it["sale_price"] = m[it["sku"]]; ch = True
            if ch:
                await c.execute_query("update market_listing set items = $1::jsonb where id = $2", [json.dumps(items, ensure_ascii=False), lid]); n3 += 1
    print(("되돌림" if APPLY else "dry"), "option_price", n1, "shop_sale_price", n2, "market_listing 복사본", n3)


async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "snapshot":
        await snapshot()
    elif cmd == "plan":
        await plan_cmd()
    elif cmd == "before":
        write_before()
    elif cmd == "db":
        await db_cmd()
    elif cmd == "coupang":
        await coupang_cmd()
    elif cmd == "naver":
        await naver_cmd()
    elif cmd == "verify":
        await verify_cmd()
    elif cmd == "revert":
        sub = sys.argv[2] if len(sys.argv) > 2 else ""
        if sub == "db":
            await revert_db()
        elif sub == "coupang":
            await coupang_cmd()
        elif sub == "naver":
            await naver_cmd()
        else:
            print("revert db|coupang|naver [--apply] [--before 경로]")
    else:
        print("unknown", cmd)

if __name__ == "__main__":
    asyncio.run(main())
