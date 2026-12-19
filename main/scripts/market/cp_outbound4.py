import asyncio, sys, json, time
sys.path.insert(0,"/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _coupang_call
from services.product import listing_service as ls
LOG="/private/market/w/cp_outbound4_log.jsonl"
async def main():
    await Tortoise.init(config=TORTOISE_ORM)
    c=Tortoise.get_connection("default")
    rows=await c.execute_query_dict("select ml.market_product_id spid from market_listing ml join product p on p.id=ml.product_id where ml.platform='coupang' and ml.deleted_at is null and p.deleted_at is null and p.source_country='CN' order by ml.id")
    f=open(LOG,"a",encoding="utf-8"); ok=skip=err=0
    for r in rows:
        spid=r["spid"]
        try:
            d=ls._ok(await ls._coupang_get(f"{ls.COUPANG_PRODUCTS_PATH}/{spid}","")).get("data") or {}
            old=[i.get("outboundShippingTimeDay") for i in d.get("items",[])]
            if d.get("statusName")!="승인완료" or not old or all(o==4 for o in old):
                skip+=1; f.write(json.dumps({"spid":spid,"skip":d.get("statusName"),"old":old})+"\n"); f.flush(); continue
            for i in d["items"]: i["outboundShippingTimeDay"]=4
            d["requested"]=True
            res=await _coupang_call("PUT", ls.COUPANG_PRODUCTS_PATH, "", d)
            good = res.get("code")=="SUCCESS"
            ok+=good; err+=(not good)
            f.write(json.dumps({"spid":spid,"old":old,"code":res.get("code"),"msg":str(res.get("message"))[:100]})+"\n"); f.flush()
        except Exception as e:
            err+=1; f.write(json.dumps({"spid":spid,"err":str(e)[:150]})+"\n"); f.flush()
        await asyncio.sleep(0.4)
    f.write(json.dumps({"done":True,"ok":ok,"skip":skip,"err":err,"total":len(rows)})+"\n"); f.close()
asyncio.run(main())
