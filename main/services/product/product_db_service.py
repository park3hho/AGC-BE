"""데이터베이스 화면 (2026-12-18) — 제품마다 업로드에 쓰는 자료가 있는지, 판매처마다 어디까지 올라갔는지 한 번에.
판정은 services/product/readiness (요건표 core/listing_requirement_config) 하나로만 한다."""
from fastapi import HTTPException
from tortoise import Tortoise

from core.listing_requirement_config import CHANNELS, CHECKS, MATERIALS, REQUIREMENTS, STATES
from services.product import readiness


def _brand(f: dict) -> dict | None:
    b = f.get("brand")
    if not b and not f.get("brand_text"):
        return None
    if not b:
        return {"id": None, "name": None, "text": f["brand_text"]}
    return {
        "id": b["id"], "name": b["name_ko"], "name_zh": b["name_zh"], "name_en": b["name_en"], "text": f.get("brand_text"),
        "tm_office": b["tm_office"], "tm_app_no": b["tm_app_no"], "tm_reg_no": b["tm_reg_no"], "tm_status": b["tm_status"],
        "tm_url": b["tm_source_url"], "coupang_status": b["coupang_status"],
    }


def _brand_brief(f: dict) -> dict | None:
    """목록용 — 이름 · 상표번호 · 출처 기관 · 쿠팡 상태만."""
    b = _brand(f)
    if not b:
        return None
    if not b["id"]:
        return {"id": None, "text": (b["text"] or "")[:40]}
    return {"id": b["id"], "name": b["name"], "tm_no": b["tm_reg_no"] or b["tm_app_no"], "tm_office": b["tm_office"],
            "tm_status": b["tm_status"], "coupang_status": b["coupang_status"]}


def _missing(f: dict) -> list[str]:
    """빠진 자료 코드 (MATERIALS 순서)."""
    b = f.get("brand")
    lack = {
        "link1": not any(x["priority"] == 1 for x in f["links"]),
        "link2": not any(x["priority"] > 1 for x in f["links"]),
        "price": f["options"] == 0 or f["priced"] < f["options"],
        "cost": f["costed"] == 0,
        "brand": not b,
        "tm": not (b and (b["tm_app_no"] or b["tm_reg_no"])),
        "barcode": f["options"] == 0 or f["barcodes"] < f["options"],
        "notice": bool(f["notice_missing"]),
        "detail": f["detail_status"] != "approved",
        "measure": f["measured"] == 0,
    }
    return [k for k in MATERIALS if lack[k]]


def _channel(key: str, f: dict) -> dict:
    """판매처 한 칸 — 빈 값은 빼서 보낸다 (제품 1,000개 넘는 목록이라 응답을 작게)."""
    r = readiness.evaluate(key, f)
    return {k: v for k, v in r.items() if k == "state" or v}


def _item(f: dict, full: bool = False) -> dict:
    first = next((x for x in f["links"] if x["priority"] == 1), f["links"][0] if f["links"] else None)
    return {
        "id": f["id"], "code": f["code"], "title_ko": f["title_ko"], "title_cn": f["title_cn"], "photo_url": f["photo_url"],
        "country": f["source_country"], "platform": f["source_platform"],
        # 목록에는 1순위 링크와 차순위 개수만 — 전체는 상세(full)에서
        "link": {"url": first["url"], "platform": first["platform"], "shop": first["shop"], "survey_id": first["survey_id"]} if first else None,
        "link_count": len(f["links"]),
        **({"links": f["links"]} if full else {}),
        "options": f["options"], "priced": f["priced"], "price": f["price_range"],
        "costed": f["costed"], "cost_diff_pct": f["cost_diff_pct"],
        "last_cost_at": f["last_cost_at"].isoformat() if f["last_cost_at"] else None,
        "barcodes": f["barcodes"], "measured": f["measured"],
        "brand": _brand(f) if full else _brand_brief(f), "detail": f["detail_status"], "notice_missing": f["notice_missing"],
        "missing": _missing(f),
        "channels": {k: _channel(k, f) for k in readiness.CHANNEL_KEYS},
    }


_SCRIPT_ONLY = {   # 스크립트만 아는 요건 — 계산 대신 스크립트가 남긴 제외 사유(listing_block)로 보인다
    "coupang": ("카테고리 필수 속성 (수량 · 개당 중량/용량 · 선물세트 구성품)", "공식 브랜드 = 브랜드 ID + 바코드(GTIN)", "대표 사진 500px 이상"),
    "11st": ("카테고리 (음료 · 과자 외 식품 미정)", "출고지 · 반품지 주소 번호"),
    "esm": ("카테고리 매핑", "대표 사진 600px 이상 · 2MB 이하", "음식 카테고리 옵션 = 옵션마다 개별 상품"),
}


