from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException
from tortoise.exceptions import IntegrityError
from tortoise.transactions import in_transaction

from core.pricing_config import (
    DEFAULT_FEE_RATES,
    DEFAULT_FX_MARKUP_PCT,
    DEFAULT_SHIPPING_FEE,
    Platform,
)
from models.product.price_survey import PriceSurvey, ProductOption
from models.product.pricing import OptionPrice, ProductBundle, ProductPricing
from models.product.product import Product
from schemas.pricing import PricingSave
from services.pricing.exchange_rate_service import ExchangeRateService
from services.order.measure_service import measure_averages
from services.pricing.shipping_service import apply_measured, bundle_option_dict, bundle_suggestions, option_dict
from services.product.option_service import alive_options
from services.product.price_survey_service import alive_surveys
from services.product.product_service import alive_products
from services.product.serializers import product_dict


def _dec(v, places: int) -> Optional[str]:
    """소수 값은 DB 자릿수 그대로 문자열로 ("200.0000", "10.80")."""
    if v is None:
        return None
    return format(Decimal(str(v)), f".{places}f")


def parse_platform(platform: str) -> Platform:
    try:
        return Platform(platform)
    except ValueError:
        raise HTTPException(status_code=404, detail="알 수 없는 판매처입니다.")


async def _get_product(product_id: int) -> Product:
    p = await alive_products().get_or_none(id=product_id)
    if not p:
        raise HTTPException(status_code=404, detail="제품을 찾을 수 없습니다.")
    return p


async def _base_survey(product_id: int) -> Optional[PriceSurvey]:
    """기준 조사 = 살아 있는 조사 중 조사일 최근 → id 큰 순 1건."""
    return await alive_surveys().filter(product_id=product_id).order_by("priority", "-survey_date", "-id").first()


def _option_price_dict(option_id: int, op: Optional[OptionPrice], bundle_qty: int = 1) -> dict:
    """판매 옵션 1개의 판매가 + (네이버) 상품 나누기 직접 지정값. 저장 안 됐거나 옛 조사 기준이면 빈 값."""
    return {
        "option_id": option_id,
        "bundle_qty": bundle_qty,
        "sale_price": op.sale_price if op else None,
        "listing_group": op.listing_group if op else None,
        "is_base": op.is_base if op else False,
    }


def _pricing_dict(platform: Platform, pr: Optional[ProductPricing], base_survey_id: Optional[int],
                  option_ids: list[int], prices: dict[tuple[int, int], OptionPrice], current_fx: str,
                  chan=None) -> dict:
    """option_prices 는 제품 옵션(options) 순서·개수와 같다 (묶음 1).
    bundle_prices 는 묶음 2 이상으로 저장된 판매가 (응답 bundles 의 일부).
    옵션 id 는 조사를 새로 해도 바뀌지 않으므로(2026-11-18) 저장된 survey_id 가 기준 조사와 달라도 판매가를 그대로 낸다.
    (FE 는 survey_id 가 다르면 "새 조사" 로 다시 저장하라고 알린다 — 원가가 바뀌었을 수 있어서.)
    fx_rate 는 저장 시점 환율(기록용). 저장 전이면 현재 환율 — 계산은 항상 응답의 fx(현재 환율)로 한다."""
    if pr is None:
        # 저장 전 수수료 = 판매처 설정(sales_channel, 2026-12-15) → 없으면 core 기본값
        fees = ({"platform_fee_rate": chan.platform_fee_rate, "payment_fee_rate": chan.payment_fee_rate}
                if chan is not None else DEFAULT_FEE_RATES[platform])
        return {
            "platform": platform.value, "saved": False, "survey_id": base_survey_id,
            "fx_rate": current_fx, "fx_date": None, "fx_markup_pct": _dec(DEFAULT_FX_MARKUP_PCT, 2),
            "shipping_fee": DEFAULT_SHIPPING_FEE, "platform_fee_rate": _dec(fees["platform_fee_rate"], 2),
            "payment_fee_rate": _dec(fees["payment_fee_rate"], 2),
            "option_prices": [_option_price_dict(oid, None) for oid in option_ids],
            "bundle_prices": [],
            "base_option_id": None,
            "updated_at": None,
        }
    return {
        "platform": platform.value, "saved": True, "survey_id": pr.survey_id,
        "fx_rate": _dec(pr.fx_rate, 4), "fx_date": pr.fx_date.isoformat() if pr.fx_date else None,
        "fx_markup_pct": _dec(pr.fx_markup_pct, 2),
        "shipping_fee": pr.shipping_fee,
        "platform_fee_rate": _dec(pr.platform_fee_rate, 2), "payment_fee_rate": _dec(pr.payment_fee_rate, 2),
        "option_prices": [
            _option_price_dict(oid, prices.get((oid, 1))) for oid in option_ids
        ],
        "bundle_prices": [
            _option_price_dict(oid, op, n) for (oid, n), op in sorted(prices.items())
            if n > 1 and oid in option_ids
        ],
        "base_option_id": pr.base_option_id if pr.base_option_id in option_ids else None,
        "updated_at": pr.updated_at.isoformat(),
    }


