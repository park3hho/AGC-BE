"""데이터베이스 맞추기 (2026-12-18) — DB 밖에 있던 등록 기록을 DB 로 옮기고, 자동으로 채울 수 있는 칸을 채운다.

  sync_ledgers()        11번가 · G마켓·옥션 장부 파일 → market_listing (source=ledger) · 제외 사유 → listing_block
                        쿠팡 브랜드 · GTIN 거절 목록(cp_brand_blocked.txt) → listing_block (source=cp_brand)
  link_brands()         제품 ↔ 상표(brand_registry) 연결 — 이름이 그대로 맞는 것만
  rebuild_last_costs()  옵션별 최근 실매입가 — 구매 기록 전체에서 다시 계산
  fill_survey_links()   조사(매입 링크)의 매입처 · 판매자 빈 칸
장부 → DB 는 10분마다 도는 서버 자동 처리(services/ops/auto_loop)가 파일이 바뀌었을 때만 돌린다.
등록 스크립트가 DB 에 바로 적게 되면 sync_ledgers 는 지운다."""
import json
import logging
import os
import re
from datetime import datetime, timezone
from decimal import Decimal

from tortoise import Tortoise

from core.listing_requirement_config import (
    CP_BLOCKED,
    CP_DONE,
    ESM_PREP,
    ESM_PREPOPT,
    LEDGER_ESM,
    LEDGER_ST,
    LISTING_SOURCE_LEDGER,
)
from core.pricing_config import Platform
from models.product.listing import ListingBlock, MarketListing

logger = logging.getLogger(__name__)

ST_URL = "https://www.11st.co.kr/products/{no}"
GMARKET_URL = "https://item.gmarket.co.kr/Item?goodscode={no}"
ESM_NO_NUMBER = "sent:"          # G마켓 상품번호를 장부가 모를 때 market_product_id 앞머리 (진짜 번호 아님)
_MTIMES: dict[str, float] = {}   # 마지막으로 옮긴 장부 파일 수정 시각


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        return None


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _at(v) -> datetime | None:
    """장부의 시각 글(서버 현지 시각, 시간대 없음) → 시간대 있는 값."""
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v)).astimezone()
    except ValueError:
        return None


async def _product_ids() -> set[int]:
    rows = await Tortoise.get_connection("default").execute_query_dict("select id from product")
    return {r["id"] for r in rows}


async def _upsert(platform: str, no: str, values: dict, have: dict) -> str:
    """장부 한 줄 → market_listing. 사람이 지운 줄(deleted_at)은 다시 살리지 않는다. 돌려주는 값: new · same · changed · skip."""
    old = have.get(no)
    if old is None:
        await MarketListing.create(platform=platform, market_product_id=no, source=LISTING_SOURCE_LEDGER, **values)
        return "new"
    if old.deleted_at or old.source != LISTING_SOURCE_LEDGER:
        return "skip"                    # 직접 입력 · 불러오기로 이미 있는 줄은 건드리지 않는다
    diff = {k: v for k, v in values.items() if getattr(old, k) != v}
    if not diff:
        return "same"
    await old.update_from_dict(diff).save(update_fields=[*diff.keys(), "updated_at"])
    return "changed"


async def _sync_11st(pids: set[int]) -> dict:
    data = _load(LEDGER_ST)
    if data is None:
        return {"file": False}
    pf = Platform.ELEVENST.value
    have = {x.market_product_id: x for x in await MarketListing.filter(platform=pf)}
    stat = {"new": 0, "same": 0, "changed": 0, "skip": 0, "gone": 0, "no_product": 0}
    seen = set()
    for pid, e in data.items():
        no = str(e.get("prdNo") or "").strip()
        if not no or not pid.isdigit():
            continue
        if int(pid) not in pids:
            stat["no_product"] += 1
            continue
        seen.add(no)
        stat[await _upsert(pf, no, {
            "product_id": int(pid), "title": (e.get("name") or "")[:300] or None, "url": ST_URL.format(no=no),
            "listed_at": _at(e.get("at")),
            "memo": f"11번가 등록 장부{' · 카테고리 다시 등록' if e.get('recat') else ''}"[:500],
        }, have)] += 1
    now = datetime.now(timezone.utc)
    for no, x in have.items():           # 장부에서 빠진 번호 (다시 등록해서 번호가 바뀜 등) → 내림
        if x.source == LISTING_SOURCE_LEDGER and not x.deleted_at and no not in seen:
            x.deleted_at = now
            await x.save(update_fields=["deleted_at", "updated_at"])
            stat["gone"] += 1
    return stat


