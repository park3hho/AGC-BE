"""푸주 2봉(500g) 네이버 판매가 변경 (2026-12-03 사용자 "푸주만 수정하고 업로드까지") — 매입가 ¥23.74 기준 정책 계산 15,000원.
  python scripts/market/fz_price.py [--apply]
되돌리기: backups/fuzhu_price_before_20261203.json 의 salePrice 로 origin PUT (또는 option_price 3행 복원)"""
import asyncio, json, sys, os
sys.path.insert(0, "/app"); sys.path.insert(0, "/app/scripts/market")
from tortoise import Tortoise
from database import TORTOISE_ORM
from price_bump import napi

NO, CH, NEW = 13844479062, "13906359093", 15000
SNAP = "/private/market/w/fuzhu_price_before_20261203.json"
APPLY = "--apply" in sys.argv


def sig(op):
    return json.dumps({k: op.get(k) for k in ("name", "statusType", "stockQuantity", "images", "detailAttribute", "detailContent", "deliveryInfo", "leafCategoryId")}, sort_keys=True, ensure_ascii=False)


async def main():
    await Tortoise.init(config=TORTOISE_ORM); c = Tortoise.get_connection("default")
    st, j = await napi("GET", f"/v2/products/origin-products/{NO}")
    assert st == 200, st
    op = j["originProduct"]; print("현재", op.get("name"), op.get("statusType"), op.get("salePrice"), "재고", op.get("stockQuantity"))
    rows = await c.execute_query_dict("select op.id, op.sale_price, op.pricing_id from option_price op where op.option_id=1564 order by op.pricing_id")
    if not os.path.exists(SNAP):
        os.makedirs(os.path.dirname(SNAP), exist_ok=True)
        json.dump({"naver_origin": NO, "salePrice": op.get("salePrice"), "option_price": [{"id": r["id"], "sale_price": r["sale_price"], "pricing_id": r["pricing_id"]} for r in rows]}, open(SNAP, "w"), ensure_ascii=False, indent=1, default=str)
        print("스냅샷 저장", SNAP)
    if not APPLY:
        print("dry:", op.get("salePrice"), "->", NEW); return
    s0 = sig(op)
    op["salePrice"] = NEW
    body = {"originProduct": op}
    if j.get("smartstoreChannelProduct"):
        body["smartstoreChannelProduct"] = j["smartstoreChannelProduct"]
    st, j2 = await napi("PUT", f"/v2/products/origin-products/{NO}", body)
    print("PUT", st, json.dumps(j2, ensure_ascii=False)[:200])
    await asyncio.sleep(3)
    st, j3 = await napi("GET", f"/v2/products/origin-products/{NO}")
    op3 = j3["originProduct"]; print("변경 후", op3.get("salePrice"), op3.get("statusType"), "나머지 같음", sig(op3) == s0)
    st, j4 = await napi("GET", f"/v2/products/origin-products/13844479061")
    print("250g(판매중지) 상태", j4["originProduct"].get("statusType"))
    st, j5 = await napi("GET", f"/v2/products/channel-products/{CH}")
    print("채널상품 가격", j5["originProduct"].get("salePrice"))
    if op3.get("salePrice") == NEW:
        r = await c.execute_query("update option_price set sale_price=$1, updated_at=now() where option_id=1564 and pricing_id=1777", [NEW])
        print("AGC option_price(naver 1777) ->", NEW)

asyncio.run(main())