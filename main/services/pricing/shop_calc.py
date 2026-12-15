"""자사몰 판매가 계산 (2026-11-27 사용자, Manager2 전달) — 가격 책정 › 자사몰 판매 화면. 계산 · 표시만 (저장 안 함).

- 자사몰은 기본 단위로만 판매 (조사 옵션 1개 = 1단위, 묶음 없음).
- 상품가 = max(원가 × 1.1, 원가 + 2,000원) ÷ (1 − 0.0352), 100원 단위 올림 (원가 = 옵션 price_cny × 현재 환율)
  → 결제수수료 3.52% 를 뺀 뒤에도 원가의 10% 와 순이익 2,000원 중 큰 쪽이 남는 값 (2026-12-07 하한 추가).
  → 여기에 카드 결제 환차 보정 × CARD_FX_BUFFER(1.015, core/pricing_config.py) 를 얹고 다시 100원 올림 (2026-12-11 사용자 지시).
- 운임은 여기서 안 셈 (주문 확정 때 장바구니 전체로 jiyun_estimate.estimate). 대신 옵션 1개 상자의 무게 · 크기 · 부피무게만 —
  실측(option_measure, 합포장 제외 · units 1) 우선, 없으면 jiyun_estimate.estimate_option 예측.
- 원가는 지금 price_cny (마지막 매입가 연동은 나중).

미국(아마존) 상품 (2026-12-13 사용자): 제품 구매 국가 source_country = 'US' 이고 옵션에 price_usd 가 있으면
  원가 = (price_usd + ship_usd) × 달러 환율 × CARD_FX_BUFFER (관부가세 0 · 집운 운임 계산 안 함 — 아마존 한국행 배송비가 원가에 들어 있다).
  판매가는 위와 같은 규칙: 상품가 = max(원가 × 1.1, 원가 + 2,000원) ÷ (1 − 0.0352), 100원 올림. 카드 환차 보정은 원가에 한 번만 (판매가에 또 곱하지 않는다).
  자사몰 배송비: 집운 운임은 0 (freight = 0, 정가 = 상품가, 할인점수 없음) — 장바구니 운임(POST /shop-pricing/freight)도 이 옵션은 0 으로 센다.
  SHOP 의 일반 배송비(3,000원 · 3만 원 이상 무료)는 SHOP-BE 규칙이라 여기서 안 건드린다."""

import math
from decimal import Decimal

from tortoise import Tortoise

from core.pricing_config import CARD_FX_BUFFER, apply_card_fx_buffer
from services.order.measure_service import measure_averages
from services.pricing import jiyun_estimate
from services.pricing.exchange_rate_service import ExchangeRateService

MARKUP = Decimal("1.1")          # 원가의 10% 남김
PAY_FEE = Decimal("0.0352")      # 결제수수료 3.2% + VAT
ROUND_TO = 100
DIVISOR = 6000                   # 부피무게 = 가로×세로×높이(cm) ÷ 6000 (kg)


def burden_score(ctx, option_id: int) -> int:
    """운임부담점수 (×10 정수) — 옵션 1개 계산 무게(실제 · 부피 중 큰 값) 100g 당 1, 올림. 화면엔 ÷10 (2026-11-27)."""
    e = jiyun_estimate.estimate_option(ctx, option_id)
    g = max(e.get("actual_g") or 0, e.get("dim_g") or 0)
    return max(1, math.ceil(g / 100)) if g else 1


def single_freight_krw(ctx, option_id: int, fx) -> int:
    """이 상품 1개만 보낼 때 집운 운임(원) — 장바구니 배송비와 같은 계산(상자별 원 반올림 합 → 100원 올림)."""
    p = jiyun_estimate.pack(ctx, [(option_id, 1)])
    krw = sum(round(b["fee_cny"] * float(fx)) for b in p["boxes"])
    return int(math.ceil(krw / ROUND_TO) * ROUND_TO)


def discount_score(freight: int, score, list_price: int, fx) -> Decimal:
    """다건구매 할인점수 0~10 = (1개 운임 − 점당 운임 × 운임부담점수) ÷ 정가 × 10, 소수 한 자리 (2026-12-01)."""
    per_point = math.ceil(4 * float(fx) / ROUND_TO) * ROUND_TO
    save = max(0, freight - per_point * float(score or 0))
    v = min(10.0, save / list_price * 10) if list_price else 0
    return Decimal(str(round(v, 1)))