def _definition(key: str) -> dict:
    """판매처 등록 요건 정의 — 화면 '등록 요건' 목록. needs = 계산하는 요건(사유 글), script = 스크립트 판정 요건."""
    req = REQUIREMENTS[key]
    extra = [CHECKS[k] for ks in (req.get("needs_by_country") or {}).values() for k in ks]
    return {
        "countries": list(req["countries"]),
        "needs": [CHECKS[k] for k in req["needs"]] + extra,
        "soft": [CHECKS[k] for k in req["soft"]],
        "script": list(_SCRIPT_ONLY.get(key, ())),
    }


class ProductDbService:
    @staticmethod
    async def overview() -> dict:
        """제품 전체 — 자료 유무 · 판매처별 상태 · 묶음 수."""
        items = [_item(f) for f in (await readiness.facts()).values()]
        counts = {
            "total": len(items),
            "missing": {k: sum(1 for it in items if k in it["missing"]) for k in MATERIALS},
            "channels": {c["key"]: {s: sum(1 for it in items if it["channels"][c["key"]]["state"] == s) for s in STATES}
                         for c in CHANNELS},
        }
        return {
            "items": items, "counts": counts,
            "channels": [{"key": c["key"], "label": c["label"], **_definition(c["key"])} for c in CHANNELS],
            "materials": [{"key": k, "label": v} for k, v in MATERIALS.items()],
            "states": [{"key": k, "label": v} for k, v in STATES.items()],
        }

    @staticmethod
    async def detail(product_id: int) -> dict:
        """제품 1개 — 옵션별 기록가 · 실매입가 · 바코드, 매입 링크별 가격, 판매처별 올린 상품과 사유."""
        f = (await readiness.facts([product_id])).get(product_id)
        if not f:
            raise HTTPException(status_code=404, detail="제품을 찾을 수 없습니다.")
        conn = Tortoise.get_connection("default")
        options = await conn.execute_query_dict(
            """select o.id, o.option1, o.option2, o.price_cny, o.price_usd, o.ship_usd, o.barcode,
                      o.last_cost, o.last_cost_currency, o.last_cost_at, o.last_purchase_id,
                      (select count(*) from option_measure m where m.option_id = o.id and m.deleted_at is null) measures
               from product_option o where o.product_id = $1 and o.deleted_at is null order by o.sort, o.id""", [product_id])
        seen = await conn.execute_query_dict(
            """select p.survey_id, p.option_id, p.price_cny, p.price_usd from price_survey_price p
               join price_survey s on s.id = p.survey_id where s.product_id = $1 and s.deleted_at is null""", [product_id])
        by_survey: dict[int, dict] = {}
        for r in seen:
            by_survey.setdefault(r["survey_id"], {})[r["option_id"]] = (
                {"currency": "USD", "price": float(r["price_usd"])} if r["price_usd"] is not None
                else {"currency": "CNY", "price": float(r["price_cny"])})
        blocks = await conn.execute_query_dict(
            "select platform, option_key, reason, detail, source, seen_at from listing_block where product_id = $1 order by id",
            [product_id])
        it = _item(f, full=True)
        it["links"] = [{**x, "prices": by_survey.get(x["survey_id"], {})} for x in f["links"]]
        it["option_rows"] = [{
            "id": o["id"], "option1": o["option1"], "option2": o["option2"],
            "price": ({"currency": "USD", "price": float(o["price_usd"])} if o["price_usd"] is not None
                      else {"currency": "CNY", "price": float(o["price_cny"])} if o["price_cny"] else None),
            "barcode": o["barcode"], "measures": o["measures"],
            "last_cost": float(o["last_cost"]) if o["last_cost"] is not None else None,
            "last_cost_currency": o["last_cost_currency"],
            "last_cost_at": o["last_cost_at"].isoformat() if o["last_cost_at"] else None,
            "last_purchase_id": o["last_purchase_id"],
        } for o in options]
        it["listings"] = f["listings"]
        it["prices"] = f["prices"]
        it["blocks"] = [{**b, "seen_at": b["seen_at"].isoformat() if b["seen_at"] else None} for b in blocks]
        it["exports"] = sorted(f["exports"])
        return it
