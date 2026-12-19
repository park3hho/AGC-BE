"""G마켓·옥션 엑셀 일괄등록 파일 생성 (2026-12-17).

사용:
  python scripts/market/esm_bulk.py prep            # 11번가 등록분 전체를 ESM 행으로 변환해 prep.json 저장 (제외 사유 포함)
  python scripts/market/esm_bulk.py build 1 [N]     # prep.json 에서 미등록 상품 N개(기본 500)로 배치 1 엑셀 생성
  python scripts/market/esm_bulk.py mark 1 [실패 상품명...]   # 배치 1 을 esm_sent.json 장부에 기록 (업로드 결과 확인 후)
- 11번가 elevenst_listing.full_preview 의 이름·가격·이미지·옵션을 그대로 쓴다. 가격 = 11번가와 같음.
- 양식 = ESM 일괄등록 '일반배송 상품' 양식, 8행부터. 발송정책 코드는 문자 '-202'(해외발송/관부가세 포함)로 입력해야 통과.
- 이미지는 한 변 600px 이상만. 옵션 가격 열이 양식에 없어서 옵션끼리 가격이 다른 상품은 제외(사유 기록).
"""
import asyncio, json, re, sys
from pathlib import Path
import openpyxl
import xlrd
from tortoise import Tortoise

sys.path.insert(0, "/app")
from database import TORTOISE_ORM
from services.product import elevenst_listing as el

D = Path("/private/market/esm")
TEMPLATE = D / "template_basic.xlsx"
CATXLS = D / "category.xls"
SENT = D.parent / "esm_sent.json"
ST_SENT = D.parent / "st_sent.json"
PREP = D / "prep.json"
PREPOPT = D / "prepopt.json"
SELLER_ID = "kkjjww1102"
ESM_NAME_SUBS = {"토르티야": "또띠아"}   # ESM 상품명 금칙어 (토르티, 2026-12-18)
ORIGIN_CODE = {"중국": 174, "미국": 68}   # ESM 원산지 코드표(원산지목록.xls): 중국 174 · 미국 68 (2026-12-18 확인)
PILOT = {142, 460, 123}
BANNED_PIDS = {872: "치이카와 마켓 등록 금지", 581: "비식품 혼합 선물세트", 582: "비식품 혼합 선물세트", 584: "비식품 혼합 선물세트"}
for _p in (464, 466, 467, 468, 470, 471, 472, 473, 475, 476, 477, 478, 479, 480, 481, 483, 484, 486, 487, 488):
    BANNED_PIDS[_p] = "낱개 복사본 삭제 (사용자 12/18)"
