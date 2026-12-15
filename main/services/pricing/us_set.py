"""미국(아마존) 상품 기본 판매 단위 — 세트 수량 N (2026-12-15 사용자 결정).
젤리 1개에 배송비가 붙어 개당 2만원이 되는 문제 때문에, 개당 상품 원가(배송비 제외)가 25,000원이 될 때까지 수량을 올려 1세트로 판다.
  N = ceil(25,000 ÷ (개당 달러 상품가 × 달러 환율)), 최소 1
  세트 원가 = (개당 $ × N + 한국행 배송비 $ 1회분) × 환율 — 배송비는 세트마다 한 번 (shop_calc.usd_cost_krw · pricing_service._us_option)
N 은 처음 정할 때 한 번만 product_option.set_qty 에 적고 환율이 바뀌어도 다시 바꾸지 않는다 (판매 단위가 날마다 바뀌지 않게).
N 이 2 이상이면 옵션명(option2) · 상품명 끝에 ' x N개' 를 붙인다. 규격 구조 칸(pack_count · total_count)은 아마존 한 개 기준 그대로 둔다.
새 미국 상품: 옵션 저장(option_service.upsert_options) 뒤와 자동 점검 루프에서 apply() 가 비어 있는 N 을 채운다."""
import math
import re
from decimal import Decimal
from typing import Optional

TARGET_KRW = 25000
SUFFIX_RE = re.compile(r"\s*x\s*\d+\s*개\s*$")


def set_qty_for(price_usd, usd_fx) -> int:
    if not price_usd or not usd_fx or Decimal(str(price_usd)) <= 0:
        return 1
    return max(1, math.ceil(Decimal(TARGET_KRW) / (Decimal(str(price_usd)) * Decimal(str(usd_fx)))))


def strip_suffix(text: Optional[str]) -> Optional[str]:
    return SUFFIX_RE.sub("", text) if text else text


def with_suffix(text: Optional[str], n: int) -> Optional[str]:
    base = strip_suffix(text or "").strip()
    if n <= 1:
        return base or text
    return f"{base} x {n}개" if base else f"{n}개"


async def apply(conn=None, product_ids: Optional[list[int]] = None) -> dict:
    """비어 있는 미국 옵션 세트 수량을 채우고, 옵션명 · 상품명 표기를 N 에 맞춘다. 바뀐 옵션 id 목록을 돌려준다."""
    from tortoise import Tortoise
    from services.pricing.exchange_rate_service import ExchangeRateService
    conn = conn or Tortoise.get_connection("default")
    usd_fx = await ExchangeRateService.current_usd()
    where = "and p.id = any($1::int[])" if product_ids else ""
    args = [product_ids] if product_ids else []
    rows = await conn.execute_query_dict(
        f"""select o.id, o.product_id, o.option2, o.price_usd, o.set_qty, p.title_ko
            from product_option o join product p on p.id = o.product_id and p.deleted_at is null
            where o.deleted_at is null and p.source_country = 'US' and o.price_usd is not null and o.price_usd > 0 {where}
            order by o.product_id, o.id""", args)
    filled, relabeled, titles = [], [], []
    per_product: dict[int, set] = {}
    for r in rows:
        n = r["set_qty"]
        if n is None:
            n = set_qty_for(r["price_usd"], usd_fx)
            await conn.execute_query("update product_option set set_qty = $1, updated_at = now() where id = $2", [n, r["id"]])
            filled.append(r["id"])
        label = with_suffix(r["option2"], n) if n > 1 else r["option2"]
        if label != r["option2"]:
            await conn.execute_query("update product_option set option2 = $1, updated_at = now() where id = $2", [label, r["id"]])
            relabeled.append(r["id"])
        per_product.setdefault(r["product_id"], set()).add(n)
    tmap = {r["product_id"]: r["title_ko"] for r in rows}
    for pid, ns in per_product.items():
        if len(ns) != 1:      # 옵션마다 N 이 다르면 상품명에는 붙이지 않는다 (옵션명에만)
            continue
        n = ns.pop()
        t = tmap.get(pid)
        if n > 1 and t and with_suffix(t, n) != t:
            await conn.execute_query("update product set title_ko = $1, updated_at = now() where id = $2", [with_suffix(t, n), pid])
            titles.append(pid)
    return {"filled": filled, "relabeled": relabeled, "titles": titles, "usd_fx": str(usd_fx)}
