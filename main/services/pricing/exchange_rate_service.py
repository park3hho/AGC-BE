"""위안 환율 — 가격 책정 · 배송비가 같이 쓰는 하나의 값.

하루 1건 (`exchange_rate.date` unique, KST 날짜). "현재 환율" = 날짜 최근 행. 한 건도 없으면 DEFAULT_FX_RATE (200).
- 자동: 매일 오전 9시(KST) 하나은행 고시(안 되면 open.er-api)를 받아 오늘 값으로 저장 (fx_auto_loop).
- 직접 입력: 환율 설정 화면. 그날은 자동으로 덮어쓰지 않는다 ('지금 받아오기'를 누르면 바뀜).
- 저장할 때마다 exchange_rate_log 에 한 줄씩 남긴다 — 추이 그래프는 이 서버 기록만 쓴다 (외부 과거 데이터 안 받음).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from tortoise.exceptions import IntegrityError

from core.pricing_config import (
    DEFAULT_FX_RATE,
    DEFAULT_USD_FX_RATE,
    FX_DAILY_HOUR,
    FX_DAILY_MINUTE,
    FX_RETRY_MAX,
    FX_RETRY_SEC,
    FX_HISTORY_SIZE,
    FX_TREND_DAILY_AFTER_DAYS,
    FX_TREND_MAX_DAYS,
    FxSource,
)
from models.product.pricing import ExchangeRate, ExchangeRateLog
from services.pricing.fx_fetch import fetch_cny_krw, fetch_jpy100_krw, fetch_usd_krw
from utils.code_gen import today_kst

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))


def fx_str(v) -> str:
    """환율은 소수 4자리 문자열 ("200.0000") — price_cny 처럼 소수 오차를 막는다."""
    return format(Decimal(str(v)), ".4f")


def _rate_dict(row: Optional[ExchangeRate]) -> dict:
    if row is None:
        return {"cny_krw": fx_str(DEFAULT_FX_RATE), "date": None, "source": FxSource.DEFAULT.value, "updated_at": None,
                "usd_krw": None, "jpy100_krw": None}
    return {
        "cny_krw": fx_str(row.cny_krw),
        "date": row.date.isoformat(),
        "source": row.source,
        "updated_at": row.updated_at.isoformat(),
        # 달러 · 엔화 (2026-12-13) — 그날 못 받았으면 null (current() 는 값이 있는 가장 최근 날 것으로 채운다)
        "usd_krw": fx_str(row.usd_krw) if row.usd_krw is not None else None,       # 1달러당 원
        "usd_source": row.usd_source,
        "jpy100_krw": fx_str(row.jpy100_krw) if row.jpy100_krw is not None else None,   # 100엔당 원 (1엔 기준 아님)
        "jpy_source": row.jpy_source,
    }


async def _latest_other(field: str, source_field: str) -> dict:
    """달러·엔화 현재값 — 값이 있는 가장 최근 행. 한 번도 못 받았으면 값 null (달러만 DEFAULT_USD_FX_RATE 임시값, source=default)."""
    row = await ExchangeRate.filter(**{f"{field}__not_isnull": True}).order_by("-date", "-id").first()
    if row is None:
        if field == "usd_krw":
            return {"usd_krw": fx_str(DEFAULT_USD_FX_RATE), "usd_date": None, "usd_source": FxSource.DEFAULT.value}
        return {"jpy100_krw": None, "jpy_date": None, "jpy_source": None}
    key = "usd" if field == "usd_krw" else "jpy"
    return {field: fx_str(getattr(row, field)), f"{key}_date": row.date.isoformat(), f"{key}_source": getattr(row, source_field)}


class ExchangeRateService:
    @staticmethod
    async def current() -> dict:
        row = await ExchangeRate.all().order_by("-date", "-id").first()
        out = _rate_dict(row)
        out.update(await _latest_other("usd_krw", "usd_source"))
        out.update(await _latest_other("jpy100_krw", "jpy_source"))
        return out

    @staticmethod
    async def current_rate() -> Decimal:
        """계산용 숫자 — current() 의 cny_krw."""
        return Decimal((await ExchangeRateService.current())["cny_krw"])

    @staticmethod
    async def current_usd() -> Decimal:
        """달러 계산용 숫자 (원/달러) — 값이 있는 가장 최근 날, 한 번도 못 받았으면 DEFAULT_USD_FX_RATE (1,325.5 임시값)."""
        return Decimal((await _latest_other("usd_krw", "usd_source"))["usd_krw"])

    @staticmethod
    async def overview(days: Optional[int] = None) -> dict:
        """현재 환율 + 날짜별 기록(최근 FX_HISTORY_SIZE 일).
        days 를 주면 trend 도 준다 — 최근 days 일 동안 서버가 저장한 기록 (exchange_rate_log, 오래된 → 최근).
        FX_TREND_DAILY_AFTER_DAYS 일보다 길면 하루 마지막 값 하나씩으로 줄인다."""
        rows = await ExchangeRate.all().order_by("-date", "-id").limit(FX_HISTORY_SIZE)
        out = {
            "current": _rate_dict(rows[0] if rows else None),
            "history": [_rate_dict(r) for r in rows],
        }
        if days:
            days = min(days, FX_TREND_MAX_DAYS)
            since = datetime.now(timezone.utc) - timedelta(days=days)
            logs = await ExchangeRateLog.filter(created_at__gte=since).order_by("created_at", "id")
            if days > FX_TREND_DAILY_AFTER_DAYS:
                last_of_day = {}
                for log in logs:
                    last_of_day[log.created_at.astimezone(KST).date()] = log
                logs = list(last_of_day.values())
            out["trend"] = [
                {"at": log.created_at.isoformat(), "cny_krw": fx_str(log.cny_krw), "source": log.source}
                for log in logs
            ]
        return out
    @staticmethod
    async def _upsert_today(cny_krw: Decimal, source: FxSource, observed_at: Optional[str] = None,
                            other: Optional[dict] = None) -> None:
        """other = 같은 날 행에 같이 넣을 달러 · 엔화 칸 (usd_krw · usd_source · jpy100_krw · jpy_source) — 없으면 건드리지 않는다."""
        await ExchangeRateLog.create(cny_krw=cny_krw, source=source.value, observed_at=observed_at)
        day = today_kst()
        other = other or {}
        for _ in range(2):
            row = await ExchangeRate.get_or_none(date=day)
            if row:
                row.cny_krw = cny_krw
                row.source = source.value
                for k, v in other.items():
                    setattr(row, k, v)
                await row.save(update_fields=["cny_krw", "source", *other.keys(), "updated_at"])
                return
            try:
                await ExchangeRate.create(date=day, cny_krw=cny_krw, source=source.value, **other)
                return
            except IntegrityError:
                continue    # 같은 날 첫 저장이 동시에 겹침 → 다시 읽어서 덮어쓴다

    @staticmethod
    async def set_manual(cny_krw: Decimal) -> dict:
        """오늘(KST) 환율을 직접 넣는다. 오늘 값이 이미 있으면 덮어쓴다. 그날은 자동으로 덮어쓰지 않는다."""
        await ExchangeRateService._upsert_today(cny_krw, FxSource.MANUAL)
        return await ExchangeRateService.current()

    @staticmethod
    async def refresh(force: bool) -> dict:
        """환율을 받아와 오늘(KST) 값으로 저장한다 (fx_fetch — 못 받으면 FxFetchError).
        force=False(자동): 오늘 직접 입력한 값이 있으면 그대로 둔다.
        force=True(화면의 '지금 받아오기'): 직접 입력한 값도 받은 값으로 바꾼다."""
        fetched = await fetch_cny_krw()
        other = await ExchangeRateService._fetch_other_rates()   # 달러 · 엔화 — 못 받아도 위안 저장은 그대로
        today = await ExchangeRate.get_or_none(date=today_kst())
        updated = force or not (today and today.source == FxSource.MANUAL.value)
        if updated:
            await ExchangeRateService._upsert_today(
                fetched["cny_krw"], FxSource(fetched["source"]), str(fetched["observed_at"] or "")[:40] or None,
                other["row"],
            )
        elif other["row"] and today:     # 오늘 위안은 직접 입력값 — 달러 · 엔화만 채운다
            for k, v in other["row"].items():
                setattr(today, k, v)
            await today.save(update_fields=[*other["row"].keys(), "updated_at"])
        return {
            "updated": updated,          # False = 오늘 직접 입력한 값이 있어 그대로 둠
            "fetched": {
                "cny_krw": fx_str(fetched["cny_krw"]),
                "source": fetched["source"],
                "observed_at": fetched["observed_at"],
                **other["shown"],
            },
        }

    @staticmethod
    async def _fetch_other_rates(usd: bool = True, jpy: bool = True) -> dict:
        """달러 · 엔화를 받는다. 하나가 실패해도 다른 하나와 위안은 그대로 — row = 저장할 칸, shown = 응답에 보일 값."""
        row, shown = {}, {}
        if usd:
            try:
                r = await fetch_usd_krw()
                row.update(usd_krw=r["usd_krw"], usd_source=r["source"])
                shown.update(usd_krw=fx_str(r["usd_krw"]), usd_source=r["source"])
            except Exception as e:
                logger.warning(f"달러 환율 받기 실패: {type(e).__name__}: {e}")
        if jpy:
            try:
                r = await fetch_jpy100_krw()
                row.update(jpy100_krw=r["jpy100_krw"], jpy_source=r["source"])
                shown.update(jpy100_krw=fx_str(r["jpy100_krw"]), jpy_source=r["source"])
            except Exception as e:
                logger.warning(f"엔화 환율 받기 실패: {type(e).__name__}: {e}")
        return {"row": row, "shown": shown}

    @staticmethod
    async def fill_today_other() -> bool:
        """오늘 행에 달러 · 엔화가 비어 있으면 받아 채운다 (서버 켤 때 — 위안은 이미 받은 날 달러·엔화만 뒤늦게 켠 경우)."""
        today = await ExchangeRate.get_or_none(date=today_kst())
        if today is None or (today.usd_krw is not None and today.jpy100_krw is not None):
            return False
        got = await ExchangeRateService._fetch_other_rates(usd=today.usd_krw is None, jpy=today.jpy100_krw is None)
        for k, v in got["row"].items():
            setattr(today, k, v)
        if got["row"]:
            await today.save(update_fields=[*got["row"].keys(), "updated_at"])
        return bool(got["row"])


def _next_daily_run(now: datetime) -> datetime:
    run = now.replace(hour=FX_DAILY_HOUR, minute=FX_DAILY_MINUTE, second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


async def _refresh_with_retry() -> None:
    """자동 받기 한 번 — 실패하면 FX_RETRY_SEC 뒤 다시, 최대 FX_RETRY_MAX 번. 그래도 안 되면 마지막 저장값으로 계속."""
    for attempt in range(1, FX_RETRY_MAX + 1):
        try:
            r = await ExchangeRateService.refresh(force=False)
            logger.info(
                f"환율 자동 받기: {r['fetched']['cny_krw']} ({r['fetched']['source']})"
                + ("" if r["updated"] else " — 오늘 직접 입력값이 있어 저장 안 함")
            )
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"환율 자동 받기 실패 ({attempt}/{FX_RETRY_MAX}): {type(e).__name__}: {e}")
            if attempt < FX_RETRY_MAX:
                await asyncio.sleep(FX_RETRY_SEC)


async def fx_auto_loop() -> None:
    """매일 FX_DAILY_HOUR:FX_DAILY_MINUTE(KST, 오전 9시)에 오늘 환율을 한 번 받아 저장한다 (main.py lifespan 에서 시작).
    서버가 켜질 때: 오늘 값이 아직 없고, 9시가 지났거나 저장된 환율이 하나도 없으면 바로 받는다
    (9시 전에 켜지면 9시까지 어제 값을 쓴다). 주말·공휴일엔 직전 영업일 고시가 그대로 저장된다."""
    now = datetime.now(KST)
    if not await ExchangeRate.exists(date=now.date()):
        past = (now.hour, now.minute) >= (FX_DAILY_HOUR, FX_DAILY_MINUTE)
        if past or not await ExchangeRate.exists():
            await _refresh_with_retry()
    try:   # 오늘 위안은 있는데 달러 · 엔화가 비어 있으면 (이 기능을 켠 날 등) 채운다
        if await ExchangeRateService.fill_today_other():
            logger.info("오늘 달러 · 엔화 환율 채움")
    except Exception as ex:
        logger.warning(f"달러 · 엔화 채우기 실패: {type(ex).__name__}: {ex}")
    while True:
        now = datetime.now(KST)
        await asyncio.sleep((_next_daily_run(now) - now).total_seconds())
        await _refresh_with_retry()
        try:   # 자사몰 판매가 = 오늘 환율 기준 (2026-11-27, 배송비 별도 전환)
            from services.pricing.shop_calc import apply
            logger.info(f"자사몰 판매가 갱신 {await apply()}")
        except Exception as ex:
            logger.warning(f"자사몰 판매가 갱신 실패: {type(ex).__name__}: {ex}")