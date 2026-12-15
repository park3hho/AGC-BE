"""11번가 Open API 클라이언트 (2026-12-15) — 주문 · 클레임 · 문의 · 정산 조회 + 쓰기(발주확인 · 발송처리 · 상품 등록) 함수.

- 베이스 https://api.11st.co.kr/rest · 헤더 openapikey 하나 · 응답 XML(EUC-KR) · 허용 IP 180.231.169.53 (셀러 API 정보에 등록)
- 키 정본 = HQ api-credentials code 'elevenst_openapi' (공개값: 셀러 ID · 헤더 · base / 비밀값: API_KEY). 키·응답 본문은 로그에 남기지 않는다.
- 기간 조회는 최대 7일 (yyyyMMddHHmm). 없으면 result_code 0/-1/500 + '조회된 결과가 없습니다' — 빈 목록으로 본다.
- 등록 안 된 경로는 HTTP 500 + resultCode -997 '등록된 API 정보가 존재하지 않습니다' (12-15 실측으로 경로 확인).
- 쓰기 함수는 ELEVENST_WRITE=1 일 때만 보낸다 (기본 끔). 첫 실주문에서 응답 필드를 확인한 뒤 켠다.
  상품 등록은 '쿠팡 검증 상품만' 규칙(2026-11-30)이 있어 실제 등록은 사람이 정한 뒤에만."""

import asyncio
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from services.hq_client import ELEVENST_OPENAPI, credential_values
from services.order.market_clients import MarketApiError

KST = timezone(timedelta(hours=9))
TIMEOUT = 30
MAX_SPAN = timedelta(days=7) - timedelta(minutes=1)   # 기간 조회 한도 7일
WRITE_ENABLED = os.getenv("ELEVENST_WRITE", "0") == "1"          # 상품 등록 · 수정 · 가격 (일괄 작업 때만 켬)
# 주문 쓰기(발주확인 · 발송처리)는 따로 — 기본 켬 (2026-12-15 사용자 "내가 신경 안 쓰게"). 끄려면 ELEVENST_ORDER_WRITE=0
ORDER_WRITE_ENABLED = os.getenv("ELEVENST_ORDER_WRITE", "1") == "1"
EMPTY_TEXTS = ("조회된 결과가 없습니다", "해당 건이 없습니다", "검색된 대상이 없습니다")

# 주문 목록 경로 — 상태별로 따로 조회한다. 뒤에 있을수록 나중 단계 (같은 줄이 여러 곳에 나오면 뒤엣것이 이긴다)
ORDER_LISTS = (
    ("complete", "PAID"),            # 결제완료 — 발주확인 전
    ("packaging", "PACKAGING"),      # 배송준비중 — 발주확인 뒤
    ("shipping", "SHIPPING"),        # 배송중
    ("completed", "DELIVERED"),      # 배송완료
    ("dlvcompleted", "DECIDED"),     # 판매완료(구매확정)
)
CLAIM_LISTS = (("cancelorders", "CANCEL"), ("returnorders", "RETURN"), ("exchangeorders", "EXCHANGE"))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _flat(el) -> dict:
    """XML 요소 → {이름: 글자}. 자식이 또 자식을 가지면 dict, 같은 이름이 여럿이면 list."""
    out: dict = {}
    for c in el:
        k = _local(c.tag)
        v = _flat(c) if len(c) else (c.text or "").strip()
        if k in out:
            out[k] = out[k] if isinstance(out[k], list) else [out[k]]
            out[k].append(v)
        else:
            out[k] = v
    return out


def _parse(body: bytes):
    try:
        text = body.decode("euc-kr")
    except UnicodeDecodeError:
        text = body.decode("utf-8", "replace")
    text = re.sub(r"^<\?xml[^>]*\?>", "", text.strip())
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        raise MarketApiError("11번가 응답을 읽지 못함 (XML 아님)") from None


