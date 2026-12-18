"""판매처 등록 준비 상태 — 요건표(core/listing_requirement_config)로 제품 × 판매처 상태를 계산한다 (2026-12-18).

화면(데이터베이스)과 등록 스크립트가 같은 계산을 쓴다:
  facts(product_ids)            제품마다 판정에 쓰는 사실 (DB 를 묶어서 한 번씩만 읽는다)
  evaluate(channel_key, fact)   판매처 한 칸의 상태 · 사유
  check(product_id, channel)    등록 스크립트용 — 올려도 되는지와 막는 사유
자료가 빠진 것(상세 미승인 · 판매가 없음 …)은 여기서 계산하고, 계산으로 알 수 없는 것
(카테고리 매핑 · 이미지 크기 등 스크립트 판정)은 listing_block 에 적힌 것을 그대로 붙인다."""
import json

from tortoise import Tortoise

from core.listing_requirement_config import (
    CHANNELS,
    CHECKS,
    EXCLUDED_PRODUCTS,
    LIVE_STATUSES,
    NOTICE_EMPTY,
    NOTICE_LABELS,
    PENDING_STATUSES,
    REJECTED_STATUSES,
    REQUIREMENTS,
    STOPPED_STATUSES,
)

CHANNEL_KEYS = tuple(c["key"] for c in CHANNELS)
_PLATFORMS = {c["key"]: c["platforms"] for c in CHANNELS}
_BANDS = [r["price_band"] for r in REQUIREMENTS.values() if r.get("price_band")]


def _conn():
    return Tortoise.get_connection("default")


async def _rows(sql: str, params: list | None = None) -> list[dict]:
    return await _conn().execute_query_dict(sql, params or [])


def _pf(v) -> str:
    return getattr(v, "value", v)