async def _pricings(product_id: int, base_survey_id: Optional[int], option_ids: list[int],
                    platforms: list[Platform], current_fx: str) -> dict[str, dict]:
    from services.product import sales_channel_service as scs
    chans = {c.key: c for c in await scs.channels()}
    rows = await ProductPricing.filter(product_id=product_id, platform__in=platforms)
    by_platform = {Platform(r.platform): r for r in rows}
    prices_by_pricing: dict[int, dict[tuple[int, int], OptionPrice]] = {r.id: {} for r in rows}
    if rows:
        for op in await OptionPrice.filter(pricing_id__in=list(prices_by_pricing)):
            prices_by_pricing[op.pricing_id][(op.option_id, op.bundle_qty)] = op
    result = {}
    for pf in platforms:
        pr = by_platform.get(pf)
        prices = prices_by_pricing[pr.id] if pr else {}
        result[pf.value] = _pricing_dict(pf, pr, base_survey_id, option_ids, prices, current_fx, chans.get(pf.value))
    return result


async def _bundles(product_id: int, options: list[ProductOption], product_code: str,
                   category: str = "beverage", measured: Optional[dict] = None) -> list[dict]:
    """묶음 판매 옵션 = 10kg 제안 + 어느 판매처에든 판매가가 저장된 묶음. 조사 옵션 순서 → 묶음 수 순서.
    suggested = 규칙이 제안한 묶음 (저장된 것과 겹치면 둘 다 참일 수 있음, saved 는 판매가가 있는지)."""
    if not options:
        return []
    by_id = {o.id: o for o in options}
    saved = set(
        await OptionPrice.filter(pricing__product_id=product_id, option_id__in=list(by_id), bundle_qty__gt=1)
        .values_list("option_id", "bundle_qty")
    )
    adopted = set(
        await ProductBundle.filter(option_id__in=list(by_id), deleted_at=None).values_list("option_id", "bundle_qty")
    )
    # 10kg 묶음 제안은 음료만 (11-23: 규격 구조화 뒤 과자 1,020g×10·150팩×8 같은 큰 묶음이 제안돼 리서처 스크립트가 받아들임)
    suggested = {(o.id, n) for o, n in bundle_suggestions(options)} if category == "beverage" else set()
    order = {o.id: i for i, o in enumerate(options)}
    keys = sorted(saved | suggested | adopted, key=lambda k: (order[k[0]], k[1]))
    return [
        {**apply_measured(bundle_option_dict(by_id[oid], n, suggested=(oid, n) in suggested, category=category),
                          (measured or {}).get((oid, n))), "saved": (oid, n) in saved,
         "adopted": (oid, n) in adopted,   # 판매 옵션으로 채택함 (판매가는 비어 있을 수 있음)
         # 마켓 판매자 코드 (쿠팡 externalVendorSku) — 주문이 들어오면 이 코드로 조사 옵션 × 묶음을 찾는다
         "sku": f"{product_code}-{oid}x{n}"}
        for oid, n in keys
    ]