def _http(method: str, path: str, key: str, base: str, body: bytes | None = None):
    headers = {"openapikey": key, "Accept": "application/xml"}
    if body is not None:
        headers["Content-Type"] = "text/xml;charset=euc-kr"
    req = urllib.request.Request(base + path, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return _parse(r.read())
    except urllib.error.HTTPError as e:
        try:
            root = _parse(e.read())
            d = _flat(root)
            reason = d.get("resultMessage") or d.get("result_text") or d.get("message") or ""
            code = d.get("resultCode") or d.get("result_code") or ""
        except Exception:
            reason, code = "", ""
        raise MarketApiError(f"HTTP {e.code} {code} {str(reason)[:200]}".strip()) from None
    except urllib.error.URLError as e:
        raise MarketApiError(f"연결 실패 {type(e.reason).__name__}") from None


async def _call(method: str, path: str, body: bytes | None = None):
    public, secrets = await credential_values(ELEVENST_OPENAPI)
    base = (public.get("base") or "https://api.11st.co.kr/rest").rstrip("/")
    return await asyncio.to_thread(_http, method, path, secrets["API_KEY"], base, body)


def _items(root, item_tag: str) -> list[dict]:
    """목록 응답 → 항목 dict 목록. 결과 없음은 빈 목록, 그 밖의 오류 코드는 MarketApiError."""
    rows = [_flat(c) for c in root if _local(c.tag) == item_tag]
    if rows:
        return rows
    d = _flat(root)
    msg = d.get("result_text") or d.get("result_message") or d.get("resultMessage") or ""
    code = str(d.get("result_code") or d.get("resultCode") or "")
    if not msg or any(t in msg for t in EMPTY_TEXTS) or code in ("0", ""):
        return []
    raise MarketApiError(f"11번가 {code} {msg[:200]}")


def windows(since: datetime, until: datetime) -> list[tuple[str, str]]:
    """기간을 7일 안쪽 조각으로 — (yyyyMMddHHmm, yyyyMMddHHmm) KST."""
    out, s = [], since.astimezone(KST)
    u = until.astimezone(KST)
    while s < u:
        e = min(s + MAX_SPAN, u)
        out.append((s.strftime("%Y%m%d%H%M"), e.strftime("%Y%m%d%H%M")))
        s = e
    return out


# ---------------------------------------------------------------- 조회 (읽기 전용)
async def orders(since: datetime, until: datetime) -> list[dict]:
    """상태별 주문 목록을 모두 모은다. 각 항목에 _list(경로)와 _status(AGC 가 붙인 상태)를 붙인다."""
    out = []
    for a, b in windows(since, until):
        for path, status in ORDER_LISTS:
            for it in _items(await _call("GET", f"/ordservices/{path}/{a}/{b}"), "order"):
                out.append({**it, "_list": path, "_status": status})
    return out


async def claims(since: datetime, until: datetime) -> list[dict]:
    """취소 · 반품 · 교환 요청 목록. 각 항목에 _claim(CANCEL·RETURN·EXCHANGE)."""
    out = []
    for a, b in windows(since, until):
        for path, kind in CLAIM_LISTS:
            for it in _items(await _call("GET", f"/claimservice/{path}/{a}/{b}"), "order"):
                out.append({**it, "_claim": kind})
    return out


async def questions(since: datetime, until: datetime, answered: str = "00") -> list[dict]:
    """상품 문의 — answered: 00 전체 · 01 답변완료 · 02 미답변 (일 단위 yyyyMMdd)."""
    out = []
    for a, b in windows(since, until):
        out += _items(await _call("GET", f"/prodqnaservices/prodqnalist/{a[:8]}/{b[:8]}/{answered}"), "productQna")
    return out


async def settlements(date_from: str, date_to: str) -> list[dict]:
    """정산 내역 — yyyyMMdd. 항목 이름은 첫 실데이터에서 확인 (지금은 0건)."""
    root = await _call("GET", f"/settlement/settlementList/{date_from}/{date_to}")
    rows = [_flat(c) for c in root if len(c)]
    return [r for r in rows if r]


async def addresses() -> dict:
    """출고지 · 반품지 주소록 — 상품 등록 때 addrSeqOut · addrSeqIn 에 쓴다."""
    out_ = _items(await _call("GET", "/areaservice/outboundarea"), "inOutAddress")
    in_ = _items(await _call("GET", "/areaservice/inboundarea"), "inOutAddress")
    return {"out": out_, "in": in_}


# ---------------------------------------------------------------- 쓰기 (ELEVENST_WRITE=1 일 때만)
def _guard(what: str) -> None:
    if not WRITE_ENABLED:
        raise MarketApiError(f"11번가 {what}은(는) 아직 꺼져 있음 (ELEVENST_WRITE=0 · 첫 실주문 확인 뒤 켬)")


def _guard_order(what: str) -> None:
    if not ORDER_WRITE_ENABLED:
        raise MarketApiError(f"11번가 {what}은(는) 꺼져 있음 (ELEVENST_ORDER_WRITE=0)")


def _result(root) -> tuple[bool, str]:
    d = _flat(root)
    code = str(d.get("result_code") or d.get("resultCode") or "")
    msg = d.get("result_text") or d.get("result_message") or d.get("resultMessage") or d.get("message") or ""
    return code in ("0", "200"), f"{code} {msg}".strip()


async def confirm(ord_no: str, ord_prd_seq: str, dlv_no: str, add_prd_yn: str = "N", add_prd_no: str = "null") -> tuple[bool, str]:
    """발주확인 — 결제완료 → 배송준비중 (고객 즉시 취소가 막힌다)."""
    _guard_order("발주확인")
    root = await _call("GET", f"/ordservices/reqpackaging/{ord_no}/{ord_prd_seq}/{add_prd_yn}/{add_prd_no}/{dlv_no}")
    return _result(root)


async def send_invoice(dlv_no: str, courier_code: str, invoice_no: str, sent_at: datetime | None = None,
                       method: str = "01") -> tuple[bool, str]:
    """발송처리 — 배송번호(dlvNo) 단위. method 01 = 택배. courier_code = 11번가 택배사 코드."""
    _guard_order("발송처리")
    when = (sent_at or datetime.now(KST)).astimezone(KST).strftime("%Y%m%d%H%M")
    root = await _call("GET", f"/ordservices/reqdelivery/{when}/{method}/{courier_code}/{invoice_no}/{dlv_no}")
    return _result(root)


async def register_product(xml_body: str) -> tuple[bool, str, str | None]:
    """상품 등록 — POST /prodservices/product. 반환 (성공, 메시지, 11번가 상품번호)."""
    _guard("상품 등록")
    root = await _call("POST", "/prodservices/product", xml_body.encode("euc-kr", "replace"))
    d = _flat(root)
    ok, msg = _result(root)
    return ok, msg, d.get("productNo") or None


async def update_product(prd_no: str, xml_body: str) -> tuple[bool, str]:
    """상품 수정 — PUT /prodservices/product/{prdNo}."""
    _guard("상품 수정")
    root = await _call("PUT", f"/prodservices/product/{prd_no}", xml_body.encode("euc-kr", "replace"))
    return _result(root)


async def update_price(prd_no: str, sel_prc: int) -> tuple[bool, str]:
    """판매가만 수정 — GET /prodservices/product/price/{prdNo}/{selPrc} (2026-12-15). 옵션 추가금 · 상품명 · 사진은 그대로."""
    _guard("판매가 수정")
    root = await _call("GET", f"/prodservices/product/price/{prd_no}/{int(sel_prc)}")
    return _result(root)