OPT_NAME = "구성"
CODES = {
    "ship_place": 100182791, "ship_fee_no": 1001440805, "return_addr": 100830985,
    "send_policy": "-202", "courier": 10013, "goods_group": 21, "notice_tpl": 252827, "origin_cn": 174, "origin_us": 68,
}
COL = {
    "site": "B", "aid": "C", "gid": "D", "name": "E", "esm_cat": "K", "a_cat": "L", "g_cat": "M",
    "period": "N", "a_price": "O", "g_price": "P", "a_stock": "U", "g_stock": "V",
    "opt_type": "W", "opt_name": "X", "opt_vals": "Y",
    "img": "Z", "img_add": "AA", "html": "AB", "ship_method": "AD", "ship_place": "AE", "ship_fee_no": "AF",
    "return_addr": "AG", "a_policy": "AH", "g_policy": "AI", "courier": "AJ", "return_fee": "AK",
    "goods_group": "AL", "notice_tpl": "AM", "cert_child": "AN", "cert_elec": "AQ", "par_elec": "AT",
    "cert_life": "AU", "par_life": "AX", "cert_chem": "AY", "origin_type": "BA", "origin_area": "BB",
    "origin_code": "BC", "origin_multi": "BD", "adult": "BJ", "vat": "BK",
}
C = {
    "cola": "00030002000300030001", "fruit_soda": "00030002000300030004", "icetea": "00030002000300030005", "soda": "00030002000300030006",
    "orange": "00030002000300040001", "grape": "00030002000300040003", "apple": "00030002000300040004", "mango": "00030002000300040005",
    "grapefruit": "00030002000300040006", "plum": "00030002000300040007", "pear": "00030002000300040008", "peach": "00030002000300040009",
    "coconut": "00030002000300040010", "pineapple": "00030002000300040011", "blueberry": "00030002000300040012", "strawberry": "00030002000300040014",
    "lemon": "00030002000300040016", "aloe": "00030002000300040017", "tomato": "00030002000300040018", "mixjuice": "00030002000300040020",
    "ade": "00030002000300040021", "juice": "00030002000300040022", "yuja": "00030002000300040025",
    "ion": "00030002000300060001", "energy": "00030002000300060003",
    "milk_bev": "00030002000300070005", "soy": "00030002000300080001", "soy_mix": "00030002000300080002",
    "coffee_bev": "00030002000300090001", "cocoa_bev": "00030002000300090002",
    "t_green": "00030002000300100001", "t_oolong": "00030002000300100007", "t_fruit": "00030002000300100008",
    "t_black": "00030002000300100009", "t_mix": "00030002000300100015", "t_etc": "00030002000300100016",
    "water": "00030002000300010000", "sparkling": "00030002000300020000",
    "cof_mix": "00030002000400010002", "cof_bean": "00030002000400010004", "cof_cap": "00030002000400010005", "cof_drip": "00030002000400010008",
    "tea_etc": "00030002000400030020",
    "cookie": "00030002002300010000", "snack": "00030002002300020000", "pie": "00030002002300040000",
    "cereal": "00030002002300070000", "choco": "00030002002400010000", "candy": "00030002002400020000", "jelly": "00030002002400030000",
    "pudding": "00030002002400040000", "gum": "00030002002400060000", "marsh": "00030002002400100000",
    "dried_fruit": "00030002000500030015", "nuts": "00030002000500060014",
}


for _k in ("pear", "peach", "coconut", "pineapple", "strawberry", "lemon", "mixjuice", "yuja"):
    C[_k] = C["juice"]
C["soy"] = C["soy_mix"] = "00030002000300080000"
C["coffee_bev"] = C["cocoa_bev"] = "00030002000300090000"
C["t_oolong"] = C["t_fruit"] = C["t_mix"] = C["t_etc"]
C["cof_drip"] = C["cof_mix"]
C["pudding"] = C["jelly"]
C["marsh"] = C["candy"]
def map_category(title: str) -> str | None:
    """상품명 키워드로 ESM 카테고리 결정. 못 정하면 None (제외 목록)."""
    t = title or ""

    def has(p):
        return re.search(p, t)
    # 2026-12-18: 오분류 보정 (음료 단서 없는 상품은 식품류·잎차·인스턴트로 먼저 거른다)
    bev = has(r"\d+\s*ml|\d(\.\d)?\s*L\b|음료|\d+\s*(병|캔|팩)(?!입)")
    if has(r"포키|페조이|비스코") and not bev:
        return C["cookie"]
    if has(r"러스크|케이크") and not bev:
        return C["cookie"]
    if has(r"웨하스") and not has(r"로쉐|페레로"):
        return C["cookie"]
    if has(r"과자 ?(선물|세트)") and not has(r"오레오|쿠키|비스킷"):
        return C["snack"]
    if has(r"쿠키|비스킷|오레오") and not has(r"\d+\s*ml|\d(\.\d)?\s*L\b|음료"):
        return C["cookie"]
    if has(r"감초"):
        return C["candy"]
    if has(r"과일 ?(롤|스트립)|프루트 ?크런치") and not bev:
        return C["dried_fruit"]
    if has(r"초코파이|크림 파이|코코아 파이") and not bev:
        return C["pie"]
    if has(r"곤약|라탸오|솽솽통") and not has(r"젤리|구미"):
        return C["snack"]
    if has(r"커피콩 ?캔디|토피|리시탕"):
        return C["candy"]
    if has(r"말랭이") and not bev:
        return C["dried_fruit"]
    if has(r"두유 ?분말"):
        return C["soy"]
    if has(r"알칼리수|알카라인"):
        return C["water"]
    if has(r"곡물 ?음료|현미 ?음료"):
        return C["soy_mix"]
    # 2026-12-17: 음료·커피·차 상품은 과자 키워드(차파이의 '파이', 동결건조의 '건조', 사탕귤의 '사탕' 등)보다 먼저 본다
    drink = has(r"\d+\s*ml|\d(\.\d)?\s*L\b|음료|커피|냉침차|티백|탄산수|밀크티|차 분말")
    if drink:
        return map_drink(t)
    if has(r"젤리|구미|곤약"):
        return C["jelly"]
    if has(r"푸딩"):
        return C["pudding"]
    if has(r"초콜릿|초코|로쉐|쇼콜"):
        return C["choco"]
    if has(r"캔디|사탕|롤리팝"):
        return C["candy"]
    if has(r"껌"):
        return C["gum"]
    if has(r"마시멜로"):
        return C["marsh"]
    if has(r"쿠키|비스킷|오레오|크래커|웨하스"):
        return C["cookie"]
    if has(r"파이|타르트"):
        return C["pie"]
    if has(r"감자칩|스낵|간식|팝콘|쌀과자|과자|프링글스|레이즈|왕왕|칩 "):
        return C["snack"]
    if has(r"매실 ?과자|비파|말림|건조|말린|건과"):
        return C["dried_fruit"]
    if has(r"시리얼|오트밀|그래놀라"):
        return C["cereal"]
    if has(r"견과"):
        return C["nuts"]
    return map_drink(t)


