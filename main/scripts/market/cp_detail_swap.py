"""쿠팡 상세 이미지만 교체 (2026-12-02 통관 문구 정정 일괄 교체)

기존 seller-product 를 GET → 모든 item 의 contents(상세 이미지)만 최신 export(content_hash 가 지금과 같은 것)로 바꿔 PUT(requested=True).
가격·재고·옵션·이름은 GET 한 값 그대로. 결과는 /private/market/w/cp_swap.jsonl, 이미 성공한 건은 건너뜀 (다시 하려면 --force).

  docker exec -w /app -e PYTHONPATH=/app agc_app python scripts/market/cp_detail_swap.py [--apply] [--limit N] [--ids spid,spid] [--force] [--verify]
"""
import asyncio, json, sys, os, time
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _coupang_call
from services.product import listing_service as ls
from services.product import detail_page_service as dps
from services.product.detail_export_service import content_hash
from models.product.detail_page import DetailPage, DetailPageExport

PUB = "https://api.eidofood.com"
SP = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
STATE = "/private/market/w/cp_swap.jsonl"
args = sys.argv[1:]
APPLY = "--apply" in args
FORCE = "--force" in args
VERIFY = "--verify" in args
LIMIT = int(args[args.index("--limit") + 1]) if "--limit" in args else None
SHARD = tuple(int(x) for x in args[args.index("--shard") + 1].split("/")) if "--shard" in args else None   # i/n
IDS = set(args[args.index("--ids") + 1].split(",")) if "--ids" in args else None


async def call(method, path, body=None):
    last = None
    for i in range(7):
        try:
            return await asyncio.wait_for(_coupang_call(method, path, "", body), 40)
        except asyncio.TimeoutError as e:
            last = RuntimeError("timeout")
            if method == "PUT":
                raise last              # PUT 은 더 보내지 않고 실패 처리 (중복 수정 방지)
            continue
        except Exception as e:
            last = e
            if "429" in str(e):
                await asyncio.sleep(5 + 5 * i)
                continue
            raise
    raise last


def load_done():
    done = {}
    if os.path.exists(STATE):
        for l in open(STATE):
            try:
                r = json.loads(l)
            except Exception:
                continue
            if r.get("ok"):
                done[str(r["spid"])] = r
    return done


def load_failed():
    bad = set()
    if os.path.exists(STATE):
        for l in open(STATE):
            try:
                r = json.loads(l)
            except Exception:
                continue
            if not r.get("ok") and "HTTP 400" in str(r.get("err", "")):
                bad.add(str(r["spid"]))
    return bad


def rec(r):
    r["t"] = time.strftime("%m-%d %H:%M:%S")
    with open(STATE, "a") as f:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")


def sig(d):
    return [(it.get("sellerProductItemId"), it.get("vendorItemId"), it.get("itemName"), it.get("salePrice"), it.get("maximumBuyCount"),
             it.get("externalVendorSku")) for it in d.get("items", [])]


async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    common = dps._common_payload(await dps._get_common())
    done = {} if FORCE else load_done()
    failed = load_failed() if "--skipfail" in args else set()
    rows = await ls.alive().filter(platform="coupang").order_by("product_id", "id").values("market_product_id", "product_id", "status")
    cache = {}
    n = ok = fail = skip = 0
    for r in rows:
        spid = str(r["market_product_id"])
        if IDS and spid not in IDS:
            continue
        if spid in done or spid in failed:
            skip += 1
            continue
        if SHARD and int(spid) % SHARD[1] != SHARD[0]:
            continue
        if LIMIT is not None and n >= LIMIT:
            break
        pid = r["product_id"]
        if pid not in cache:
            dp = await DetailPage.get_or_none(product_id=pid)
            e = None
            if dp and dp.status.value == "approved":
                h = content_hash(dp.content, common)
                e = await DetailPageExport.filter(page_id=dp.id, platform="coupang", content_hash=h).order_by("-version").first()
            cache[pid] = e
        e = cache[pid]
        if not e and "--strict" not in args:
            continue                        # 아직 새 export 가 없는 제품은 건너뜀 (나중에 다시 실행)
        n += 1
        if not e:
            rec({"spid": spid, "pid": pid, "ok": False, "err": "no current export"})
            fail += 1
            print(spid, "no current export")
            continue
        print(spid, "start", flush=True)
        try:
            d = ls._ok(await call("GET", f"{SP}/{spid}")).get("data") or {}
            if not d.get("items"):
                raise RuntimeError("no items")
            before = sig(d)
            urls = [PUB + f["url"] for f in e.files]
            contents = [{"contentsType": "IMAGE_NO_SPACE", "contentDetails": [{"content": u, "detailType": "IMAGE"} for u in urls]}]
            for it in d["items"]:
                it["contents"] = contents
            d["requested"] = True
            if not APPLY:
                print(spid, "dry", len(d["items"]), "items", len(urls), "imgs v", e.version)
                continue
            res = await call("PUT", SP, d)
            code = res.get("code")
            if str(code) not in ("200", "SUCCESS"):
                raise RuntimeError(f"PUT code={code} {(res.get('message') or '')[:300]}")
            out = {"spid": spid, "pid": pid, "ok": True, "ver": e.version, "n_items": len(d["items"]), "status_before": r["status"]}
            if VERIFY:
                d2 = ls._ok(await call("GET", f"{SP}/{spid}")).get("data") or {}
                out["same_items"] = sig(d2) == before
                out["status_after"] = d2.get("statusName")
                if not out["same_items"]:
                    out["diff"] = [before, sig(d2)]
            rec(out)
            ok += 1
            print(spid, "OK", out.get("same_items"), out.get("status_after"))
        except Exception as ex:
            rec({"spid": spid, "pid": pid, "ok": False, "err": str(ex)[:400]})
            fail += 1
            print(spid, "FAIL", str(ex)[:200])
        await asyncio.sleep(1.0)
    print(f"done n={n} ok={ok} fail={fail} skip={skip}")

asyncio.run(main())