def list_price(ctx, option_id: int, price: int, fx) -> int:
    """정가(무료배송가) = 100원 올림(상품가 + 1개 집운 운임) (2026-12-01)."""
    return int(math.ceil((price + single_freight_krw(ctx, option_id, fx)) / ROUND_TO) * ROUND_TO)


MIN_PROFIT = Decimal("2000")      # 결제수수료 뺀 순이익 하한 (2026-12-07 사용자: "자사몰은 다 올리면 됨" → 원가 10%가 2,000원보다 작으면 2,000원 이상)


def is_us_option(source_country, price_usd) -> bool:
    """미국 상품 옵션 = 구매 국가 US + 달러 상품가가 있음. 이때만 달러 원가로 계산한다 (그 밖은 위안 그대로)."""
    return source_country == "US" and price_usd is not None and Decimal(str(price_usd)) > 0


def usd_cost_krw(price_usd, ship_usd, usd_fx: Decimal, set_qty=None, item_ship=None) -> Decimal:
    """미국 상품 원가(원) = 세트 원가 $ × 달러 환율 × 카드 환차 보정 (관부가세 0, 소수 그대로).
    세트 원가 $ = N × (개당 $ + 개당 운임) + 주문당 기본료 — services/pricing/us_set.py (아마존 운임 실측 규칙, 2026-12-15). 호출 전 us_set.rule() 로 규칙을 읽는다."""
    from services.pricing.us_set import set_cost_usd
    return set_cost_usd(price_usd, ship_usd, set_qty, item=item_ship) * usd_fx * CARD_FX_BUFFER


def shop_price_us(cost_krw: Decimal) -> int:
    """미국 상품 자사몰 상품가 — 원가 10% 와 순이익 2,000원 중 큰 쪽이 수수료 뒤에도 남는 값, 100원 올림.
    카드 환차 보정은 원가(usd_cost_krw)에 이미 곱했으므로 여기서 또 곱하지 않는다."""
    target = max(cost_krw * MARKUP, cost_krw + MIN_PROFIT)
    return int(math.ceil(target / (1 - PAY_FEE) / ROUND_TO) * ROUND_TO)


def shop_price(cost_krw: Decimal) -> int:
    """원가 10% 와 순이익 2,000원 중 큰 쪽이 수수료(3.52%) 뒤에도 남는 값, 100원 올림, 거기에 카드 환차 보정 ×1.015 후 다시 100원 올림 (2026-12-11).
    보정은 100원 올림한 값에 곱한다 → 12-11 일괄 인상(현재 자사몰가 × 1.015, 100원 올림)과 같은 결과."""
    target = max(cost_krw * MARKUP, cost_krw + MIN_PROFIT)
    base = int(math.ceil(target / (1 - PAY_FEE) / ROUND_TO) * ROUND_TO)
    return apply_card_fx_buffer(base, ROUND_TO)