async def _sync_esm(pids: set[int]) -> dict:
    data = _load(LEDGER_ESM)
    if data is None:
        return {"file": False}
    pf = Platform.GMARKET.value          # 엑셀 일괄등록은 G마켓·옥션에 같이 올라간다 — 한 줄(gmarket)로 적는다
    have = {x.market_product_id: x for x in await MarketListing.filter(platform=pf)}
    stat = {"new": 0, "same": 0, "changed": 0, "skip": 0, "gone": 0, "no_product": 0, "removed": 0}
    seen = set()
    now = datetime.now(timezone.utc)
    for key, e in data.items():
        pid, _, oid = key.partition(":")
        if not pid.isdigit():
            continue
        if int(pid) not in pids:
            stat["no_product"] += 1
            continue
        g_no = str(e.get("g_no") or "").strip()
        placeholder = f"{ESM_NO_NUMBER}{key}"
        no = g_no or placeholder
        if g_no and placeholder in have and g_no not in have:     # 번호를 나중에 알게 됨 → 같은 줄의 번호만 바꾼다
            row = have.pop(placeholder)
            row.market_product_id = g_no
            await row.save(update_fields=["market_product_id", "updated_at"])
            have[g_no] = row
        if e.get("removed"):
            stat["removed"] += 1
            continue                     # seen 에 안 넣는다 → 아래에서 내림
        seen.add(no)
        stat[await _upsert(pf, no, {
            "product_id": int(pid), "title": (e.get("name") or "")[:300] or None,
            "url": GMARKET_URL.format(no=g_no) if g_no else None, "listed_at": _at(e.get("at")),
            "items": [{"option_id": int(oid)}] if oid.isdigit() else None,
            "memo": (f"G마켓·옥션 엑셀 일괄등록 {e.get('batch', '')}차"
                     + ("" if g_no else " · 상품번호 미확인") + (" · 카테고리 다시 등록" if e.get("recat") else ""))[:500],
        }, have)] += 1
    for no, x in have.items():
        if x.source == LISTING_SOURCE_LEDGER and not x.deleted_at and no not in seen:
            x.deleted_at = now
            await x.save(update_fields=["deleted_at", "updated_at"])
            stat["gone"] += 1
    return stat


async def _sync_blocks(pids: set[int]) -> dict:
    """G마켓·옥션 제외 사유 (esm_bulk.py prep · prepopt 의 excluded · 장부의 removed) → listing_block. source 마다 통째로 갈아 끼운다."""
    ledger = _load(LEDGER_ESM) or {}
    alive = {k for k, e in ledger.items() if not e.get("removed")}
    alive_pids = {k.partition(":")[0] for k in alive}
    prep, prepopt = _load(ESM_PREP), _load(ESM_PREPOPT)
    opt_pids = {str(x.get("pid")) for x in ((prepopt or {}).get("rows") or []) + ((prepopt or {}).get("excluded") or [])}
    pf = Platform.GMARKET.value
    rows: list[ListingBlock] = []

    def add(pid, reason, source, path, key=None, detail=None):
        if isinstance(pid, int) or str(pid).isdigit():
            if int(pid) in pids:
                rows.append(ListingBlock(
                    product_id=int(pid), platform=pf, option_key=key, reason=str(reason)[:100], detail=detail, source=source,
                    seen_at=datetime.fromtimestamp(_mtime(path), timezone.utc) if _mtime(path) else None))

    for e in (prep or {}).get("excluded") or []:        # 제품 단위 — 뒤에 옵션 단위로 다시 본 제품 · 이미 올라간 제품은 뺀다
        pid = str(e.get("pid"))
        if pid in alive_pids or pid in opt_pids:
            continue
        add(pid, e.get("reason"), "esm_prep", ESM_PREP)
    for e in (prepopt or {}).get("excluded") or []:     # 옵션 단위
        key = str(e.get("key") or e.get("pid"))
        if key in alive:
            continue
        add(e.get("pid"), e.get("reason"), "esm_prepopt", ESM_PREPOPT, key=key if ":" in key else None,
            detail=f"판매가 {e['price']:,}원" if isinstance(e.get("price"), int) else None)
    for key, e in ledger.items():
        if e.get("removed"):
            add(key.partition(":")[0], e.get("removed_reason") or "등록 후 삭제", "esm_removed", LEDGER_ESM,
                key=key if ":" in key else None)
    conn = Tortoise.get_connection("default")
    await conn.execute_query("delete from listing_block where source in ('esm_prep', 'esm_prepopt', 'esm_removed')")
    if rows:
        await ListingBlock.bulk_create(rows)
    return {"rows": len(rows)}


