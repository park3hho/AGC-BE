"""미국(아마존) 상품 기본 판매 단위 · 운임 (2026-12-15 사용자 결정).
세트 수량 N — 젤리 1개에 배송비가 붙어 개당 2만원이 되는 문제 때문에, 개당 상품 원가(배송비 제외)가 25,000원이 될 때까지 수량을 올려 1세트로 판다.
  N = ceil(25,000 ÷ ((개당 달러 상품가 + 개당 운임) × 달러 환율)), 최소 1 (12/15 운임 실측 뒤 개당 운임 포함으로 바꿈). 처음 정할 때 한 번만 product_option.set_qty 에 적는다 (환율이 바뀌어도 그대로).
운임 — 아마존 글로벌 실측 규칙(overseas_ship_rule 'amazon_us_kr', 설정 › 배송): 주문 1건당 기본료 + 상품 1개마다 개당 운임.
  개당 운임 = 옵션 1개 주문 배송비(ship_usd) − 기본료. 수량에 선형이라 세트로 묶어 줄어드는 것은 기본료 한 번뿐.
  세트 원가($) = N × (개당 $ + 개당 운임) + 기본료. 배송비가 없는 옵션(ship_usd 0/빈칸)은 N × 개당 $.
표기 — 옵션명(option2) · 상품명은 세트 총 단위로 (사용자: "x N개 붙이지 말고 총 36캔처럼"): 355ml x 12캔 · N=3 → 355ml x 36캔.
  아마존 1개 기준 원래 표기는 product_option.amazon_option2 (가격 조사를 다시 저장할 때 같은 옵션 찾기에 쓴다). 규격 칸은 아마존 1개 기준 그대로.
새 미국 상품: 옵션 저장(option_service.upsert_options) 뒤와 자동 점검 루프에서 apply() 가 N · 표기를 채운다."""
import math
import re
from decimal import Decimal
from typing import Optional

TARGET_KRW = 25000
RULE_KEY = "amazon_us_kr"
DEFAULT_BASE = Decimal("6.30")
SUFFIX_RE = re.compile(r"\s*x\s*\d+\s*개\s*$")

_rule_cache: dict = {}


async def rule() -> dict:
    from tortoise import Tortoise
    rows = await Tortoise.get_connection("default").execute_query_dict(
        "select key, name, base_usd, duty_free_usd, est_item_base_usd, est_per_lb_usd, measured_on, evidence, updated_at from overseas_ship_rule where key = $1", [RULE_KEY])
    r = rows[0] if rows else {"key": RULE_KEY, "base_usd": DEFAULT_BASE, "duty_free_usd": Decimal("200")}
    _rule_cache.update(r)
    return r


def base_usd() -> Decimal:
    return Decimal(str(_rule_cache.get("base_usd", DEFAULT_BASE)))


def set_qty_for(price_usd, usd_fx, ship_usd=None, item=None) -> int:
    """N = ceil(25,000 ÷ ((개당 $ + 개당 운임 $) × 환율)), 최소 1. 개당 운임 = 1개 주문 배송비 − 주문당 기본료 (12/15 실측 뒤 Manager 요청)."""
    if not price_usd or not usd_fx or Decimal(str(price_usd)) <= 0:
        return 1
    unit = Decimal(str(price_usd)) + per_item_ship(ship_usd, item=item)
    return max(1, math.ceil(Decimal(TARGET_KRW) / (unit * Decimal(str(usd_fx)))))


def per_item_ship(ship_usd, base: Optional[Decimal] = None, item=None) -> Decimal:
    """개당 운임 $. product_option.item_ship_usd 가 있으면 그 값 (아마존 쪽 전용 칸), 없으면 1개 주문 배송비 − 기본료."""
    if item is not None:
        return Decimal(str(item))
    base = base_usd() if base is None else base
    s = Decimal(str(ship_usd or 0))
    return max(s - base, Decimal("0")) if s > 0 else Decimal("0")


def set_freight_usd(ship_usd, n, base: Optional[Decimal] = None, item=None) -> Decimal:
    """세트 N 개를 한 주문으로 살 때 운임 ($) = 기본료 + N × 개당 운임."""
    base = base_usd() if base is None else base
    if item is None and (not ship_usd or Decimal(str(ship_usd)) <= 0):
        return Decimal("0")
    return base + (n or 1) * per_item_ship(ship_usd, base, item)