class PricingService:
    @staticmethod
    async def get(product_id: int) -> dict:
        p = await _get_product(product_id)
        survey = await _base_survey(p.id)
        # 옵션 = 제품 옵션 (id 고정). 살아 있는 조사가 하나도 없으면 예전처럼 빈 목록
        options = list(await alive_options(p.id)) if survey else []
        option_ids = [o.id for o in options]
        fx = await ExchangeRateService.current()
        measured = await measure_averages(option_ids)   # (옵션, 묶음 수) → 실측 평균 — 있으면 배송비는 실측 기준 (2026-11-18)
        # 운임은 집운 운임 예측(services/pricing/jiyun_estimate)으로 — 마켓 판매가를 매긴 값과 같게 (2026-11-27)
        from services.pricing import jiyun_estimate as je
        ctx = await je.load_context()
        if p.source_country == "US":
            # 미국(아마존) 상품 (2026-12-14 사용자: "미국거도 다 팔거라") — 쿠팡·네이버 가격 책정을 위안 계산 화면 그대로 쓰도록
            #   원가를 위안 환산값으로 낸다: price_cny = (상품가 $ + 한국행 배송비 $) × 달러 환율 ÷ 위안 환율, 집운 운임 0 (아마존 배송비가 원가에 들어 있음).
            #   카드 환차 보정(×1.015)은 위안 상품처럼 판매가에서 한 번 (FE salePriceFor*). 묶음 판매는 없음 (아마존 배송비가 1개 기준).
            usd_fx = await ExchangeRateService.current_usd()
            from services.pricing import us_set
            await us_set.rule()     # 아마존 운임 규칙 (주문당 기본료, 설정 › 배송)
            cny_fx = Decimal(str(fx["cny_krw"]))
            opts = [_us_option(option_dict(o, p.category, None), o, usd_fx, cny_fx) for o in options]
            bundles = []
        else:
            opts = [je.apply_to(option_dict(o, p.category, measured.get((o.id, 1))), ctx, o.id, 1) for o in options]
            bundles = [je.apply_to(b, ctx, b["option_id"], b["bundle_qty"])
                       for b in await _bundles(p.id, options, p.code, p.category, measured)]
        # 원가(원) · 판매처별 판매가 제안 — 판매처 설정 산식 (2026-12-15). 새 판매처(11번가 …)는 이 값으로 시작한다
        from services.product import sales_channel_service as scs
        chans = await scs.channels()
        cny_rate = Decimal(str(fx["cny_krw"]))
        for row in [*opts, *bundles]:
            if "cost_krw" not in row:
                row["cost_krw"] = _cny_cost_krw(row, cny_rate)
            row["suggested_prices"] = {c.key: scs.suggest_price(c, _channel_cost(c, row, cny_rate, p.source_country))
                                       for c in chans if c.enabled and c.platform_fee_rate is not None}
        if p.source_country == "US":
            from services.pricing.shop_calc import shop_price_us, usd_cost_krw
            for row in opts:      # 자사몰 미국 상품가 = shop_calc 과 같은 값 (달러 원가 × 환율 × 카드 보정, 소수 그대로)
                if row.get("price_usd") and Decimal(row["price_usd"]) > 0 and "shop" in row["suggested_prices"]:
                    row["suggested_prices"]["shop"] = shop_price_us(usd_cost_krw(row["price_usd"], row["ship_usd"], usd_fx, row.get("set_qty"), row.get("item_ship_usd")))
        return {
            "product": product_dict(p),
            "channels": [scs.channel_dict(c) for c in chans],
            # 이 제품의 가격 책정 완료에 꼭 필요한 판매처 (구매 국가별 설정)
            "required_platforms": sorted(scs.required_for(await scs.required_map(), p.source_country)),
            "survey": (
                {"id": survey.id, "code": survey.code, "survey_date": survey.survey_date.isoformat()}
                if survey else None
            ),
            "fx": fx,                                         # 현재 환율 — 원가·배송비 계산에 쓴다
            "options": opts,     # 옵션 + 배송비(위안, 집운 운임 예측)
            "bundles": bundles,  # 묶음 판매 옵션 (제안 + 저장된 것)
            "pricings": await _pricings(
                p.id, survey.id if survey else None, option_ids, list(Platform), fx["cny_krw"]
            ),
        }

    @staticmethod
    async def save(product_id: int, platform: Platform, body: PricingSave) -> dict:
        p = await _get_product(product_id)
        # 미국 상품도 쿠팡·네이버 가격 책정 가능 (2026-12-14) — 원가는 get() 의 위안 환산값(_us_option)
        survey = await alive_surveys().get_or_none(id=body.survey_id, product_id=p.id)
        if not survey:
            raise HTTPException(status_code=400, detail="이 제품의 가격 조사가 아닙니다.")
        seen = set()
        for op in body.option_prices:
            if (op.option_id, op.bundle_qty) in seen:
                raise HTTPException(
                    status_code=400,
                    detail=f"같은 옵션의 판매가가 두 번 들어 있습니다: option_id {op.option_id} 묶음 {op.bundle_qty}",
                )
            seen.add((op.option_id, op.bundle_qty))
        option_ids = set(await alive_options(p.id).values_list("id", flat=True))
        wrong = [op.option_id for op in body.option_prices if op.option_id not in option_ids]
        if wrong:
            raise HTTPException(status_code=400, detail=f"이 제품의 옵션이 아닙니다: option_id {wrong[0]}")
        if body.base_option_id is not None and (body.base_option_id, 1) not in seen:
            raise HTTPException(status_code=400, detail="대표 옵션은 판매가가 있는 이 제품의 옵션이어야 합니다.")

        fields = {
            "survey_id": survey.id,
            "fx_rate": body.fx_rate,
            "fx_date": None,                    # 환율 API 연동 전까지 비움
            "fx_markup_pct": body.fx_markup_pct,
            "platform_fee_rate": body.platform_fee_rate,
            "payment_fee_rate": body.payment_fee_rate,
            "base_option_id": body.base_option_id,
        }
        if body.shipping_fee is not None:      # 더 이상 계산에 안 씀 — 보내면 기록만
            fields["shipping_fee"] = body.shipping_fee
        # 판매처 설정 + 옵션 판매가 전체 교체는 전부 저장되거나 전부 안 되거나
        try:
            async with in_transaction() as conn:
                pr = await (
                    ProductPricing.filter(product_id=p.id, platform=platform).using_db(conn).select_for_update().first()
                )
                if pr:
                    await pr.update_from_dict(fields).save(using_db=conn)
                else:
                    pr = await ProductPricing.create(product_id=p.id, platform=platform, using_db=conn, **fields)
                await OptionPrice.filter(pricing_id=pr.id).using_db(conn).delete()
                if body.option_prices:
                    await OptionPrice.bulk_create(
                        [OptionPrice(pricing_id=pr.id, option_id=op.option_id, bundle_qty=op.bundle_qty,
                                     sale_price=op.sale_price,
                                     listing_group=op.listing_group, is_base=op.is_base)
                         for op in body.option_prices],
                        using_db=conn,
                    )
        except IntegrityError:
            # 같은 판매처 첫 저장이 동시에 두 번 들어와 product+platform unique 에 걸림 → 롤백됨
            raise HTTPException(status_code=409, detail="동시에 저장이 겹쳤습니다. 다시 시도해주세요.")

        base = await _base_survey(p.id)
        option_ids = list(await alive_options(p.id).values_list("id", flat=True)) if base else []
        current_fx = (await ExchangeRateService.current())["cny_krw"]
        pricings = await _pricings(p.id, base.id if base else None, option_ids, [platform], current_fx)
        return pricings[platform.value]


