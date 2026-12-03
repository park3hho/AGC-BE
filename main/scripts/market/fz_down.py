"""푸주(상품 626) 1봉 옵션 판매중지 (2026-12-03 사용자 "판매 중지하고 내려 2개를 기본으로 팔면됨")
  python scripts/market/fz_down.py snapshot|coupang|naver|verify [--apply]
되돌리기: 쿠팡 vendor-items/{id}/sales/resume, 네이버 origin-products/{no}/change-status {"statusType":"SALE"}"""
import asyncio, json, os, re, sys
sys.path.insert(0, "/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
sys.path.insert(0, "/app/scripts/market")
from price_bump import capi, napi, SP, VI
SNAP = "/private/market/w/fuzhu_1bong_before_20261203.json"
APPLY = "--apply" in sys.argv
CP_PID, NV_1BONG = "16483955585", "13906359092"

async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    cmd = sys.argv[1]
    if cmd == "snapshot":
        out = {}
        j = await capi("GET", f"{SP}/{CP_PID}"); d = j.get("data", j)
        out["coupang"] = {"sellerProductId": CP_PID, "name": d.get("sellerProductName"), "statusName": d.get("statusName"),
            "items": [{"vendorItemId": it.get("vendorItemId"), "itemName": it.get("itemName"), "salePrice": it.get("salePrice"), "saleStatus": it.get("saleStatus"), "maximumBuyCount": it.get("maximumBuyCount")} for it in d.get("items", [])]}
        for no in (NV_1BONG, "13906359093"):
            st, j = await napi("GET", f"/v2/products/channel-products/{no}")
            op = j.get("originProduct", {})
            out.setdefault("naver", {})[no] = {"http": st, "originProductNo": op.get("originProductNo"), "name": op.get("name"), "statusType": op.get("statusType"), "salePrice": op.get("salePrice"), "stock": op.get("stockQuantity")}
        os.makedirs(os.path.dirname(SNAP), exist_ok=True)
        if not os.path.exists(SNAP): json.dump(out, open(SNAP, "w"), ensure_ascii=False, indent=1)
        print(json.dumps(out, ensure_ascii=False, indent=1))
    elif cmd == "coupang":
        s = json.load(open(SNAP))["coupang"]
        for it in s["items"]:
            print("suspend", it["vendorItemId"], it["itemName"], it["saleStatus"])
            if APPLY:
                r = await capi("PUT", f"{VI}/{it['vendorItemId']}/sales/stop")
                print(json.dumps(r, ensure_ascii=False)[:300])
    elif cmd == "naver":
        s = json.load(open(SNAP))["naver"][NV_1BONG]
        no = s["originProductNo"]; print("suspend origin", no, s["name"], s["statusType"])
        if APPLY:
            st, j = await napi("PUT", f"/v1/products/origin-products/{no}/change-status", {"statusType": "SUSPENSION"})
            print(st, json.dumps(j, ensure_ascii=False)[:300])
    elif cmd == "verify":
        j = await capi("GET", f"{SP}/{CP_PID}"); d = j.get("data", j)
        print("coupang", d.get("statusName"), [(it.get("vendorItemId"), it.get("saleStatus")) for it in d.get("items", [])])
        for no in (NV_1BONG, "13906359093"):
            st, j = await napi("GET", f"/v2/products/channel-products/{no}")
            op = j.get("originProduct", {}); print("naver", no, st, op.get("statusType"), op.get("name"), op.get("salePrice"))
asyncio.run(main())