def set_cost_usd(price_usd, ship_usd, n, base: Optional[Decimal] = None, item=None) -> Decimal:
    return Decimal(str(price_usd or 0)) * (n or 1) + set_freight_usd(ship_usd, n, base, item)


def over_duty_free(price_usd, ship_usd, n, item=None) -> bool:
    lim = _rule_cache.get("duty_free_usd")
    return bool(lim) and set_cost_usd(price_usd, ship_usd, n, item=item) > Decimal(str(lim))


_G = {"g": 1, "ml": 1, "kg": 1000, "l": 1000, "L": 1000}


def weight_lb(spec: dict) -> Optional[Decimal]:
    """규격 칸으로 추정한 1개(아마존 1개 기준) 무게 (파운드). 용량 · 단위를 모르면 None."""
    amt, unit = spec.get("unit_amount"), spec.get("unit")
    if not amt or unit not in _G:
        return None
    return Decimal(str(amt)) * _G[unit] * (spec.get("total_count") or 1) / Decimal("453.6")


def estimate_item_ship(spec: dict) -> Optional[Decimal]:
    """배송비를 모를 때 개당 운임 추정 = 기본 + 파운드당 × 무게 (설정 › 배송 값). 무게를 모르면 None."""
    lb = weight_lb(spec)
    a, b = _rule_cache.get("est_item_base_usd"), _rule_cache.get("est_per_lb_usd")
    if lb is None or a is None or b is None:
        return None
    return (Decimal(str(a)) + Decimal(str(b)) * lb).quantize(Decimal("0.01"))


async def fill_item_ship(conn, product_ids: Optional[list[int]] = None) -> dict:
    """아마존 개당 운임 칸(item_ship_usd) 채우기 · 맞추기.
    - 1개 주문 배송비(ship_usd)가 있으면 = ship_usd − 기본료 (src amazon). 배송비나 기본료가 바뀌면 다시 맞춘다.
    - 없으면 무게 추정식 (src estimate). 무게도 모르면 비워 두고 missing 에 남긴다. src manual 은 건드리지 않는다."""
    await rule()
    base = base_usd()
    where = "and p.id = any($1::int[])" if product_ids else ""
    rows = await conn.execute_query_dict(
        f"""select o.id, o.ship_usd, o.item_ship_usd, o.item_ship_src, o.unit_amount, o.unit, o.total_count
            from product_option o join product p on p.id = o.product_id and p.deleted_at is null
            where o.deleted_at is null and p.source_country = 'US' {where}""", [product_ids] if product_ids else [])
    filled, estimated, missing = [], [], []
    for r in rows:
        if r["item_ship_src"] == "manual" and r["item_ship_usd"] is not None:
            continue
        if r["ship_usd"] and Decimal(str(r["ship_usd"])) > 0:
            v, src = max(Decimal(str(r["ship_usd"])) - base, Decimal("0")), "amazon"
        else:
            v, src = estimate_item_ship(r), "estimate"
            if v is None:
                missing.append(r["id"])
                continue
        if r["item_ship_usd"] is None or Decimal(str(r["item_ship_usd"])) != v or r["item_ship_src"] != src:
            await conn.execute_query("update product_option set item_ship_usd = $1, item_ship_src = $2, updated_at = now() where id = $3", [v, src, r["id"]])
            (estimated if src == "estimate" else filled).append(r["id"])
    return {"filled": filled, "estimated": estimated, "missing": missing}


def strip_suffix(text: Optional[str]) -> Optional[str]:
    return SUFFIX_RE.sub("", text) if text else text


def _num(v) -> str:
    d = Decimal(str(v))
    return str(int(d)) if d == d.to_integral() else format(d.normalize(), "f")


def set_label(amazon_label: Optional[str], spec: dict, n: int) -> Optional[str]:
    """세트 총 단위 표기. 355ml x 12캔 · N=3 → 355ml x 36캔 / 27컵 → 54컵 / 816g → 816g x 3개."""
    if n <= 1:
        return amazon_label
    tc, cw = spec.get("total_count"), spec.get("count_word")
    amt, unit = spec.get("unit_amount"), spec.get("unit")
    if tc and cw:
        total = f"{tc * n}{cw}"
        return f"{_num(amt)}{unit} x {total}" if amt and unit else total
    base = (amazon_label or "").strip()
    base = re.sub(r"\s*\(약[^)]*\)", "", base)
    return f"{base} x {n}개" if base else f"{n}개"


