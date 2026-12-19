import asyncio, json, sys, time
sys.path.insert(0,"/app")
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _coupang_get, _naver_auth, http
FEE={"coupang":0.1166,"naver":0.0663}
async def main():
    await Tortoise.init(config=TORTOISE_ORM); c=Tortoise.get_connection("default")
    rows=await c.execute_query_dict("""
    select l.platform pf, l.product_id pid, l.market_product_id mid, l.id lid, l.title, (i->>'option_id')::int oid, coalesce((i->>'bundle_qty')::int,1) bq, (i->>'sale_price')::int sp, o.price_cny cny, o.option1
    from market_listing l, jsonb_array_elements(l.items::jsonb) i join product_option o on o.id=(i->>'option_id')::int
    where l.deleted_at is null and ((l.platform='coupang' and l.status in ('승인완료','판매중')) or (l.platform='naver' and l.status='판매중')) and i->>'sale_price' is not null""")
    by={}
    for r in rows:
        cost=float(r["cny"] or 0)*r["bq"]*201.7
        r["profit0"]=r["sp"]*(1-FEE[r["pf"]])-cost-9900
        by.setdefault((r["pf"],r["mid"]),[]).append(r)
    targets=[k for k,v in by.items() if any(x["profit0"]<0 for x in v)]
    print("listings",len(by),"targets",len(targets),flush=True)
    tok=await _naver_auth()
    ship={}
    for n,(pf,mid) in enumerate(targets):
        try:
            if pf=="coupang":
                d=(await _coupang_get(f"/v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{mid}",""))["data"]
                ship[(pf,mid)]=(d.get("deliveryChargeType"), d.get("deliveryCharge") or 0, d.get("freeShipOverAmount") or 0)
                await asyncio.sleep(0.15)
            else:
                d=await http("GET",f"https://api.commerce.naver.com/external/v2/products/channel-products/{mid}",{"Authorization":f"Bearer {tok}"})
                di=d["originProduct"]["deliveryInfo"]; df=di.get("deliveryFee") or {}
                ship[(pf,mid)]=(df.get("deliveryFeeType"), df.get("baseFee") or 0, (df.get("freeConditionalAmount") or 0))
                await asyncio.sleep(0.25)
        except Exception as e:
            ship[(pf,mid)]=("ERR:"+str(e)[:60],0,0)
    out=[]
    for k in targets:
        t,fee,free=ship[k]
        for x in by[k]:
            x["stype"],x["sfee"]=t,fee
            custship = fee if (t in ("PAID","CONDITIONAL_FREE","CHARGE") or str(t).startswith("NOT_FREE") or t=="CONDITIONAL_FREE") else 0
            x["profit"]=round(x["profit0"]+custship)
            out.append(x)
    json.dump([{k:(float(v) if hasattr(v,'as_tuple') else v) for k,v in x.items()} for x in out],open("/tmp/aud.json","w"),ensure_ascii=False)
    from collections import Counter
    print(Counter((k[0],v[0],v[1]) for k,v in ship.items()).most_common(12))
    real=[x for x in out if x["profit"]<0]
    print("still loss items",len(real),"listings",len({(x['pf'],x['mid']) for x in real}),"products",len({x['pid'] for x in real}))
asyncio.run(main())