async def calc() -> dict:
    fx = await ExchangeRateService.current_rate()
    usd_fx = await ExchangeRateService.current_usd()
    from services.pricing.us_set import rule as us_rule
    await us_rule()     # 아마존 운임 규칙 (기본료)
    conn = Tortoise.get_connection("default")
    rows = await conn.execute_query_dict(
        """select p.id product_id, p.code, coalesce(p.title_ko, p.title_cn) title, p.photo_url, p.category,
                  p.source_country, o.price_usd, o.ship_usd, o.set_qty, o.item_ship_usd,
                  o.id option_id, o.option1, o.option2, o.price_cny, o.sort,
                  exists (select 1 from market_listing ml where ml.product_id = p.id and ml.deleted_at is null) on_sale
           from product p join product_option o on o.product_id = p.id and o.deleted_at is null
           where p.deleted_at is null
             and ((o.price_cny is not null and o.price_cny > 0)
                  or (p.source_country = 'US' and o.price_usd is not null and o.price_usd > 0))
           order by p.id desc, o.sort, o.id""")
    ids = [r["option_id"] for r in rows]
    meas = await measure_averages(ids)
    # 열린 매입가 차이 이슈 (이슈 리포트, 2026-11-27) — 옵션별 최신
    from services.ops.issues import open_by_option
    issues = await open_by_option()
    saved = {r["option_id"]: r for r in await conn.execute_query_dict("select option_id, price, freight, list_price, discount_score from shop_sale_price")}
    # 최근 실구매로 바뀐 매입가 (11-27 백필 기록) — 옵션별 마지막 갱신
    last = {r["option_id"]: r for r in await conn.execute_query_dict(
        """select distinct on (option_id) option_id, old_cny, new_cny, created_at, applied from option_cost_log
           where applied or reason like '실구매가가 더 쌈%' order by option_id, id desc""")}
    ctx = await jiyun_estimate.load_context()
    items = []
    for r in rows:
        us = is_us_option(r["source_country"], r["price_usd"])
        cny = Decimal(str(r["price_cny"] or 0))
        if us:   # 미국 상품 — 달러 원가, 집운 계산 없음 (모듈 설명)
            cost_exact = usd_cost_krw(r["price_usd"], r["ship_usd"], usd_fx, r["set_qty"], r["item_ship_usd"])
            cost = cost_exact.quantize(Decimal("1"))
            price = shop_price_us(cost_exact)
        else:
            cost = (cny * fx).quantize(Decimal("1"))
            price = shop_price(cny * fx)
        fee = (Decimal(price) * PAY_FEE).quantize(Decimal("1"))
        m = meas.get((r["option_id"], 1))
        if us:
            size = {"source": "none", "count": 0, "weight_g": None, "dims_cm": None, "dim_g": None,
                    "note": "미국 상품 · 집운 계산 안 함 (한국행 배송비가 원가에 포함)"}
        elif m:
            dims = [m["length_cm"], m["width_cm"], m["height_cm"]] if m["length_cm"] else None
            dim_g = round(dims[0] * dims[1] * dims[2] * 1000 / DIVISOR) if dims else None
            size = {"source": "measured", "count": m["count"], "weight_g": round(m["weight_kg"] * 1000),
                    "dims_cm": dims, "dim_g": dim_g, "note": f"실측 {m['count']}건"}
        else:
            e = jiyun_estimate.estimate_option(ctx, r["option_id"])
            src = "measured" if e["source"] == "measured" else "predicted"
            size = {"source": src, "count": 0, "weight_g": round(e["actual_g"]) if e.get("actual_g") else None,
                    "dims_cm": None, "dim_g": round(e["dim_g"]) if e.get("dim_g") else None, "note": e.get("note")}
        items.append({
            "product_id": r["product_id"], "code": r["code"], "title": r["title"], "photo_url": r["photo_url"],
            "category": r["category"], "on_sale": r["on_sale"], "option_id": r["option_id"],
            "option": " / ".join(x for x in (r["option1"], r["option2"]) if x),
            "cost_cny": f"{cny:.2f}", "cost_krw": int(cost), "price": price, "pay_fee": int(fee),
            "profit": int(price - fee - cost), **{"size": size},
            # 구매 통화 — CNY(위안, 기본) · USD(미국 상품, 달러 원가 칸 포함) (2026-12-13)
            "currency": "USD" if us else "CNY",
            "price_usd": f"{Decimal(str(r['price_usd'])):.2f}" if us else None,
            "ship_usd": f"{Decimal(str(r['ship_usd'] or 0)):.2f}" if us else None,
            "cost_issue": issues.get(r["option_id"]),
            # 정가(무료배송가) · 1개 운임 — 저장된 값(매일 환율 뒤 apply) (2026-12-01). 미국 상품은 운임 0 · 정가 = 상품가
            "freight": 0 if us else (saved.get(r["option_id"]) or {}).get("freight"),
            "list_price": price if us else (saved.get(r["option_id"]) or {}).get("list_price"),
            "discount_score": None if us else float((saved.get(r["option_id"]) or {}).get("discount_score") or 0) or None,
            "last_buy": ({"old_cny": f"{last[r['option_id']]['old_cny']:.2f}" if last[r['option_id']]['old_cny'] is not None else None,
                          "new_cny": f"{last[r['option_id']]['new_cny']:.2f}",
                          "at": last[r['option_id']]['created_at'].isoformat(),
                          "cheaper": not last[r['option_id']]['applied']} if r["option_id"] in last else None),
        })
    return {"fx": f"{fx:.2f}", "usd_fx": f"{usd_fx:.2f}",
            "rule": {"markup": "1.1", "pay_fee_pct": "3.52", "round_to": ROUND_TO, "divisor": DIVISOR,
                     "card_fx_buffer": str(CARD_FX_BUFFER)}, "items": items, "total": len(items)}


