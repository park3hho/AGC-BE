"""[낱개] 복사본 상품 정리 (2026-12-18 사용자 "몰라 지워"): 쿠팡·네이버·11번가 판매중지 후 삭제.  python scripts/market/nakgae_down.py [--apply] [pid ...]"""
import asyncio, json, sys, datetime
sys.path.insert(0,"/app"); sys.path.insert(0,"/app/scripts/market")
from tortoise import Tortoise
from database import TORTOISE_ORM
from price_bump import capi, napi, SP, VI
from services.order import elevenst_client as ec
APPLY="--apply" in sys.argv
LOG="/private/market/w/nakgae_down_log.jsonl"
def log(o):
    o["at"]=datetime.datetime.now().isoformat(timespec="seconds")
    open(LOG,"a").write(json.dumps(o,ensure_ascii=False)+"\n"); print(json.dumps(o,ensure_ascii=False)[:260])
async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    c=Tortoise.get_connection("default")
    ids=[int(a) for a in sys.argv[1:] if a.isdigit()] or json.load(open("/private/market/w/dup_nakgae_targets.json"))
    for pid in ids:
        t=(await c.execute_query_dict("select title_ko from product where id=$1",[pid]))[0]["title_ko"]
        assert t.startswith("[낱개]"), pid
        rows=await c.execute_query_dict("select id, platform, market_product_id from market_listing where product_id=$1 and deleted_at is null and platform in ('coupang','naver','11st')",[pid])
        for r in rows:
            no=r["market_product_id"]; pf=r["platform"]
            if not no or not no.isdigit(): continue
            res={}
            try:
                if pf=="coupang":
                    j=await capi("GET",f"{SP}/{no}"); d=j.get("data",j) or {}
                    vids=[it.get("vendorItemId") for it in d.get("items",[])]
                    res["status"]=d.get("statusName")
                    if APPLY:
                        for v in vids:
                            await capi("PUT",f"{VI}/{v}/sales/stop")
                        dj=await capi("DELETE",f"{SP}/{no}"); res["del"]=str(dj)[:150]
                elif pf=="naver":
                    st,j=await napi("POST","/v1/products/search",{"searchKeywordType":"CHANNEL_PRODUCT_NO","channelProductNos":[int(no)],"page":1,"size":10})
                    cs=(j.get("contents") or [{}])[0]; o=cs.get("originProductNo"); res["get"]=st; res["origin"]=o; res["nm"]=(cs.get("channelProducts") or [{}])[0].get("statusType")
                    if APPLY and o:
                        st2,j2=await napi("PUT",f"/v1/products/origin-products/{o}/change-status",{"statusType":"SUSPENSION"}); res["susp"]=st2
                        st3,j3=await napi("DELETE",f"/v2/products/origin-products/{o}"); res["del"]=[st3,str(j3)[:120]]
                elif pf=="11st":
                    if APPLY:
                        root=await ec._call("PUT",f"/prodstatservice/stat/stopdisplay/{no}"); res["stop"]=str(ec._result(root))
            except Exception as e:
                res["err"]=str(e)[:200]
            log({"pid":pid,"platform":pf,"no":no,"apply":APPLY,**res})
asyncio.run(main())