async def facts(product_ids: list[int] | None = None) -> dict[int, dict]:
    """{제품 id: 사실} — 삭제 안 된 제품 전체 또는 고른 제품만."""
    where, args = "", []
    if product_ids is not None:
        where, args = " and p.id = any($1)", [list(product_ids)]
    pid_in = " and product_id = any($1)" if product_ids is not None else ""

    out: dict[int, dict] = {}
    for r in await _rows(
        f"""select p.id, p.code, p.title_ko, p.title_cn, p.photo_url, p.source_country, p.source_platform,
                   p.shop_hidden, p.brand_id, p.created_at
            from product p where p.deleted_at is null{where} order by p.id desc""", args):
        out[r["id"]] = {
            **r, "options": 0, "priced": 0, "barcodes": 0, "costed": 0, "measured": 0, "price_range": None,
            "cost_diff_pct": None, "last_cost_at": None, "links": [], "detail_status": None, "notice_missing": list(NOTICE_LABELS),
            "brand_text": None, "exports": set(), "prices": {}, "listings": {}, "coupang_sold": False, "blocks": {},
            "shop_price": False, "detail_marks": False,
        }
    if not out:
        return out

    for r in await _rows(
        f"""select o.product_id, count(*) n,
                   count(*) filter (where coalesce(o.barcode, '') <> '') barcodes,
                   count(*) filter (where o.price_cny > 0 or o.price_usd is not null) priced,
                   min(nullif(o.price_cny, 0)) min_cny, max(nullif(o.price_cny, 0)) max_cny,
                   min(o.price_usd) min_usd, max(o.price_usd) max_usd,
                   count(o.last_cost) costed, max(o.last_cost_at) last_cost_at,
                   max(case when o.last_cost is not null and o.last_cost_currency = 'CNY' and o.price_cny > 0
                            then abs(o.last_cost - o.price_cny) / o.price_cny end) diff_abs,
                   count(*) filter (where exists (
                       select 1 from option_measure m where m.option_id = o.id and m.deleted_at is null)) measured
            from product_option o where o.deleted_at is null{pid_in} group by 1""", args):
        f = out.get(r["product_id"])
        if not f:
            continue
        f.update(options=r["n"], priced=r["priced"], barcodes=r["barcodes"], costed=r["costed"], measured=r["measured"],
                 last_cost_at=r["last_cost_at"])
        if r["min_usd"] is not None:
            f["price_range"] = {"currency": "USD", "min": float(r["min_usd"]), "max": float(r["max_usd"])}
        elif r["min_cny"] is not None:
            f["price_range"] = {"currency": "CNY", "min": float(r["min_cny"]), "max": float(r["max_cny"])}
        if r["diff_abs"] is not None:
            f["cost_diff_pct"] = round(float(r["diff_abs"]) * 100)

    for r in await _rows(
        f"""select id, product_id, code, priority, taobao_url url, source_platform, shop_name, survey_date
            from price_survey where deleted_at is null{pid_in}
            order by product_id, priority, survey_date desc, id desc""", args):
        f = out.get(r["product_id"])
        if f:
            f["links"].append({
                "survey_id": r["id"], "code": r["code"], "priority": r["priority"], "url": r["url"],
                "platform": r["source_platform"] or f["source_platform"], "shop": r["shop_name"],
                "date": r["survey_date"].isoformat() if r["survey_date"] else None,
            })

    for r in await _rows(
        f"""select d.product_id, d.status, (d.content::text like '%[[%') marks,
                   (select jsonb_object_agg(x->>'label', coalesce(x->>'value', ''))
                      from jsonb_array_elements(case when jsonb_typeof(d.content->'info'->'rows') = 'array'
                                                     then d.content->'info'->'rows' else '[]'::jsonb end) x
                     where x->>'label' is not null) info
            from detail_page d where true{pid_in.replace('product_id', 'd.product_id')}""", args):
        f = out.get(r["product_id"])
        if not f:
            continue
        info = r["info"] or {}
        if isinstance(info, str):
            info = json.loads(info)
        f["detail_status"] = r["status"]
        f["detail_marks"] = bool(r["marks"])
        f["notice_missing"] = [k for k in NOTICE_LABELS if (info.get(k) or "").strip() in NOTICE_EMPTY]
        f["brand_text"] = (info.get("브랜드 · 제조사") or "").strip() or None

    for r in await _rows(
        f"""select distinct d.product_id, e.platform from detail_page_export e join detail_page d on d.id = e.page_id
            where true{pid_in.replace('product_id', 'd.product_id')}""", args):
        if r["product_id"] in out:
            out[r["product_id"]]["exports"].add(_pf(r["platform"]))

    lo, hi = _BANDS[0] if _BANDS else (0, 0)
    band_args = [lo, hi] + args
    band_in = pid_in.replace("$1", "$3").replace("product_id", "pp.product_id")
    for r in await _rows(
        f"""select pp.product_id, pp.platform,
                   count(*) filter (where op.sale_price is not null) n,
                   min(op.sale_price) filter (where op.bundle_qty = 1) min1,
                   max(op.sale_price) filter (where op.bundle_qty = 1) max1,
                   count(*) filter (where op.bundle_qty = 1 and op.sale_price between $1 and $2) in_band
            from product_pricing pp join option_price op on op.pricing_id = pp.id
            join product_option o on o.id = op.option_id and o.deleted_at is null
            where true{band_in} group by 1, 2""", band_args):
        if r["product_id"] in out and r["n"]:
            out[r["product_id"]]["prices"][_pf(r["platform"])] = {"n": r["n"], "min": r["min1"], "max": r["max1"], "in_band": r["in_band"]}

    for r in await _rows(f"select distinct product_id from shop_sale_price where price is not null{pid_in}", args):
        if r["product_id"] in out:
            out[r["product_id"]]["shop_price"] = True

    for r in await _rows(
        f"""select id, product_id, platform, market_product_id, status, url, listed_at, source, title, memo
            from market_listing where deleted_at is null{pid_in} order by id""", args):
        f = out.get(r["product_id"])
        if f:
            f["listings"].setdefault(_pf(r["platform"]), []).append({
                "id": r["id"], "no": r["market_product_id"], "status": r["status"], "url": r["url"], "title": r["title"],
                "listed_at": r["listed_at"].isoformat() if r["listed_at"] else None, "source": r["source"], "memo": r["memo"],
            })

    for r in await _rows(
        f"""select distinct l.product_id from market_listing l
            join market_order o on o.market = 'coupang' and o.market_product_id = l.market_product_id
                 and not o.is_test and o.stage <> 'cancelled'
            where l.platform = 'coupang' and l.deleted_at is null{pid_in.replace('product_id', 'l.product_id')}""", args):
        if r["product_id"] in out:
            out[r["product_id"]]["coupang_sold"] = True

    for r in await _rows(
        f"select product_id, platform, reason, count(*) n from listing_block where true{pid_in} group by 1, 2, 3", args):
        f = out.get(r["product_id"])
        if f:
            f["blocks"].setdefault(r["platform"], []).append({"reason": r["reason"], "n": r["n"]})

    brands = {r["id"]: r for r in await _rows(
        """select id, name_ko, name_zh, name_en, tm_office, tm_app_no, tm_reg_no, tm_status, tm_source_url,
                  coupang_status, origin from brand_registry where deleted_at is null""")}
    for f in out.values():
        f["brand"] = brands.get(f["brand_id"])
    return out