def _cp_reason(msg: str) -> str:
    """쿠팡 거절 메시지 → 짧은 사유 (화면 '막힌 사유' 묶음용)."""
    if "GTIN" in msg:
        return "바코드(GTIN) 필요 · 쿠팡 거절"
    if "Brand ID 또는 Brand Name" in msg:
        return "브랜드 이름 · ID 불일치 · 쿠팡 거절"
    if "브랜드 ID가 필요" in msg or "감지되었습니다" in msg:
        return "쿠팡 브랜드 ID 필요 · 쿠팡 거절"
    return "쿠팡 거절: " + msg.strip("[] ")[:40]


async def _sync_cp_blocks() -> dict:
    """쿠팡 브랜드 · GTIN 거절 목록(cp_brand_blocked.txt) → listing_block. 그 뒤 등록된 맛(cp_done.txt)은 뺀다. 맛마다 마지막 메시지."""
    try:
        with open(CP_BLOCKED, encoding="utf-8") as fp:
            lines = fp.read().splitlines()
    except FileNotFoundError:
        lines = []
    try:
        with open(CP_DONE, encoding="utf-8") as fp:
            done = {"|".join(x.split("|")[:2]) for x in fp.read().splitlines() if x.strip()}
    except FileNotFoundError:
        done = set()
    last: dict[str, tuple[str, str]] = {}
    for line in lines:
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0] not in done:
            last[parts[0]] = (parts[1], parts[2])
    conn = Tortoise.get_connection("default")
    codes = {k.split("|")[0] for k in last}
    ids = {r["code"]: r["id"] for r in await conn.execute_query_dict(
        "select id, code from product where code = any($1)", [list(codes)])} if codes else {}
    seen = datetime.fromtimestamp(_mtime(CP_BLOCKED), timezone.utc) if _mtime(CP_BLOCKED) else None
    rows = [ListingBlock(product_id=ids[k.split("|")[0]], platform=Platform.COUPANG.value, option_key=k.partition("|")[2][:60] or None,
                         reason=_cp_reason(msg), detail=f"브랜드 {brand} · {msg.strip('[] ')}"[:500], source="cp_brand", seen_at=seen)
            for k, (brand, msg) in last.items() if k.split("|")[0] in ids]
    await conn.execute_query("delete from listing_block where source = 'cp_brand'")
    if rows:
        await ListingBlock.bulk_create(rows)
    return {"rows": len(rows)}


async def sync_ledgers(force: bool = False) -> dict:
    """장부 파일이 바뀌었으면(또는 force) DB 로 옮긴다. 여러 번 돌려도 같은 결과."""
    paths = (LEDGER_ST, LEDGER_ESM, ESM_PREP, ESM_PREPOPT, CP_BLOCKED, CP_DONE)
    now = {p: _mtime(p) for p in paths}
    if not force and _MTIMES and all(_MTIMES.get(p) == now[p] for p in paths):
        return {"changed": False}
    pids = await _product_ids()
    res = {"changed": True, "11st": await _sync_11st(pids), "esm": await _sync_esm(pids), "blocks": await _sync_blocks(pids), "cp_blocks": await _sync_cp_blocks()}
    _MTIMES.update(now)
    logger.info(f"장부 → DB: {res}")
    return res


def _norm(s: str | None) -> str:
    return re.sub(r"[\s\-_.·]+", "", (s or "").lower())