def _channel_cost(c, row: dict, cny_rate: Decimal, source_country: Optional[str]):
    """판매처별 원가 — 마켓은 운임 포함 원가. 자사몰(마켓 아님)은 운임을 장바구니에서 따로 받으므로 상품 원가만 (shop_calc 과 같게).
    미국 상품은 카드 환차 보정을 원가에 한 번 (shop_calc.usd_cost_krw) → 판매가 쪽 보정은 settings 그대로 두되 결과는 shop_price_us 와 같게."""
    if c.is_market:
        return row.get("cost_krw")
    if source_country == "US":
        return row.get("cost_krw")
    if row.get("price_cny") is None:
        return None
    return Decimal(str(row["price_cny"])) * cny_rate


def _cny_cost_krw(row: dict, cny_rate: Decimal) -> Optional[int]:
    """중국 옵션 · 묶음 원가(원) = (위안 + 집운 운임 위안) × 현재 환율. 위안이나 운임을 모르면 None."""
    if row.get("price_cny") is None or row.get("shipping_cny") is None:
        return None
    cny = Decimal(str(row["price_cny"])) + Decimal(str(row["shipping_cny"]))
    return int((cny * cny_rate).quantize(Decimal("1")))


def _us_option(d: dict, o: ProductOption, usd_fx: Decimal, cny_fx: Decimal) -> dict:
    """미국 상품 옵션 — 달러 원가(상품가 + 한국행 배송비)를 위안으로 환산해 price_cny 에, 운임은 0. 달러 값은 그대로 남긴다."""
    from services.product.serializers import money_cny
    from services.pricing import us_set
    usd = us_set.set_cost_usd(o.price_usd, o.ship_usd, o.set_qty, item=o.item_ship_usd)   # 세트 N × (개당 $ + 개당 운임) + 기본료 (us_set.py)
    cost_krw = usd * usd_fx
    return {
        **d,
        "currency": "USD",
        "price_usd": money_cny(o.price_usd), "ship_usd": money_cny(o.ship_usd), "set_qty": o.set_qty or 1,
        "set_freight_usd": money_cny(us_set.set_freight_usd(o.ship_usd, o.set_qty, item=o.item_ship_usd)),
        "item_ship_usd": money_cny(o.item_ship_usd), "item_ship_src": o.item_ship_src,   # 아마존 개당 운임 · 출처 (amazon · estimate · manual)
        "amazon_option2": o.amazon_option2,
        "over_duty_free": us_set.over_duty_free(o.price_usd, o.ship_usd, o.set_qty, o.item_ship_usd),   # 목록통관 면세 한도($200) 넘음 — 표시만
        "cost_krw": int(cost_krw.quantize(Decimal("1"))),
        "price_cny": money_cny(cost_krw / cny_fx) if cny_fx and usd > 0 else None,
        "shipping_cny": money_cny(Decimal("0")),
        "shipping_note": "미국 상품 — 아마존 한국행 배송비를 원가에 포함 (집운 운임 없음), 원가는 달러를 위안으로 환산한 값",
        "over_limit": False,
    }


