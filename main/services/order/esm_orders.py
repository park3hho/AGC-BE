"""G마켓·옥션 주문 — ESM PLUS 주문 엑셀을 MarketOrder 로 넣는다 (2026-12-17, API 키가 나오기 전까지의 대체 경로).

엑셀은 ESM PLUS > 판매 관리 > 신규주문 관리(또는 발송 관리 · 배송현황)의 '엑셀 다운로드'로 받는다.
G마켓 탭 · 옥션 탭을 따로 받아 site 를 지정하는 것이 가장 확실하다 (엑셀 안의 사이트 칸이 없을 때 대비).
화면 칸 이름 (12-17 신규주문 관리 확인): 판매아이디 · 주문일자(결제확인전) · 주문번호 · 구매자명 · 구매자아이디 · 상품번호 · 상품명 ·
수령인명 · 발송마감일 · 발송정책 · 수량 · 옵션 · 판매단가 · 판매금액 · 판매자관리코드 · 판매자상세관리코드 · 구매자 휴대폰 ·
수령인 휴대폰 · 수령인 전화번호 · 수령인 통관정보(인증번호) · 우편번호 · 주소 · 배송시 요구사항 · 배송비 금액 · 배송번호 · 결제일 ·
정산예정금액 · 서비스이용료.
개인정보(이름 · 전화 · 주소 · 통관부호)는 기존 upsert_line 이 암호화해 저장한다. 이 모듈은 값을 출력하지 않는다.
"""
import re
from datetime import datetime, timezone, timedelta

from services.order import order_service as os_
from services.order.pccc import norm_pccc, norm_phone, norm_zip

KST = timezone(timedelta(hours=9))
SITES = ("gmarket", "auction")
# 엑셀을 받은 화면 → 마켓 상태 (order_service.ESM_STAGE 로 단계가 정해진다)
STATUS_BY_SCREEN = {"new": "PAID", "ready": "CONFIRMED", "shipped": "SHIPPING", "delivered": "DELIVERED", "decided": "DECIDED"}


def _pick(row: dict, *names):
    for n in names:
        v = row.get(n)
        if v not in (None, "", "null", "-"):
            return str(v).strip() if not isinstance(v, (int, float)) else (str(int(v)) if float(v).is_integer() else str(v))
    return None


def _money(v) -> int | None:
    if v in (None, ""):
        return None
    s = re.sub(r"[^\d.-]", "", str(v))
    try:
        return int(float(s)) if s else None
    except ValueError:
        return None


def _dt(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=KST) if v.tzinfo is None else v
    s = re.sub(r"\D", "", str(v))
    for fmt, n in (("%Y%m%d%H%M%S", 14), ("%Y%m%d%H%M", 12), ("%Y%m%d", 8)):
        if len(s) >= n:
            try:
                return datetime.strptime(s[:n], fmt).replace(tzinfo=KST)
            except ValueError:
                continue
    return None


def site_of(row: dict, default: str | None) -> str | None:
    """엑셀 줄의 사이트. 사이트 칸이 있으면 그걸 쓰고, 없으면 지정한 기본값."""
    v = _pick(row, "사이트", "사이트구분", "판매사이트", "마켓") or ""
    if "옥션" in v or v.upper().startswith("A"):
        return "auction"
    if "G마켓" in v or "지마켓" in v or v.upper().startswith("G"):
        return "gmarket"
    return default


def parse_row(row: dict, site: str | None, screen: str = "new") -> dict | None:
    """엑셀 한 줄(칸 이름 → 값) → upsert_line 이 받는 줄. 주문번호가 없으면 None."""
    market = site_of(row, site)
    ord_no = _pick(row, "주문번호")
    if market not in SITES or not ord_no:
        return None
    status = STATUS_BY_SCREEN.get(screen, "PAID")
    receiver_phone = norm_phone(_pick(row, "수령인 휴대폰", "수령인휴대폰", "수령인 전화번호"))
    pccc_raw = _pick(row, "수령인 통관정보(인증번호)", "수령인 통관정보", "개인통관고유부호")
    if not pccc_raw:   # 칸 이름이 달라도 P + 숫자 12자리인 값을 찾는다
        pccc_raw = next((str(v).strip() for v in row.values() if isinstance(v, str) and re.match(r"^[Pp]\d{12}$", v.strip())), None)
    opt = _pick(row, "옵션")
    return {
        "market": market, "line_no": ord_no, "order_no": ord_no,
        "ship_unit_no": _pick(row, "배송번호") or ord_no, "market_status": status,
        "confirmed": status != "PAID", "stage": os_.ESM_STAGE.get(status, "received"),
        "ordered_at": _dt(_pick(row, "주문일자(결제확인전)", "주문일자", "주문일")), "paid_at": _dt(_pick(row, "결제일", "결제확인일")),
        "ship_due_at": _dt(_pick(row, "발송마감일")),
        "product_name": (_pick(row, "상품명") or "")[:300], "option_name": opt,
        "seller_code": _pick(row, "판매자관리코드", "판매자상세관리코드"), "market_product_id": _pick(row, "상품번호"),
        "market_option_id": _pick(row, "판매자상세관리코드"),
        "quantity": int(_money(_pick(row, "수량")) or 1), "unit_price": _money(_pick(row, "판매단가")),
        "total_price": _money(_pick(row, "판매금액", "결제금액")),
        "receiver_name": _pick(row, "수령인명") or "", "phone": receiver_phone,
        "contact_phone": norm_phone(_pick(row, "수령인 휴대폰", "수령인 전화번호", "구매자 휴대폰")),
        "zip": norm_zip(_pick(row, "우편번호")), "address": _pick(row, "주소") or "",
        "pccc": norm_pccc(pccc_raw), "otp": None, "raw": row,
    }


def read_table(path: str) -> list[dict]:
    """엑셀(xlsx · xls) 또는 CSV → 칸 이름이 있는 줄 목록. 머리글은 '주문번호' 칸이 있는 첫 줄."""
    rows: list[list] = []
    if path.lower().endswith(".csv"):
        import csv
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.reader(f)]
    elif path.lower().endswith(".xls"):
        import xlrd
        sh = xlrd.open_workbook(path).sheet_by_index(0)
        rows = [sh.row_values(i) for i in range(sh.nrows)]
    else:
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    head = next((i for i, r in enumerate(rows) if any(str(c).strip() == "주문번호" for c in r)), None)
    if head is None:
        raise ValueError("머리글(주문번호 칸)을 못 찾음")
    names = [str(c).strip() for c in rows[head]]
    return [dict(zip(names, r)) for r in rows[head + 1:] if any(c not in (None, "") for c in r)]


async def import_file(path: str, site: str | None, screen: str = "new", dry: bool = False) -> dict:
    """엑셀을 읽어 MarketOrder 로 넣는다. 반환: 개수 요약 (개인정보 없음). 같은 주문번호는 changed/same 으로 처리 (중복 안 생김)."""
    actor = os_.actor_of(None, "esm_excel")
    rows = read_table(path)
    out = {"rows": len(rows), "created": 0, "changed": 0, "same": 0, "skipped": 0, "codes": []}
    for r in rows:
        line = parse_row(r, site, screen)
        if not line:
            out["skipped"] += 1
            continue
        if dry:
            out["same"] += 1
            continue
        res = await os_.upsert_line(line, actor, None)
        out[res] = out.get(res, 0) + 1
    return out
