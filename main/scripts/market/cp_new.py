import asyncio, json, re, sys, os
sys_argv = list(sys.argv); sys.argv = ["x"]
src = open("/app/scripts/market/cp_base.py").read()
src = src.replace('json.load(open("/private/market/small_imgs.json"))', '[]').replace('/private/market/cp_create.log', '/private/market/cp_new.log')
exec(src.split("async def main(args):")[0])
sys.argv = sys_argv
from services.product.detail_export_service import jpeg_size, png_size
sys.path.insert(0, "/app/scripts/market")

_strip_cn0 = strip_cn
def strip_cn(s):
    s = re.sub(r"^\s*\[[^\]]*\]\s*", "", s or "")
    s = re.sub(r"\(([^)]*)\)", lambda m: "" if re.search(r"\d\s*(ml|mL|g|kg|L)|·|,|×|캔|팩|병", m.group(1)) else m.group(0), s)
    return _strip_cn0(s)

KW_CAT = [(re.compile(r"전해질|스포츠|이온"), (58770, "스포츠/이온음료"))]

GENERIC = ["중국음료", "해외직구", "중국직구", "구매대행", "중국식품", "수입음료", "직구음료", "중국현지음료", "대륙음료", "중국편의점"]
TEA_GENERIC = ["중국차", "티백", "해외직구", "중국직구", "구매대행", "중국식품", "수입차", "직구차", "찻잎", "차선물"]
BAN = {"레드불", "redbull", "RedBull"}
# 미국(아마존) 상품 태그 (2026-12-14) — 과자 스크립트(snack_cp)는 GENERIC 을 과자용으로 바꿔 쓰므로 그걸 보고 고른다
US_BEV = ["미국음료", "해외직구", "미국직구", "아마존직구", "구매대행", "수입음료", "직구음료", "미국식품", "미국편의점", "미국탄산음료"]
US_SNACK = ["미국과자", "미국간식", "해외직구", "미국직구", "아마존직구", "구매대행", "수입과자", "직구과자", "미국식품", "미국캔디"]
UNIT_WORD = re.compile(r"^\d|ml$|^x$|캔$|병$|팩$|개입$|박스$")

def img_ok(u):
    try:
        b = open("/uploads/" + u[len("/files/"):], "rb").read()
    except Exception:
        return False
    s = jpeg_size(b) or png_size(b)
    return bool(s and s[0] >= 500 and s[1] >= 500)

def pick_photo(pr, prod_photos):
    cands = [pr["photo"]] + list(prod_photos)
    for u in cands:
        if u and img_ok(u):
            return u
    return None

def make_tags(pr, catname, is_tea):
    words = [pr["brand"], strip_cn(pr["flavor"])]
    t = re.sub(r"[\[\]()·,/]", " ", strip_cn(pr["title"]))
    words += [w for w in t.split() if len(w) >= 2 and not UNIT_WORD.search(w)]
    leaf = (catname.split(">")[-1].strip() if catname else "")
    if leaf: words.append(leaf)
    words += [pr["brand"] + (strip_cn(pr["flavor"]) or "")]
    if pr.get("country") == "US":
        words += US_SNACK if "중국과자" in GENERIC else US_BEV
    else:
        words += (TEA_GENERIC if is_tea else GENERIC)
    out = []
    for w in words:
        w = re.sub(r"[^0-9A-Za-z가-힣]", "", w or "")
        if 1 < len(w) <= 20 and w not in out and w not in BAN:
            out.append(w)
    return out[:20]

LISTED = set()
LISTED_SKUS = set()   # 쿠팡 등록 기록에 있는 sku (add-flavor)
BARCODES = {}
PCAT = {}
BEV_OK = {"58795","58770","72807","111595","58768","72815","58779","72812","72824","58762","58962","58769","58771","58772","58773","58774","58775","58776","58777","58778","58780","72808","72809","72810","72811","72813","72814","72816","72817"}