async def link_brands() -> dict:
    """제품 ↔ 상표 연결 (brand_id 가 빈 제품만). 상세페이지 '브랜드 · 제조사' 앞 두 토막 또는 판매용 제품명 첫 낱말이
    상표 표의 이름(한글 · 한자 · 영문)과 그대로 같을 때만 잇는다 — 비슷한 이름은 사람이 본다."""
    conn = Tortoise.get_connection("default")
    idx: dict[str, int] = {}
    for b in await conn.execute_query_dict("select id, name_ko, name_zh, name_en from brand_registry where deleted_at is null order by id desc"):
        for k in ("name_ko", "name_zh", "name_en"):
            if _norm(b[k]):
                idx[_norm(b[k])] = b["id"]
    rows = await conn.execute_query_dict(
        """select p.id, p.title_ko,
                  (select x->>'value' from jsonb_array_elements(case when jsonb_typeof(d.content->'info'->'rows') = 'array'
                          then d.content->'info'->'rows' else '[]'::jsonb end) x
                    where x->>'label' = '브랜드 · 제조사' limit 1) brand_text
           from product p left join detail_page d on d.product_id = p.id
           where p.deleted_at is null and p.brand_id is null""")
    linked = 0
    for r in rows:
        parts = [x.strip() for x in re.split(r"\s*[·/(),]\s*", r["brand_text"] or "") if x.strip()][:2]
        first = re.split(r"[\s(]", re.sub(r"^(\[[^\]]*\]\s*)+", "", (r["title_ko"] or "").strip()))[0]   # 앞의 [박스] 같은 꼬리표는 뺀다
        hit = next((idx[_norm(x)] for x in [*parts, first] if _norm(x) in idx), None)
        if hit:
            await conn.execute_query("update product set brand_id = $1 where id = $2 and brand_id is null", [hit, r["id"]])
            linked += 1
    return {"checked": len(rows), "linked": linked}


async def rebuild_last_costs() -> dict:
    """옵션별 최근 실매입가를 구매 기록 전체에서 다시 계산 (환불 · 삭제 · 구성 다른 구매는 뺀다 — cost_sync.evaluate 기준)."""
    from models.order.purchase import TaobaoPurchase
    from models.product.price_survey import ProductOption
    from services.order.cost_sync import evaluate

    best: dict[int, tuple] = {}
    n = 0
    for p in await TaobaoPurchase.filter(deleted_at=None).prefetch_related("order").order_by("purchased_at", "id"):
        n += 1
        oid, unit, why = await evaluate(p, p.order)
        if why or not oid or unit is None:
            continue
        best[oid] = (unit, p.purchased_at or p.created_at, p.id)     # 시각 순으로 돌아서 마지막 것이 최근
    conn = Tortoise.get_connection("default")
    if best:
        await conn.execute_query(
            "update product_option set last_cost = null, last_cost_currency = null, last_cost_at = null, last_purchase_id = null "
            "where last_cost is not null and id <> all($1)", [list(best)])
    else:
        await conn.execute_query(
            "update product_option set last_cost = null, last_cost_currency = null, last_cost_at = null, last_purchase_id = null "
            "where last_cost is not null")
    done = 0
    for oid, (unit, at, pid) in best.items():
        done += await ProductOption.filter(id=oid).update(
            last_cost=Decimal(unit), last_cost_currency="CNY", last_cost_at=at, last_purchase_id=pid)
    return {"purchases": n, "options": done}


async def fill_survey_links() -> dict:
    """조사(매입 링크)의 빈 칸 — 매입처는 제품 값, 판매자는 같은 상품 번호의 구매 기록에서."""
    conn = Tortoise.get_connection("default")
    a = await conn.execute_query(
        """update price_survey s set source_platform = p.source_platform from product p
           where p.id = s.product_id and s.source_platform is null and p.source_platform is not null""")
    b = await conn.execute_query(
        """update price_survey s set shop_name = x.shop_name
           from (select distinct on (iid) substring(item_url from '[?&]id=(\\d+)') iid, shop_name
                   from taobao_purchase
                  where deleted_at is null and coalesce(shop_name, '') <> '' and item_url ~ '[?&]id=\\d+'
                  order by iid, id desc) x
           where s.shop_name is null and substring(s.taobao_url from '[?&]id=(\\d+)') = x.iid""")
    return {"platform": a[0], "shop": b[0]}


_LAST_COSTS_AT: list[float] = [0.0]
COSTS_EVERY_SEC = 6 * 3600


async def run_once() -> dict:
    """서버 자동 처리용 (10분마다) — 장부가 바뀌었을 때만 옮기고, 최근 실매입가는 6시간마다 전체를 다시 맞춘다 (환불 · 삭제 반영)."""
    import time
    res = await sync_ledgers()
    if time.time() - _LAST_COSTS_AT[0] > COSTS_EVERY_SEC:
        res["last_costs"] = await rebuild_last_costs()
        _LAST_COSTS_AT[0] = time.time()
    return res


async def sync_all() -> dict:
    """화면의 '다시 맞추기' · 처음 채우기 — 전부 다시."""
    return {
        "ledgers": await sync_ledgers(force=True),
        "survey_links": await fill_survey_links(),
        "brands": await link_brands(),
        "last_costs": await rebuild_last_costs(),
    }