def set_title(title: str, amazon_label: Optional[str], spec: dict, n: int, new_label: str) -> str:
    """상품명 안의 1개 기준 개수를 세트 총 개수로 (12캔 → 36캔). 찾지 못하면 끝에 세트 표기."""
    t = strip_suffix(title)
    tc, cw = spec.get("total_count"), spec.get("count_word")
    if tc and cw:
        pat = re.compile(rf"(?<!\d){tc}\s*{re.escape(cw)}")
        if pat.search(t):
            return pat.sub(f"{tc * n}{cw}", t, count=1)
    amt, unit = spec.get("unit_amount"), spec.get("unit")
    if amt and unit:      # 상품명에 용량만 있으면 (142g (5oz)) 그 자리를 세트 표기로 (142g x 10봉)
        pat = re.compile(rf"(?<![\d.]){re.escape(_num(amt))}\s*{re.escape(unit)}(\s*\([^)]*\))?")
        if pat.search(t):
            return pat.sub(new_label, t, count=1)
    return f"{t} {new_label}" if tc and cw else f"{t} x {n}개"


async def apply(conn=None, product_ids: Optional[list[int]] = None, reset: bool = False) -> dict:
    """비어 있는 미국 옵션 세트 수량을 채우고, 옵션명 · 상품명을 세트 총 단위 표기로 맞춘다."""
    from tortoise import Tortoise
    from services.pricing.exchange_rate_service import ExchangeRateService
    conn = conn or Tortoise.get_connection("default")
    usd_fx = await ExchangeRateService.current_usd()
    await rule()
    ship = await fill_item_ship(conn, product_ids)      # 개당 운임 칸 먼저 (N 이 이 값을 쓴다)
    where = "and p.id = any($1::int[])" if product_ids else ""
    args = [product_ids] if product_ids else []
    rows = await conn.execute_query_dict(
        f"""select o.id, o.product_id, o.option2, o.amazon_option2, o.price_usd, o.ship_usd, o.item_ship_usd, o.set_qty, p.title_ko,
                   o.unit_amount, o.unit, o.count_word, o.total_count
            from product_option o join product p on p.id = o.product_id and p.deleted_at is null
            where o.deleted_at is null and p.source_country = 'US' and o.price_usd is not null and o.price_usd > 0 {where}
            order by o.product_id, o.id""", args)
    filled, relabeled, titles = [], [], []
    by_product: dict[int, list] = {}
    for r in rows:
        if r["amazon_option2"] is None:     # 처음 보는 옵션 — 지금 표기가 아마존 1개 기준
            r["amazon_option2"] = r["option2"]
            await conn.execute_query("update product_option set amazon_option2 = $1 where id = $2", [r["option2"], r["id"]])
        n = r["set_qty"]
        if n is None or reset:      # reset: 규칙이 바뀌어 N 을 다시 정할 때만 (평소에는 한 번 정한 N 유지)
            n = set_qty_for(r["price_usd"], usd_fx, r["ship_usd"], r["item_ship_usd"])
            await conn.execute_query("update product_option set set_qty = $1, updated_at = now() where id = $2", [n, r["id"]])
            filled.append(r["id"])
        r["n"] = n
        label = set_label(r["amazon_option2"], r, n)
        r["label"] = label
        if label != r["option2"]:
            await conn.execute_query("update product_option set option2 = $1, updated_at = now() where id = $2", [label, r["id"]])
            relabeled.append(r["id"])
            r["changed"] = True
        by_product.setdefault(r["product_id"], []).append(r)
    for pid, rs in by_product.items():
        # 상품명은 옵션 1개짜리이고 그 옵션 표기가 이번에 바뀐 때만 (같은 상품명을 두 번 고치지 않게)
        if len(rs) != 1 or not rs[0].get("changed") or not rs[0]["title_ko"]:
            continue
        r = rs[0]
        t = set_title(r["title_ko"], r["amazon_option2"], r, r["n"], r["label"]) if r["n"] > 1 else strip_suffix(r["title_ko"])
        if t != r["title_ko"]:
            await conn.execute_query("update product set title_ko = $1, updated_at = now() where id = $2", [t, pid])
            titles.append(pid)
    return {"filled": filled, "relabeled": relabeled, "titles": titles, "usd_fx": str(usd_fx), "item_ship": ship}