async def main(args):
    dry = "--dry" in args
    add_flavor = "--add-flavor" in args   # 이미 올린 제품에 새 맛(옵션)만 추가 — 기존 상품은 그대로 (2026-11-18)
    pids = [int(a) for a in args if a.isdigit()]
    await Tortoise.init(config=TORTOISE_ORM)
    conn = Tortoise.get_connection("default")
    for r in await q(conn, "select product_id from market_listing where platform='coupang' and deleted_at is null"):
        LISTED.add(r["product_id"])
    for r in await q(conn, "select x->>'sku' sku from market_listing ml, jsonb_array_elements(ml.items) x where ml.platform='coupang' and ml.deleted_at is null"):
        if r["sku"]: LISTED_SKUS.add(r["sku"])
    for r in await q(conn, "select id, barcode from product_option where deleted_at is null and barcode is not null and barcode <> ''"):
        BARCODES[r["id"]] = r["barcode"].strip()
    for pid in pids:
        if pid in LISTED and not add_flavor:
            log(f"  skip pid {pid} (already listed)"); continue
        try:
            prs = await build_products(conn, pid)
            prow = (await q(conn, "select photos, category, title_ko from product where id=$1", pid))[0]
            photos = prow["photos"] if isinstance(prow["photos"], list) else json.loads(prow["photos"] or "[]")
            is_tea = prow["category"] == "tea"
        except Exception as e:
            log(f"  ! pid {pid} build error {e}"); continue
        for pr in prs:
            key = f"{pr['code']}|{pr['flavor']}"
            if key in DONE:
                log(f"   skip {key} (done)"); continue
            ph = pick_photo(pr, photos)
            if not ph:
                log(f"  ! {key} no photo >=500px"); continue
            pr["photo"] = ph
            try:
                if pid in PCAT:
                    cat, catname = PCAT[pid]
                elif is_tea:
                    cat, catname = 58874, "기타전통차류"
                else:
                    cat, catname = await predict(pr["pname"])
                    if str(cat) not in BEV_OK:
                        t = pr["title"]
                        if re.search(r"탄산|소다|콜라|스파클링|기포", t): cat, catname = 58768, "기타탄산음료"
                        elif re.search(r"전해질|스포츠|이온", t): cat, catname = 58770, "스포츠/이온음료"
                        elif re.search(r"커피|라테|아메리카노", t): cat, catname = 58795, "커피음료"
                        elif re.search(r"차|티", t): cat, catname = 72815, "기타차음료"
                        else: cat, catname = 72807, "기타 과일/야채 음료"
                        log(f"   category fallback -> {cat} {catname}")
                ov = OVERRIDE.get(catname)
                if ov: cat, catname = ov
                if not is_tea:
                    for rx, cc in KW_CAT:
                        if rx.search(pr["title"]): cat, catname = cc; break
                PCAT[pid] = (cat, catname)
                m = await meta(cat)
            except Exception as e:
                log(f"  ! {key} predict/meta error {str(e)[:200]}"); continue
            food_type = catname.split(">")[-1].strip() if catname else "상품 상세페이지 참조"
            body = payload(pr, cat, m, food_type)
            if is_tea:
                for it, (sp, total, name, r) in zip(body["items"], pr["specs"]):
                    bq = r["bundle_qty"] or 1
                    boxes = max(1, total // sp["cnt"]) if sp["cnt"] else bq
                    it["attributes"] = [{"attributeTypeName": "최소 중량", "attributeValueName": f"{sp['amt']}{sp['unit']}"},
                                         {"attributeTypeName": "개당 수량", "attributeValueName": f"{sp['cnt']}개입"},
                                         {"attributeTypeName": "수량", "attributeValueName": f"{boxes}박스"}]
            tags = make_tags(pr, catname, is_tea)
            for it in body["items"]:
                it["searchTags"] = tags
            if pr["brand"] in BRAND_IDS:
                body["brandId"] = BRAND_IDS[pr["brand"]]
            elif pr.get("country") == "US" and pr["brand"] in US_BRAND_IDS:   # 미국 공식 브랜드 (2026-12-16)
                body["brandId"] = US_BRAND_IDS[pr["brand"]]
            else:   # AGC 브랜드 목록(brand_registry)에 쿠팡 승인·기존 브랜드로 연결돼 있으면 그 ID (2026-12-31)
                reg = await q(conn, "select b.name_ko, b.coupang_brand_id from product p join brand_registry b on b.id=p.brand_id where p.id=$1 and b.deleted_at is null and b.coupang_status in ('승인','기존') and b.coupang_brand_id is not null", pid)
                if reg:
                    body["brandId"] = reg[0]["coupang_brand_id"]; body["brand"] = reg[0]["name_ko"]
            if body.get("brandId") in BRAND_OFFICIAL:   # brand 칸 = 쿠팡 공식 브랜드명 (12/16)
                body["brand"] = BRAND_OFFICIAL[body["brandId"]]
            # 바코드(GTIN): 옵션에 있으면 넣고, 공식 브랜드 상품은 바코드 없는 옵션을 빼서 올린다
            keep = []
            used_bc = set()   # 같은 바코드를 쓰는 옵션(12병·15병 등)은 첫 옵션만 바코드, 나머지는 emptyBarcode (2026-11-17)
            set_skus = {it["externalVendorSku"] for it, sp in zip(body["items"], pr["specs"]) if (sp[3].get("set_qty") or 1) > 1}   # 미국 묶음 판매 — 낱개 바코드를 상품 바코드로 쓰지 않는다 (2026-12-31)
            for it in body["items"]:
                mo = re.match(r".*-(\d+)(?:x\d+)?$", it["externalVendorSku"])
                bc = BARCODES.get(int(mo.group(1))) if mo else None
                if bc and bc in used_bc:
                    it["barcode"] = ""; it["emptyBarcode"] = True; it["emptyBarcodeReason"] = "같은 바코드 옵션이 따로 있음"
                    if re.search(r"x\d+$", it["externalVendorSku"]):   # 묶음(x2 등)은 공식 브랜드 GTIN 속성이 필요 — 없으면 "MPN/GTIN 속성 누락" (2026-11-18 오리온 x2)
                        it["attributes"].append({"attributeTypeName": "Global Trade Item Number", "attributeValueName": bc})
                    keep.append(it); continue
                if bc:
                    used_bc.add(bc)
                    it["attributes"].append({"attributeTypeName": "Global Trade Item Number", "attributeValueName": bc})
                    if it["externalVendorSku"] in set_skus or re.search(r"x\d+$", it["externalVendorSku"]):
                        it["barcode"] = ""; it["emptyBarcode"] = True; it["emptyBarcodeReason"] = "묶음 상품(낱개 바코드는 단품 옵션에 등록)"
                    else:
                        it["barcode"] = bc; it["emptyBarcode"] = False; it["emptyBarcodeReason"] = ""
                if bc or not body.get("brandId") or "--try-nobc" in args:   # 바코드 없는 중국 브랜드 상품도 brandId 로 시도 (12/16)
                    keep.append(it)
            if not keep:
                log(f"  ! {key} skipped: brand product without barcode"); continue
            if add_flavor:   # 이미 쿠팡 등록 기록에 있는 옵션(옵션 id·묶음 수)은 빼고 새 것만
                keep = [it for it in keep if it["externalVendorSku"] not in LISTED_SKUS]
                if not keep:
                    log(f"   skip {key} (add-flavor: all options already listed)"); continue
            body["items"] = keep
            log(f"== {key} {pr['pname']} | cat {cat} {catname} | 무료배송 | tags {len(tags)} {tags} | " + str([(i['itemName'], i['salePrice'], i['externalVendorSku']) for i in body['items']]))
            if dry:
                json.dump(body, open(f"/private/market/cpnew_{pr['code']}.json", "w"), ensure_ascii=False); continue
            if body.pop("_us_place_missing", None):
                log(f"  ! {key} 미국 출고지·반품지 미등록 (cp_base.US_PLACES) — 건너뜀"); continue
            for attempt in range(3):
                try:
                    r = await call("POST", SP, "", body)
                    msg = r.get("message") or ""
                    log(f"   POST {r.get('code')} spid={r.get('data')} {msg[:160]}")
                    if r.get("code") == "SUCCESS" and r.get("data"):
                        DONE.add(key); open("/private/market/cp_done.txt", "a").write(f"{key}|{r.get('data')}\n"); break
                    # 2026-12-16 사용자: 저가 상품은 반품비를 쿠팡 허용 상한으로 낮춰 등록 (초도반품배송비 + 반품배송비 <= 상한)
                    mcap = re.search(r"반품배송비는 0원 ~ ([\d,]+)원", msg)
                    if mcap and attempt < 2:
                        cap = int(mcap.group(1).replace(",", ""))
                        first = min(int(body.get("deliveryChargeOnReturn") or 0), cap // 2 // 100 * 100)
                        body["deliveryChargeOnReturn"] = first; body["returnCharge"] = cap - first
                        log(f"   반품비 상한 {cap} → 초도 {first} + 반품 {cap - first} 로 재시도"); continue
                    # 2026-12-16 사용자: 브랜드 거절을 '브랜드 없이 · 상품명에서 브랜드 단어 빼고' 로 우회하지 않는다 → 등록 안 하고 목록으로
                    if re.search(r"브랜드|MPN/GTIN|Brand", msg):
                        open("/private/market/cp_brand_blocked.txt", "a").write(f"{key}\t{pr['brand']}\t{msg[:200]}\n")
                        log(f"  ! {key} 브랜드·GTIN 거절 — 등록 안 함 (cp_brand_blocked.txt)")
                    break
                except Exception as e:
                    log(f"   ERR {str(e)[:300]}"); break
            await asyncio.sleep(1.0)
    await Tortoise.close_connections()

asyncio.run(main(sys.argv[1:]))