def map_drink(t: str) -> str | None:
    def has(p):
        return re.search(p, t)
    bev = has(r"\d+\s*ml|\d(\.\d)?\s*L\b|음료|\d+\s*(병|캔|팩)(?!입)")
    if has(r"커피") and not bev and not has(r"캡슐|드립백|원두|홀빈") and has(r"농축액|커피액|\d+\s*(스틱|알|봉|잔)|3in1|1\+2"):
        return C["cof_mix"]
    if not bev and not has(r"커피") and has(r"[가-힣]차(?![가-힣])|티백|보이|말차|우롱"):
        return C["tea_etc"]
    if has(r"원두|홀빈"):
        return C["cof_bean"]
    if has(r"캡슐"):
        return C["cof_cap"]
    if has(r"드립백"):
        return C["cof_drip"]
    if has(r"인스턴트|동결건조|커피믹스|프림|커피 ?스틱"):
        return C["cof_mix"]
    if has(r"티백|분말|가루|파우더"):
        return C["tea_etc"]
    if has(r"생수|광천수"):
        return C["water"]
    if has(r"콜라(?!보)"):
        return C["cola"]
    if has(r"탄산수|스파클링 ?워터"):
        return C["sparkling"]
    if has(r"전해질|일렉트롤라이트|이온|게토레이|파워에이드|스포츠 ?(음료|드링크)"):
        return C["ion"]
    if has(r"에너지"):
        return C["energy"]
    if has(r"두유|콩 ?음료|통콩"):
        return C["soy"]
    if has(r"코코넛 ?밀크|식물성|아몬드 ?밀크|귀리|오트 ?음료|단백 ?음료"):
        return C["soy_mix"]
    if has(r"밀크티|우유|요거트|요구르트|유산균|락토"):
        return C["milk_bev"]
    if has(r"커피|라떼|아메리카노|콜드브루"):
        return C["coffee_bev"]
    if has(r"코코아|핫초코"):
        return C["cocoa_bev"]
    if has(r"우롱"):
        return C["t_oolong"]
    if has(r"레몬티|아이스티"):
        return C["icetea"]
    if has(r"홍차"):
        return C["t_black"]
    if has(r"녹차|자스민|재스민|말차|벽라춘|룽징|용정"):
        return C["t_green"]
    if has(r"과실차|과일차|차파이|차π"):
        return C["t_fruit"]
    if has(r"량차|양차|혼합차|전통|국화|보리차|옥수수차|결명자|오미자"):
        return C["t_mix"]
    if has(r"(^|\s)차(\s|$)|냉침차|차음료|침차"):
        return C["t_etc"]
    if has(r"탄산|소다|에일|사이다|스프라이트|환타"):
        if has(r"과즙|과일|오렌지|귤|포도|복숭아|리치|파인애플"):
            return C["fruit_soda"]
        return C["soda"]
    if has(r"에이드"):
        return C["ade"]
    if has(r"코코넛 ?워터|코코넛"):
        return C["coconut"]
    for pat, key in (
        (r"오렌지|귤|감귤", "orange"), (r"포도", "grape"), (r"사과", "apple"), (r"망고", "mango"),
        (r"자몽", "grapefruit"), (r"매실", "plum"), (r"배주스|리즈솽", "pear"), (r"복숭아|백도", "peach"),
        (r"파인애플", "pineapple"), (r"블루베리", "blueberry"), (r"딸기", "strawberry"), (r"레몬", "lemon"),
        (r"알로에", "aloe"), (r"토마토", "tomato"), (r"유자", "yuja"),
    ):
        if has(pat):
            return C[key]
    if has(r"주스|음료|과즙|과육|리치|수용"):
        return C["juice"]
    return None