def _listing_state(rows: list[dict]) -> tuple[str, dict]:
    """올린 상품들의 마켓 상태 → 칸 상태. 하나라도 팔리면 판매중, 아니면 대기 → 반려 → 중지 순."""
    counts: dict[str, int] = {}
    for r in rows:
        s = r["status"]
        g = ("selling" if not s or s in LIVE_STATUSES else "pending" if s in PENDING_STATUSES
             else "rejected" if s in REJECTED_STATUSES else "stopped" if s in STOPPED_STATUSES else "selling")
        counts[g] = counts.get(g, 0) + 1
    for g in ("selling", "pending", "rejected", "stopped"):
        if counts.get(g):
            return g, counts
    return "selling", counts


def evaluate(channel_key: str, f: dict) -> dict:
    """판매처 한 칸 — {state, reasons[], notes[], listed, counts}.
    state: selling · pending · rejected · stopped (올라가 있음) / ready (올릴 수 있음) / blocked (막힘) / na (대상 아님)."""
    req = REQUIREMENTS[channel_key]
    rows = [r for pf in _PLATFORMS[channel_key] for r in f["listings"].get(pf, [])]
    reasons, notes = [], []
    price = f["prices"].get(req["price"]) if req["price"] != "shop" else ({"n": 1} if f["shop_price"] else None)
    have = {
        "title": bool((f["title_ko"] or "").strip()),
        "photo": bool(f["photo_url"]),
        "detail": f["detail_status"] == "approved",
        "export": bool(req["export"]) and req["export"] in f["exports"],
        "price": bool(price),
        "price_band": bool(price and price.get("min") is not None
                           and req.get("price_band", (0, 0))[0] <= price["min"] <= req.get("price_band", (0, 0))[1]),   # 기본 옵션 = 가장 싼 낱개 옵션
        "option_spread": bool(price and price.get("min") and (price.get("max") or 0) <= price["min"] * 2),   # 옵션 추가금 +100% 까지 (기본가 = 최저가라 -50% 는 늘 맞음)
        "coupang_listed": bool(f["listings"].get("coupang")),
        "coupang_sold": f["coupang_sold"],
        "st_listed": bool(f["listings"].get("11st")),
        "shop_hidden": not f["shop_hidden"],
        "market_listed": any(f["listings"].values()),
        "detail_marks": not f["detail_marks"],
    }
    extra = req.get("needs_by_country") or {}
    country = f["source_country"] or "CN"
    if channel_key != "shop" and f["id"] in EXCLUDED_PRODUCTS:
        reasons.append(EXCLUDED_PRODUCTS[f["id"]])
    for k in (*req["needs"], *extra.get(country, extra.get("*", ()))):
        if k in ("price_band", "option_spread") and not have["price"]:
            continue                      # 판매가가 없으면 '판매가 없음' 하나만
        if not have[k]:
            reasons.append(CHECKS[k])
    b = f.get("brand")
    if "brand_coupang" in req["soft"] and b and b["origin"] == "coupang" and b["coupang_status"] in ("신청중", "반려", "미신청"):
        notes.append(f"{CHECKS['brand_coupang']} ({b['coupang_status']})")
    blocked = [x["reason"] + (f" ×{x['n']}" if x["n"] > 1 else "")
               for pf in _PLATFORMS[channel_key] for x in f["blocks"].get(pf, [])]
    if rows:                              # 일부 옵션만 올라간 제품 — 빠진 옵션 사유는 알림으로
        notes += [f"일부 제외: {x}" for x in blocked]
    else:
        reasons += blocked

    if channel_key == "shop":             # 자사몰은 올리는 절차가 없다 — 요건이 맞으면 보이는 중
        state = "selling" if not reasons else ("stopped" if f["shop_hidden"] else "blocked")
        return {"state": state, "reasons": reasons, "notes": notes, "listed": 0, "counts": {}}
    if rows:
        state, counts = _listing_state(rows)
        return {"state": state, "reasons": reasons if state != "selling" else [], "notes": notes,
                "listed": len(rows), "counts": counts}
    if (f["source_country"] or "CN") not in req["countries"]:
        return {"state": "na", "reasons": [], "notes": [], "listed": 0, "counts": {}}
    return {"state": "blocked" if reasons else "ready", "reasons": reasons, "notes": notes, "listed": 0, "counts": {}}


async def check(product_id: int, channel_key: str) -> dict:
    """등록 스크립트용 — {ok, state, reasons}. ok = 지금 새로 올려도 되는 상태(ready)."""
    f = (await facts([product_id])).get(product_id)
    if not f:
        return {"ok": False, "state": "blocked", "reasons": ["제품 없음"]}
    r = evaluate(channel_key, f)
    return {"ok": r["state"] == "ready", "state": r["state"], "reasons": r["reasons"]}