async def apply() -> dict:
    """자사몰 판매가 저장 (2026-11-27 사용자: "전부 한번에" — 배송비 별도 전환). shop_sale_price 를 다시 채운다.
    대상 = 지금 자사몰 · 네이버 가격 책정에 들어 있는 옵션(묶음이었던 옵션도 기본 단위 1개로) 중 원가가 있는 것.
    매일 환율 받은 뒤 다시 돈다 (exchange_rate_service.fx_auto_loop). 바뀐 개수 · 빠진 개수를 돌려준다."""
    from models.product.pricing import ShopSalePrice
    fx = await ExchangeRateService.current_rate()
    usd_fx = await ExchangeRateService.current_usd()
    from services.pricing.us_set import rule as us_rule
    await us_rule()     # 아마존 운임 규칙 (기본료)
    conn = Tortoise.get_connection("default")
    rows = await conn.execute_query_dict(
        """select distinct o.id option_id, o.product_id, o.price_cny
           from public.product_pricing pp
           join public.option_price x on x.pricing_id = pp.id
           join public.product_option o on o.id = x.option_id and o.deleted_at is null
           join public.product p on p.id = o.product_id and p.deleted_at is null
           where pp.platform in ('shop', 'naver') and o.price_cny is not null and o.price_cny > 0""")
    # 미국(아마존) 상품 (2026-12-13) — 위안 가격 책정(product_pricing)을 거치지 않고 달러 원가가 있는 옵션을 바로 채운다
    us_rows = await conn.execute_query_dict(
        """select o.id option_id, o.product_id, o.price_usd, o.ship_usd, o.set_qty, o.item_ship_usd
           from public.product_option o join public.product p on p.id = o.product_id and p.deleted_at is null
           where o.deleted_at is null and p.source_country = 'US' and o.price_usd is not null and o.price_usd > 0""")
    us_ids = {r["option_id"] for r in us_rows}
    from services.pricing.us_set import rule as us_rule, set_cost_usd
    await us_rule()
    rows = [r for r in rows if r["option_id"] not in us_ids]
    old = {r.option_id: r for r in await ShopSalePrice.all()}
    ctx = await jiyun_estimate.load_context()
    keep, changed, added = set(), 0, 0
    for r in us_rows:
        cost_exact = usd_cost_krw(r["price_usd"], r["ship_usd"], usd_fx, r["set_qty"], r["item_ship_usd"])
        price = shop_price_us(cost_exact)
        cost_usd = set_cost_usd(r["price_usd"], r["ship_usd"], r["set_qty"], item=r["item_ship_usd"])
        keep.add(r["option_id"])
        cur = old.get(r["option_id"])
        vals = dict(product_id=r["product_id"], price=price, cost_cny=Decimal("0"), fx=usd_fx, score=None,
                    list_price=price, freight=0, discount_score=None, cost_usd=cost_usd)
        if cur is None:
            await ShopSalePrice.create(option_id=r["option_id"], **vals)
            added += 1
        elif any(getattr(cur, k) != v for k, v in vals.items() if k != "fx"):
            for k, v in vals.items():
                setattr(cur, k, v)
            await cur.save()
            changed += 1
        elif cur.fx != usd_fx.quantize(Decimal("0.01")):
            cur.fx = usd_fx
            await cur.save()
    for r in rows:
        cny = Decimal(str(r["price_cny"]))
        price = shop_price(cny * fx)
        keep.add(r["option_id"])
        cur = old.get(r["option_id"])
        sc = Decimal(burden_score(ctx, r["option_id"])) / 10
        fr = single_freight_krw(ctx, r["option_id"], fx)
        lp = int(math.ceil((price + fr) / ROUND_TO) * ROUND_TO)
        ds = discount_score(fr, sc, lp, fx)
        if cur is None:
            await ShopSalePrice.create(option_id=r["option_id"], product_id=r["product_id"], price=price,
                                       cost_cny=cny, fx=fx, score=sc, list_price=lp, freight=fr, discount_score=ds)
            added += 1
        elif (cur.price != price or cur.cost_cny != cny or cur.product_id != r["product_id"] or cur.score != sc
              or cur.list_price != lp or cur.freight != fr or cur.discount_score != ds):
            cur.price, cur.cost_cny, cur.fx, cur.product_id, cur.score, cur.list_price, cur.freight, cur.discount_score = price, cny, fx, r["product_id"], sc, lp, fr, ds
            await cur.save()
            changed += 1
    gone = [i for i in old if i not in keep]
    if gone:
        await ShopSalePrice.filter(option_id__in=gone).delete()
    return {"fx": f"{fx:.2f}", "usd_fx": f"{usd_fx:.2f}", "us_options": len(us_rows),
            "total": len(keep), "added": added, "changed": changed, "removed": len(gone)}