def site_codes_map() -> dict:
    s = xlrd.open_workbook(str(CATXLS)).sheet_by_index(0)
    m = {}
    for r in range(1, s.nrows):
        v = s.row_values(r)
        e = m.setdefault(str(v[3]), ["", ""])
        if v[2] == "A옥션":
            e[0] = str(v[4])
        elif v[2] == "G마켓":
            e[1] = str(v[4])
    return m


def load_sent() -> dict:
    return json.loads(SENT.read_text(encoding="utf-8")) if SENT.exists() else {}


async def prep():
    from services.order import elevenst_client as ec

    async def _addr():
        return {"out": [{"addrSeq": "1"}], "in": [{"addrSeq": "2"}]}
    ec.addresses = _addr
    await Tortoise.init(config=TORTOISE_ORM)
    st = json.loads(ST_SENT.read_text(encoding="utf-8"))
    sent = load_sent()
    codes = site_codes_map()
    rows, excl = [], []
    retry = "--retry" in sys.argv
    keep_rows, only = [], None
    if retry and PREP.exists():   # 이전 결과 유지, '카테고리 매핑 불확실' 제외분만 다시 시도
        old = json.loads(PREP.read_text(encoding="utf-8"))
        keep_rows = old["rows"]
        excl = [e for e in old["excluded"] if e["reason"] != "카테고리 매핑 불확실"]
        only = {e["pid"] for e in old["excluded"] if e["reason"] == "카테고리 매핑 불확실"}
        rows = list(keep_rows)
    # 2026-12-18 사용자: G마켓·옥션은 11번가·쿠팡 등록과 무관 — 상세 승인된 중국 상품 전부가 대상
    from models.product.detail_page import DetailPage
    from models.product.product import Product
    appr = set(await DetailPage.filter(status="approved").values_list("product_id", flat=True))
    st = {str(i): 1 for i in await Product.filter(id__in=list(appr), deleted_at=None, source_country__in=__import__("os").environ.get("ESM_COUNTRY", "CN,US").split(",")).values_list("id", flat=True)}
    for k in sorted(st, key=int):
        if only is not None and int(k) not in only:
            continue
        pid = int(k)
        if pid in PILOT or str(pid) in sent or any(k.startswith(f"{pid}:") for k in sent):
            continue
        if pid in BANNED_PIDS:
            excl.append({"pid": pid, "reason": BANNED_PIDS[pid]}); continue
        try:
            r = await el.full_preview(pid)
        except Exception as e:
            excl.append({"pid": pid, "reason": f"미리보기 오류 {type(e).__name__}"}); continue
        if not r.get("ok"):
            excl.append({"pid": pid, "reason": f"미리보기 불가 {r.get('reason')}"}); continue
        d, name = r["data"], r["name"]
        for _k, _v in ESM_NAME_SUBS.items():
            name = name.replace(_k, _v)
        if not d["detail_images"]:
            excl.append({"pid": pid, "name": name, "reason": "승인된 상세 이미지 없음"}); continue
        esm = map_category(name)
        if not esm or esm not in codes or not all(codes[esm]):
            excl.append({"pid": pid, "name": name, "reason": "카테고리 매핑 불확실"}); continue
        imgs = [u for u in d["images"] if el._img_ok(u, 600)]
        if not imgs:
            excl.append({"pid": pid, "name": name, "reason": "600px 이상 이미지 없음"}); continue
        opts = d["options"]
        if opts and any(o["add"] != 0 for o in opts):
            excl.append({"pid": pid, "name": name, "reason": "옵션 가격 차 있음(양식에 옵션가 열 없음)", "opts": len(opts)}); continue
        if not ORIGIN_CODE.get(d.get("origin")):
            excl.append({"pid": pid, "name": name, "reason": "원산지 코드 없음"}); continue
        if not opts and not (10000 <= d["price"] < 150000):
            excl.append({"pid": pid, "name": name, "reason": "판매가 1만 미만 또는 15만 이상", "price": d["price"]}); continue
        a, g = codes[esm]
        rows.append({
            "pid": pid, "name": name, "esm_cat": esm, "a_cat": a, "g_cat": g, "price": d["price"], "imgs": imgs[:4],
            "html": "".join(f'<img src="{u}" style="display:block;max-width:860px;width:100%">' for u in d["detail_images"]),
            "return_fee": d["return_fee"], "origin": ORIGIN_CODE.get(d.get("origin"), 0),
            "opts": [re.sub(r"[,\n]", " ", el.opt_value(o["name"]))[:50] for o in opts] if opts else [],
        })
    PREP.write_text(json.dumps({"rows": rows, "excluded": excl}, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print("PREP rows", len(rows), "excluded", len(excl))
    print(dict(Counter(e["reason"] for e in excl)))
    await Tortoise.close_connections()


def opt_title(base: str, ob, all_opts) -> str:
    """옵션 1개짜리 상품명 = 원 상품명(맛 목록 괄호는 뺌) + 규격 + 이 옵션의 맛. 100바이트."""
    def _toks(t):
        return {w for w in el._clean(el.strip_cn(t or "")).split() if len(w) >= 2}
    opt_words = set()
    for o in all_opts:
        opt_words |= _toks(o["name"].split(" / ")[0])
    b = el.strip_cn(re.sub(r"^\s*\[[^\]]*\]\s*", "", base or ""))
    def _drop(m):
        return " " if any(t in w or w in t for t in _toks(m.group(0)) for w in opt_words) else m.group(0)
    b = re.sub(r"\([^)]*\)", _drop, b)
    b = el._clean(b)
    flavor = el._clean(re.sub(r"\([^)]*\)", " ", el.strip_cn(ob.option1 or "")))
    if not flavor:
        flavor = el._clean(ob.option1 or "")
    spec = el.spec_text(ob) or ""
    if spec and el._SPEC_RE.search(b):
        spec = ""
    seen = set(b.split())
    fw = []
    for w in flavor.split():
        if w not in seen:
            fw.append(w); seen.add(w)
    tail = " ".join(x for x in [spec, " ".join(fw)] if x)
    room = 100 - len(tail.encode("euc-kr", "replace")) - 1
    out = el.cut_bytes(b, max(room, 30))
    return el.cut_bytes(el.st_name((out + " " + tail).strip()), 100)

async def prep_opt():
    """옵션 상품을 옵션마다 별도 단일 상품 행으로 변환 (2026-12-17 사용자 지시). 이름·가격·이미지는 옵션별."""
    from services.order import elevenst_client as ec
    from models.product.product import Product
    from models.product.price_survey import ProductOption

    async def _addr():
        return {"out": [{"addrSeq": "1"}], "in": [{"addrSeq": "2"}]}
    ec.addresses = _addr
    await Tortoise.init(config=TORTOISE_ORM)
    old = json.loads(PREP.read_text(encoding="utf-8"))
    sent = load_sent()
    codes = site_codes_map()
    pids = sorted({r["pid"] for r in old["rows"] if len(r["opts"]) > 1} | {e["pid"] for e in old["excluded"] if str(e["reason"]).startswith("옵션 가격 차")})
    rows, excl, used = [], [], set()
    for pid in pids:
        try:
            r = await el.full_preview(pid)
            p = await Product.get(id=pid)
        except Exception as e:
            excl.append({"pid": pid, "reason": f"미리보기 오류 {type(e).__name__}"}); continue
        if not r.get("ok"):
            excl.append({"pid": pid, "reason": f"미리보기 불가 {r.get('reason')}"}); continue
        d, pname = r["data"], r["name"]
        esm = map_category(pname)
        if not esm or esm not in codes or not all(codes[esm]):
            excl.append({"pid": pid, "name": pname, "reason": "카테고리 매핑 불확실"}); continue
        if not d["detail_images"]:
            excl.append({"pid": pid, "name": pname, "reason": "승인된 상세 이미지 없음"}); continue
        main = [u for u in d["images"] if el._img_ok(u, 600)]
        a, g = codes[esm]
        html = "".join(f'<img src="{u}" style="display:block;max-width:860px;width:100%">' for u in d["detail_images"])
        for o in d["options"]:
            try:
                oid = int(str(o["sku"]).rsplit("-", 1)[1])
            except Exception:
                excl.append({"pid": pid, "name": pname, "reason": "옵션 id 해석 실패"}); continue
            key = f"{pid}:{oid}"
            if key in sent:
                continue
            price = d["price"] + o["add"]
            if price < 10000 or price >= 150000:
                excl.append({"pid": pid, "key": key, "name": pname, "reason": "옵션 가격 1만 미만 또는 15만 이상", "price": price}); continue
            ob = await ProductOption.get(id=oid)
            nm = opt_title(p.title_ko or p.title_cn, ob, d["options"])
            if nm in used and ob.option2:
                o2 = el._clean(el.strip_cn(ob.option2))
                nm = el.cut_bytes(el.cut_bytes(nm, 100 - len(o2.encode("euc-kr", "replace")) - 1) + " " + o2, 100) if o2 not in nm else nm
            n = 2
            base_nm = nm
            while nm in used:
                nm = el.cut_bytes(base_nm, 96) + f" {n}"; n += 1
            used.add(nm)
            photo = ob.photo_url or ""
            if photo and not photo.startswith("http"):
                photo = el.FILES_BASE + photo
            imgs = list(main[:4])
            if photo and el._img_ok(photo, 600):
                imgs = [photo] + [u for u in main if u != photo][:3]
            if not imgs:
                excl.append({"pid": pid, "key": key, "name": nm, "reason": "600px 이상 이미지 없음"}); continue
            rows.append({"pid": pid, "key": key, "oid": oid, "code": f"{p.code}-{oid}", "name": nm, "esm_cat": esm, "a_cat": a, "g_cat": g,
                         "price": price, "imgs": imgs, "html": html, "return_fee": d["return_fee"], "opts": [], "origin": ORIGIN_CODE.get(d.get("origin"), 0),
                         "opt_photo": bool(photo and el._img_ok(photo, 600))})
    PREPOPT.write_text(json.dumps({"rows": rows, "excluded": excl}, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print("PREPOPT rows", len(rows), "excluded", len(excl), "with option photo", sum(1 for r in rows if r["opt_photo"]))
    print(dict(Counter(e["reason"] for e in excl)))
    await Tortoise.close_connections()

def build(batch: int, n: int, only_opts: bool = False, src: Path = PREP):
    data = json.loads(src.read_text(encoding="utf-8"))
    sent = load_sent()
    import os
    if os.environ.get("ESM_RECAT"):   # 재분류 재등록: 장부 무시
        sent = {}
    rows = [r for r in data["rows"] if r.get("key", str(r["pid"])) not in sent and len(r["opts"]) <= 1]   # 옵션 상품은 음식 카테고리에 허용 옵션명이 없어 제외
    if only_opts == "mix":   # 시험: 옵션 상품 우선 섞기
        o = [r for r in rows if len(r["opts"]) > 1][: n // 2]
        s = [r for r in rows if len(r["opts"]) <= 1][: n - len(o)]
        rows = o + s
    else:
        rows = rows[:n]
    wb = openpyxl.load_workbook(str(TEMPLATE))
    ws = wb.worksheets[0]
    out = []
    for i, r in enumerate(rows):
        row = 8 + i
        vals = {
            "site": "옥션/G마켓", "aid": SELLER_ID, "gid": SELLER_ID, "name": r["name"],
            "esm_cat": r["esm_cat"], "a_cat": r["a_cat"], "g_cat": r["g_cat"], "period": "90",
            "a_price": r["price"], "g_price": r["price"], "a_stock": 99, "g_stock": 99,
            "img": r["imgs"][0], "img_add": ",".join(r["imgs"][1:]) or None, "html": r["html"],
            "ship_method": "일반택배", "ship_place": CODES["ship_place"], "ship_fee_no": CODES["ship_fee_no"],
            "return_addr": CODES["return_addr"], "a_policy": CODES["send_policy"], "g_policy": CODES["send_policy"],
            "courier": CODES["courier"], "return_fee": r["return_fee"],
            "goods_group": CODES["goods_group"], "notice_tpl": CODES["notice_tpl"],
            "cert_child": "인증대상아님", "cert_elec": "인증대상아님", "par_elec": "구매대행",
            "cert_life": "인증대상아님", "par_life": "구매대행", "cert_chem": "인증대상아님",
            "origin_type": "가공식품", "origin_area": "해외수입", "origin_code": r.get("origin") or CODES["origin_cn"], "origin_multi": "단일원산지",
            "adult": "구매가능", "vat": "과세상품",
        }
        if len(r["opts"]) > 1:
            vals["opt_type"] = "단독형"
            vals["opt_name"] = OPT_NAME
            vals["opt_vals"] = "\n".join(f"{v},정상,노출,99,99" for v in r["opts"])
        for k, v in vals.items():
            if v is not None:
                ws[f"{COL[k]}{row}"] = v
        out.append({"pid": r["pid"], "key": r.get("key", str(r["pid"])), "name": r["name"], "row": row, "opts": len(r["opts"])})
    path = D / f"esm_batch_{batch}.xlsx"
    wb.save(str(path))
    (D / f"esm_batch_{batch}.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print("BUILT", path, len(out), "options:", sum(1 for o in out if o["opts"] > 1))


def mark(batch: int, failed: list):
    import datetime
    out = json.loads((D / f"esm_batch_{batch}.json").read_text(encoding="utf-8"))
    sent = load_sent()
    n = 0
    for o in out:
        if o["name"] in failed or o.get("key", str(o["pid"])) in failed:
            continue
        sent[o.get("key", str(o["pid"]))] = {"batch": batch, "name": o["name"], "at": datetime.datetime.now().isoformat(timespec="seconds")}
        n += 1
    SENT.write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding="utf-8")
    print("MARKED", n, "ledger total", len(sent))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[0] == "prep":
        asyncio.run(prep())
    elif a[0] == "prepopt":
        asyncio.run(prep_opt())
    elif a[0] == "build":
        build(int(a[1]), int(a[2]) if len(a) > 2 and a[2].isdigit() else 500, "mix" if "--mix" in a else False, PREPOPT if "--opt" in a else PREP)
    elif a[0] == "mark":
        mark(int(a[1]), a[2:])




















