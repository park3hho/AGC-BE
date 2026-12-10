from tortoise import fields
from tortoise.models import Model


class TaobaoHealth(Model):
    """타오바오 호출·경고 기록 (2026-12-10 사용자: "너무 자주 호출하지 말라는 신호이니 얼마나 나왔는지 세야 한다").
    수집 코드(cn-sync·jiyun-sync 어댑터)와 루틴이 타오바오를 한 번 부를 때마다 한 줄 — 접속 이상 문구가 몇 번 나왔는지 추이를 본다.
    kind: jiyun_list · jiyun_detail · cn_header · cn_inbound · cn_consign · page_open(물류 화면 열기) · warning(화면에서 접속 이상·슬라이더 만남)."""
    id = fields.IntField(primary_key=True)
    created_at = fields.DatetimeField(auto_now_add=True, index=True)
    kind = fields.CharField(max_length=20, index=True)
    ok = fields.BooleanField(default=True)
    risk = fields.BooleanField(default=False, index=True)          # 접속 이상 문구가 나왔는가 (서버가 키워드로 판정)
    ret_summary = fields.CharField(max_length=80, null=True)       # 응답 ret 문구 앞 80자
    item_count = fields.IntField(null=True)
    elapsed_ms = fields.IntField(null=True)
    source = fields.CharField(max_length=10, default="routine")    # routine · parent · sub
    note = fields.CharField(max_length=200, null=True)

    class Meta:
        table = "taobao_health"