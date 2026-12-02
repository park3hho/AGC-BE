"""네이버 상세 이미지만 교체 (2026-12-02 통관 문구 정정 일괄 교체)

판매중 등록 기록(market_listing, 판매중지는 건드리지 않음)을 그룹상품(memo 'group N') 단위로 묶어
- 최신 export(content_hash 가 지금과 같은 것) PNG 를 네이버 이미지 서버에 올리고
- 그룹 GET → commonDetailContent 만 바꿔 PUT (나머지 필드는 GET 한 값 그대로 · 가격/재고/옵션 안 바꿈)
- 한 그룹에 판매중지가 섞여 있으면(혼재) 그룹 PUT 대신 판매중 원상품만 origin PUT (판매중지 상품이 되살아나지 않게)
- 개별 상품(그룹 아님)은 origin PUT.
결과는 /private/market/w/nv_swap.jsonl (성공한 그룹·원상품은 다시 안 함, --force 로 다시).

  docker exec -w /app -e PYTHONPATH=/app agc_app python scripts/market/nv_detail_swap.py [--apply] [--limit N] [--groups g,g] [--force]
"""
import asyncio, json, os, re, sys, time, uuid, urllib.request, urllib.error
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _naver_auth, NAVER_BASE
from services.product import listing_service as ls
from services.product import detail_page_service as dps
from services.product.detail_export_service import content_hash
from models.product.detail_page import DetailPage, DetailPageExport

STATE = "/private/market/w/nv_swap.jsonl"
args = sys.argv[1:]
APPLY = "--apply" in args
FORCE = "--force" in args
LIMIT = int(args[args.index("--limit") + 1]) if "--limit" in args else None
ONLY = set(args[args.index("--groups") + 1].split(",")) if "--groups" in args else None
TOKEN = {"v": None, "t": 0}


async def token():
    if not TOKEN["v"] or time.time() - TOKEN["t"] > 1500:
        TOKEN["v"] = await _naver_auth()
        TOKEN["t"] = time.time()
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


async def napi(method, path, body=None, raw=None, ctype="application/json"):
    st, j = 0, {}
    for i in range(8):
        tk = await token()
        data = raw if raw is not None else (json.dumps(body, ensure_ascii=False).encode() if body is not None else None)
        st, j = await asyncio.to_thread(_req, method, NAVER_BASE + path, {"Authorization": f"Bearer {tk}", "Content-Type": ctype}, data)
        if st in (429, 0) or (st == 400 and "ALREADY_RESERVED" in json.dumps(j)):
            await asyncio.sleep(3 + 3 * i)
            continue
        return st, j
    return st, j


async def upload_images(paths):
    urls = []
    for i in range(0, len(paths), 10):
        b = uuid.uuid4().hex
        parts = []
        for p in paths[i:i + 10]:
            ext = p.rsplit(".", 1)[-1].lower()
            ct = "image/png" if ext == "png" else "image/jpeg"
            parts.append(f"--{b}\r\nContent-Disposition: form-data; name=\"imageFiles\"; filename=\"{os.path.basename(p)}\"\r\nContent-Type: {ct}\r\n\r\n".encode() + open(p, "rb").read() + b"\r\n")
        raw = b"".join(parts) + f"--{b}--\r\n".encode()
        st, j = await napi("POST", "/v1/product-images/upload", raw=raw, ctype=f"multipart/form-data; boundary={b}")
        if st != 200:
            raise RuntimeError(f"image upload {st} {json.dumps(j, ensure_ascii=False)[:300]}")
        urls += [x["url"] for x in j.get("images", [])]
    return urls


def local(u):
    return "/uploads/" + u[len("/files/"):]


def gsig(gp):
    return [(s.get("originProductNo"), s.get("salePrice"), s.get("stockQuantity"), s.get("sellerCodeInfo"),
             json.dumps(s.get("standardPurchaseOptions"), sort_keys=True)) for s in gp.get("specificProducts") or []]


def rec(r):
    r["t"] = time.strftime("%m-%d %H:%M:%S")
    with open(STATE, "a") as f:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")


def load_done():
    done = set()
    if os.path.exists(STATE):
        for l in open(STATE):
            try:
                r = json.loads(l)
            except Exception:
                continue
            if r.get("ok"):
                done.add(r["key"])
    return done


async def wait_update(req_id, group=True):
    path = f"/v2/standard-group-products/status?type=UPDATE&requestId={req_id}" if group else None
    last = None
    for i in range(30):
        await asyncio.sleep(2)
        st, j = await napi("GET", path)
        last = (st, j)
        s = j.get("progress") or j.get("status") or ""
        if isinstance(s, dict):
            s = s.get("state") or ""
        if st == 200 and str(s).upper() in ("COMPLETED", "FAILED"):
            return str(s).upper(), j
    return "TIMEOUT", (last[1] if last else {})


