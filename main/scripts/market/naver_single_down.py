"""네이버 낱개(1개) 옵션 상품 삭제 (2026-12-19 사용자 "낱개옵션 아예 삭제"): 판매중지 → origin 삭제 → market_listing 소프트 삭제. python naver_single_down.py [--apply]"""
import asyncio, json, sys, datetime
sys.path.insert(0,"/app"); sys.path.insert(0,"/app/scripts/market")
from tortoise import Tortoise
from database import TORTOISE_ORM
from price_bump import napi
APPLY="--apply" in sys.argv
LOG="/private/market/w/naver_single_down_log.jsonl"
PIDS=[482,490,491,492,493,494,496,498,499,500]   # 501 은 12개입이 기본 단위라 제외
def log(o):
    o["at"]=datetime.datetime.now().isoformat(timespec="seconds")
    open(LOG,"a").write(json.dumps(o,ensure_ascii=False)+"\n"); print(json.dumps(o,ensure_ascii=False)[:240])
async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    c=Tortoise.get_connection("default")
    rows=await c.execute_query_dict("select id, product_id, market_product_id, status, items from market_listing where platform='naver' and deleted_at is null and product_id = any(ARRAY["+",".join(map(str,PIDS))+"])")
    ordered={r["m"] for r in await c.execute_query_dict("select distinct market_product_id m from market_order where market='naver' and market_product_id is not null")}
    targets=[]
    for r in rows:
        items=r["items"] if isinstance(r["items"],list) else json.loads(r["items"] or "[]")
        if items and all((it.get("bundle_qty") or 1)==1 for it in items):
            targets.append(r)
    print("naver listings",len(rows),"single targets",len(targets), "status", {s:sum(1 for t in targets if t["status"]==s) for s in {t["status"] for t in targets}})
    skip=[t for t in targets if str(t["market_product_id"]) in ordered]
    print("with orders (skip)",[(t["product_id"],t["market_product_id"]) for t in skip])
    if not APPLY: return
    ok=0
    for t in targets:
        no=str(t["market_product_id"])
        if t in skip: continue
        res={"pid":t["product_id"],"listing":t["id"],"no":no}
        try:
            st,j=await napi("POST","/v1/products/search",{"searchKeywordType":"CHANNEL_PRODUCT_NO","channelProductNos":[int(no)],"page":1,"size":10})
            cs=(j.get("contents") or [{}])[0]; o=cs.get("originProductNo"); res["origin"]=o
            if not o: res["err"]="origin 못 찾음"
            else:
                if t["status"]!="판매중지":
                    st2,_=await napi("PUT",f"/v1/products/origin-products/{o}/change-status",{"statusType":"SUSPENSION"}); res["susp"]=st2
                st3,j3=await napi("DELETE",f"/v2/products/origin-products/{o}"); res["del"]=[st3,str(j3)[:100]]
                if st3 in (200,204) :
                    await c.execute_query("update market_listing set deleted_at=now(), updated_at=now() where id=$1",[t["id"]]); ok+=1
        except Exception as e:
            res["err"]=str(e)[:200]
        log(res)
    print("deleted",ok)
asyncio.run(main())