async def _survey_option(product_id: int, option_id: int) -> ProductOption:
    """이 제품의 살아 있는 옵션만 묶음으로 쓸 수 있다."""
    opt = await ProductOption.get_or_none(id=option_id, product_id=product_id, deleted_at=None)
    if not opt:
        raise HTTPException(status_code=400, detail="이 제품의 옵션이 아닙니다.")
    return opt


class BundleService:
    """묶음 판매 옵션 채택 · 빼기. 판매가는 가격 책정 저장(PUT pricing)으로 따로 넣는다."""

    @staticmethod
    async def adopt(product_id: int, option_id: int, bundle_qty: int, user_id: Optional[int],
                    source: str = "manual") -> dict:
        p = await _get_product(product_id)
        opt = await _survey_option(p.id, option_id)
        d = bundle_option_dict(opt, bundle_qty, category=p.category)
        if d["over_limit"]:
            raise HTTPException(status_code=400, detail="30kg 를 넘어 집운 소형으로 보낼 수 없습니다.")
        row = await ProductBundle.get_or_none(option_id=opt.id, bundle_qty=bundle_qty)
        if row:
            if row.deleted_at is not None:
                row.deleted_at, row.created_by_id, row.source = None, user_id, source
                await row.save()
        else:
            row = await ProductBundle.create(product_id=p.id, option_id=opt.id, bundle_qty=bundle_qty,
                                             source=source, created_by_id=user_id)
        return {"key": d["key"], "adopted": True}

    @staticmethod
    async def drop(product_id: int, option_id: int, bundle_qty: int) -> dict:
        """채택만 푼다. 저장된 판매가는 가격 책정에서 지우고 저장해야 없어진다."""
        await _get_product(product_id)
        row = await ProductBundle.get_or_none(product_id=product_id, option_id=option_id, bundle_qty=bundle_qty,
                                              deleted_at=None)
        if row:
            row.deleted_at = datetime.now(timezone.utc)
            await row.save(update_fields=["deleted_at", "updated_at"])
        return {"key": f"{option_id}x{bundle_qty}", "adopted": False}