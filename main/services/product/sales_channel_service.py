"""판매처 설정 (2026-12-15) — 수수료 · 판매가 규칙 · 구매 국가별 완료 필수를 sales_channel 표에서 읽는다.

판매가 제안 = max(원가 × min_markup, 원가 + min_profit) ÷ (1 − (플랫폼 수수료 + 결제 수수료)/100) → round_unit 올림 → × card_fx_buffer → 다시 올림.
  (쿠팡 · 네이버 FE utils/pricing.js · 자사몰 shop_calc.shop_price 와 같은 모양. 수수료가 비어 있으면 None = 계산 꺼짐.)
원가(cost_krw): 중국 = (위안 + 집운 운임) × 위안 환율, 미국 = (상품가 $ + 한국행 배송비 $) × 달러 환율, 일본 = 엔 × 100엔 환율 ÷ 100.
완료 기준: 제품 구매 국가(source_country, 없으면 CN)의 required 가 true 인 판매처 판매가가 모두 있으면 완료.
  새 판매처는 required {} 로 시작하므로 추가해도 기존 완료 상태가 풀리지 않는다."""

import math
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException

from core.source_config import DEFAULT_SOURCE_COUNTRY
from models.product.sales_channel import SalesChannel


def _s(v) -> Optional[str]:
    return None if v is None else format(Decimal(str(v)), "f")


def channel_dict(c: SalesChannel) -> dict:
    return {
        "key": c.key, "label": c.label,
        "platform_fee_rate": _s(c.platform_fee_rate), "payment_fee_rate": _s(c.payment_fee_rate),
        "min_markup": _s(c.min_markup), "min_profit": c.min_profit, "round_unit": c.round_unit,
        "card_fx_buffer": _s(c.card_fx_buffer),
        "required": c.required or {}, "enabled": c.enabled, "is_market": c.is_market,
        "calc_on": c.enabled and c.platform_fee_rate is not None,   # 수수료가 있어야 계산
        "sort": c.sort, "memo": c.memo,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


async def channels(enabled_only: bool = False) -> list[SalesChannel]:
    q = SalesChannel.all()
    if enabled_only:
        q = q.filter(enabled=True)
    return list(await q.order_by("sort", "id"))


async def required_map() -> dict[str, set[str]]:
    """{구매 국가: {필수 판매처 키}} — 설정에 나온 나라만. 없는 나라는 required_for() 가 CN 기준으로 본다."""
    out: dict[str, set[str]] = {}
    for c in await channels():
        if not c.enabled:
            continue
        for country, on in (c.required or {}).items():
            out.setdefault(country, set())
            if on:
                out[country].add(c.key)
    return out


def required_for(rmap: dict[str, set[str]], source_country: Optional[str]) -> set[str]:
    """이 구매 국가 제품의 필수 판매처. 설정에 그 나라가 없으면 기본 나라(CN) 기준."""
    country = source_country or DEFAULT_SOURCE_COUNTRY
    if country in rmap:
        return rmap[country]
    return rmap.get(DEFAULT_SOURCE_COUNTRY, set())


def suggest_price(c: SalesChannel, cost_krw) -> Optional[int]:
    """판매처 설정으로 판매가 제안 (원). 수수료가 비었거나 원가가 없으면 None."""
    if c.platform_fee_rate is None or not cost_krw:
        return None
    cost = Decimal(str(cost_krw))
    fee = (Decimal(str(c.platform_fee_rate)) + Decimal(str(c.payment_fee_rate or 0))) / 100
    if fee >= 1:
        return None
    unit = c.round_unit or 100
    target = max(cost * Decimal(str(c.min_markup)), cost + c.min_profit)
    base = math.ceil(target / (1 - fee) / unit) * unit
    buf = Decimal(str(c.card_fx_buffer or 1))
    return int(math.ceil(Decimal(base) * buf / unit) * unit) if buf != 1 else int(base)


async def get_channel(key: str) -> SalesChannel:
    c = await SalesChannel.get_or_none(key=key)
    if not c:
        raise HTTPException(status_code=404, detail="알 수 없는 판매처입니다.")
    return c


EDITABLE = ("label", "platform_fee_rate", "payment_fee_rate", "min_markup", "min_profit", "round_unit",
            "card_fx_buffer", "required", "enabled", "sort", "memo")


async def update(key: str, body: dict) -> dict:
    c = await get_channel(key)
    for k in EDITABLE:
        if k in body:
            setattr(c, k, body[k])
    await c.save()
    return channel_dict(c)