async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    common = dps._common_payload(await dps._get_common())
    done = set() if FORCE else load_done()
    rows = await ls.alive().filter(platform="naver").order_by("product_id", "id").values("id", "market_product_id", "product_id", "status", "memo")
    groups = {}
    for r in rows:
        m = re.search(r"group (\d+)", r["memo"] or "")
        key = f"g{m.group(1)}" if m else f"s{r['market_product_id']}"
        groups.setdefault(key, []).append(r)
    cache, imgcache = {}, {}
    n = 0
    for key, rs in groups.items():
        if ONLY and key[1:] not in ONLY:
            continue
        active = [r for r in rs if r["status"] == "판매중"]
        if not active:
            continue                       # 판매중지만 있는 그룹·상품은 안 건드림
        if key in done:
            continue
        if LIMIT is not None and n >= LIMIT:
            break
        pid = rs[0]["product_id"]
        if "--strict" not in args:
            if pid not in cache:
                dp = await DetailPage.get_or_none(product_id=pid)
                e0 = None
                if dp and dp.status.value == "approved":
                    e0 = await DetailPageExport.filter(page_id=dp.id, platform="naver", content_hash=content_hash(dp.content, common)).order_by("-version").first()
                cache[pid] = e0
            if not cache[pid]:
                continue                    # 아직 새 export 가 없는 제품은 건너뜀 (나중에 다시 실행)
        n += 1
        mixed = len(active) != len(rs)
        try:
            if pid not in cache:
                dp = await DetailPage.get_or_none(product_id=pid)
                e = None
                if dp and dp.status.value == "approved":
                    h = content_hash(dp.content, common)
                    e = await DetailPageExport.filter(page_id=dp.id, platform="naver", content_hash=h).order_by("-version").first()
                cache[pid] = e
            e = cache[pid]
            if not e:
                raise RuntimeError("no current export")
            if not APPLY:
                print(key, "dry", "mixed" if mixed else "", len(active), "of", len(rs), "v", e.version)
                continue
            if pid not in imgcache:
                imgcache[pid] = await upload_images([local(f["url"]) for f in e.files])
            html = "".join(f'<img src="{u}" style="width:100%;display:block" />' for u in imgcache[pid])
            if key.startswith("g") and not mixed:
                g = key[1:]
                st, j = await napi("GET", f"/v2/standard-group-products/{g}")
                if st != 200:
                    raise RuntimeError(f"GET group {st} {json.dumps(j, ensure_ascii=False)[:200]}")
                gp = j["groupProduct"]
                nsp = len(gp.get("specificProducts") or [])
                before = gsig(gp)
                gp["commonDetailContent"] = html
                st, j = await napi("PUT", f"/v2/standard-group-products/{g}", {"groupProduct": gp})
                if st != 200:
                    raise RuntimeError(f"PUT group {st} {json.dumps(j, ensure_ascii=False)[:400]}")
                req_id = j.get("requestId")
                res, jj = await wait_update(req_id) if req_id else ("NOREQ", j)
                if res != "COMPLETED":
                    raise RuntimeError(f"group update {res} {json.dumps(jj, ensure_ascii=False)[:400]}")
                st, j = await napi("GET", f"/v2/standard-group-products/{g}")
                same = st == 200 and gsig(j["groupProduct"]) == before
                rec({"key": key, "ok": True, "mode": "group", "pid": pid, "ver": e.version, "n_specific": nsp, "same": same})
                print(key, "OK group", nsp, "same" if same else "DIFF!")
            else:
                # 혼재 그룹 · 개별 상품 — 판매중인 원상품만 origin PUT
                nos = []
                for r in active:
                    m = re.search(r"originProductNo (\d+)", r["memo"] or "")
                    if m:
                        nos.append(int(m.group(1)))
                    else:
                        st, j = await napi("GET", f"/v2/products/channel-products/{r['market_product_id']}")
                        if st != 200:
                            raise RuntimeError(f"channel GET {st}")
                        gno = (j.get("groupProduct") or {}).get("groupProductNo")
                        if not gno:
                            raise RuntimeError("channel product has no group / origin no")
                        st, jg = await napi("GET", f"/v2/standard-group-products/{gno}")
                        if st != 200:
                            raise RuntimeError(f"GET group {gno} {st}")
                        nos += [int(s["originProductNo"]) for s in jg["groupProduct"]["specificProducts"]]
                for no in dict.fromkeys(nos):
                    if f"o{no}" in done:
                        continue
                    st, j = await napi("GET", f"/v2/products/origin-products/{no}")
                    if st != 200:
                        raise RuntimeError(f"GET origin {no} {st}")
                    op = j["originProduct"]
                    if op.get("statusType") != "SALE":
                        rec({"key": f"o{no}", "ok": True, "mode": "skip-not-sale", "status": op.get("statusType")})
                        done.add(f"o{no}")
                        continue
                    op["detailContent"] = html
                    body = {"originProduct": op}
                    if j.get("smartstoreChannelProduct"):
                        body["smartstoreChannelProduct"] = j["smartstoreChannelProduct"]
                    st, j2 = await napi("PUT", f"/v2/products/origin-products/{no}", body)
                    if st != 200:
                        raise RuntimeError(f"PUT origin {no} {st} {json.dumps(j2, ensure_ascii=False)[:400]}")
                    rec({"key": f"o{no}", "ok": True, "mode": "origin", "pid": pid})
                    done.add(f"o{no}")
                    await asyncio.sleep(0.4)
                rec({"key": key, "ok": True, "mode": "origins", "pid": pid, "ver": e.version, "n": len(nos)})
                print(key, "OK origins", len(nos))
        except Exception as ex:
            rec({"key": key, "ok": False, "pid": pid, "err": str(ex)[:500]})
            print(key, "FAIL", str(ex)[:250])
        await asyncio.sleep(0.5)
    print("done", n)

asyncio.run(main())


