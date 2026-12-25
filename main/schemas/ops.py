from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def _blank(v):
    if v is None:
        return None
    v = str(v).strip()
    return v or None


class AlertIn(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    kind: str = Field(max_length=30)
    title: str = Field(min_length=1, max_length=200)
    body: Optional[str] = Field(default=None, max_length=4000)
    level: str = "info"
    order_codes: list[str] = Field(default_factory=list, max_length=50)
    target: Optional[str] = Field(default=None, max_length=60)
    source: Optional[str] = Field(default=None, max_length=60)
    reported: bool = False                       # 이 호출 뒤 바로 사용자에게 보고하면 true (new 일 때만 적용)


class AlertPatch(BaseModel):
    resolved: Optional[bool] = None
    reported: Optional[bool] = None


class PackageIn(BaseModel):
    tracking_no: str = Field(min_length=1, max_length=60)
    courier: Optional[str] = Field(default=None, max_length=50)
    status: str = "shipped"                      # shipped · arrived · problem
    shipped_at: Optional[datetime] = None
    arrived_at: Optional[datetime] = None
    last_text: Optional[str] = Field(default=None, max_length=200)
    memo: Optional[str] = Field(default=None, max_length=300)

    @field_validator("tracking_no")
    @classmethod
    def no_spaces(cls, v):
        v = (v or "").replace(" ", "").strip()
        if not v:
            raise ValueError("운송장 번호를 입력해주세요.")
        return v

    @field_validator("courier", "last_text", "memo")
    @classmethod
    def blank(cls, v):
        return _blank(v)


class PackagePatch(BaseModel):
    tracking_no: Optional[str] = Field(default=None, max_length=60)
    courier: Optional[str] = Field(default=None, max_length=50)
    status: Optional[str] = None
    shipped_at: Optional[datetime] = None
    arrived_at: Optional[datetime] = None
    last_text: Optional[str] = Field(default=None, max_length=200)
    memo: Optional[str] = Field(default=None, max_length=300)


class OrderMarkIn(BaseModel):
    """30분 점검 상태 표시 — 네이버 발송지연 요청 시각 · 발송기한 알린 단계."""
    delay_requested_at: Optional[datetime] = None
    deadline_stage: Optional[str] = None         # d3 · d1 · over · "" (지우기)


class BundleNoticeIn(BaseModel):
    note: Optional[str] = Field(default=None, max_length=300)
    notified_at: Optional[datetime] = None       # 비우면 지금
    clear: bool = False                          # true 면 안내 표시 지우기


class JiyunSyncIn(BaseModel):
    """결제용 타오바오 탭에서 받은 집운 JSON 그대로 (consolidationOrderList.json 의 data.secondConsoOrders, orderDetail.json 의 data)."""
    orders: list[dict] = Field(default_factory=list, max_length=200)
    details: dict[str, dict] = Field(default_factory=dict)       # {tradeId: orderDetail data}
    traces: dict[str, str] = Field(default_factory=dict)         # {tradeId: trace_detail.htm 글자}
    health: list[dict] = Field(default_factory=list, max_length=100)   # 호출 기록 [{kind, ok, ret, count, ms}] (2026-12-10, 없으면 무시)

class CnSyncIn(BaseModel):
    """구매 후~집운 창고 입고 전 구간 동기화 (2026-12-10) — 결제용 타오바오 탭의 집운 목록 mtop(待入仓·待发货)을 수집 스크립트가 정리해 넘긴다.
    inbound: 소포 카드 {trade_ids, mail_no, courier, node, desc, detail, eta, normal, dereliction}
    consign: 판매처 미발송 주문 {trade_id, seller}"""
    taken_at: Optional[datetime] = None
    inbound: list[dict] = Field(default_factory=list, max_length=500)
    consign: list[dict] = Field(default_factory=list, max_length=500)
    warehoused: list[dict] = Field(default_factory=list, max_length=500)   # 已入仓待集运(WAIT_COMBINE) 소포 {trade_ids, mail_no, courier, weight} — 창고 입고 확인 (12-10 21시 입고 6건 누락 수정)
    health: list[dict] = Field(default_factory=list, max_length=100)   # 호출 기록 [{kind, ok, ret, count, ms}] (2026-12-10, 없으면 무시)


class TaobaoHealthIn(BaseModel):
    """타오바오 호출 기록 여러 줄 (2026-12-10) — kind: jiyun_list·jiyun_detail·cn_header·cn_inbound·cn_consign·page_open·warning."""
    rows: list[dict] = Field(default_factory=list, max_length=200)
    source: str = Field(default="routine", max_length=10)


class AddrRow(BaseModel):
    i: int = Field(ge=0, le=1000)                # 주소록 화면에서 읽은 행 번호(루틴이 정함)
    name: Optional[str] = Field(default=None, max_length=100)
    zip: Optional[str] = Field(default=None, max_length=20)


class AddrCleanIn(BaseModel):
    rows: list[AddrRow] = Field(default_factory=list, max_length=500)
