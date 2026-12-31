import os
import asyncio, json, re, sys, copy
from collections import OrderedDict
from tortoise import Tortoise
from database import TORTOISE_ORM
from services.order.market_clients import _coupang_call, _coupang_get

PUB = "https://api.eidofood.com"
SP = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
TEMPLATE = json.load(open("/app/scripts/market/cp_template.json"))
SPEC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|mL|ML|L|l|g|G|kg|KG)\s*[×xX*]\s*(\d+)\s*([가-힣A-Za-z]+)?")
HAN = re.compile(r"[\u4e00-\u9fff]")
UNIT = {"ml": "ml", "mL": "ml", "ML": "ml", "L": "L", "l": "L", "g": "g", "G": "g", "kg": "kg", "KG": "kg"}
_meta = {}
# 예측 카테고리가 어색한 경우 바꿈 (전해질수→이온음료, 과일우유→기타맛우유, 완제 주스→기타 과일음료)
OVERRIDE = {"기타생수": (58770, "스포츠/이온음료"), "국산생수": (58770, "스포츠/이온음료"),
            "기타다이어트식품": (72950, "기타맛우유"), "환자영양식": (72950, "기타맛우유"),
            "농축액/원액": (72807, "기타 과일/야채 음료"), "비타민음료": (72812, "아이스티음료"),
            "요거트 파우더": (105921, "떠먹는 요구르트")}
LOG = open("/private/market/cp_create.log", "a")
# Wing 브랜드 관리에서 '내 브랜드'로 등록한 브랜드
BRAND_IDS = {"미닛메이드": "KR-69232", "코카콜라": "KR-68961", "스타벅스": "KR-27618", "ARCTICOCEAN": "KR-133534",
             "농부산천": "KR-69617", "오리온": "KR-68537",
             # 12/16 Wing 검색으로 찾아 '내 브랜드'에 추가 (Manager) — 키 = 상품 브랜드 표기 (여러 브랜드 묶음은 대표 브랜드)
             "다바이투": "KR-85529", "상하오자": "KR-17600", "도브": "KR-70221", "스니커즈": "KR-70285", "스키틀즈": "KR-70495", "M&M's": "KR-164984",
             "미쉐빙청": "KR-478643", "러커펀": "KR-564067", "장쥔야": "KR-80353", "진모팡": "KR-1745", "정산당": "KR-363083", "진란": "KR-167696",
             "웨이단": "KR-168534", "양셰청": "KR-6077", "알라니 뉴": "KR-70720", "Airheads": "KR-50163", "BEAR": "KR-52022",
             "도브·추이샹미": "KR-81120", "CELSIUS": "KR-104174", "난팡": "KR-538568", "성샹전": "KR-64301",
             # 상세 '브랜드' 칸에 원산지 단어가 들어간 상품 (12/16 Manager 확인): 태국 = if 코코넛워터, 홍콩 = 玉泉 = 슈웹스(Schweppes) 홍콩 표기
             "통이": "KR-10428", "스프라이트": "KR-68950", "환타": "KR-68990", "Bloom Nutrition": "KR-111343", "코카콜라·스프라이트·환타": "KR-68961",
             "웨이룽": "KR-110066", "태국": "KR-67576", "이프": "KR-67576", "홍콩": "KR-40946", "위취안": "KR-40946", "도브·M&M's·스니커즈·추이샹미": "KR-70221", "스키틀즈·M&M's·쩐즈방": "KR-70495"}
# 쿠팡 brandId → 쿠팡 공식 브랜드명 (Wing '내 브랜드' 12/16 조회). brandId 를 넣을 때 brand 칸도 이 이름이어야 한다 ('Brand ID 또는 Brand Name이 유효하지 않습니다')
BRAND_OFFICIAL = {"KR-110066": "웨이롱", "KR-47576": "판다", "KR-48766": "윌리왈라비", "KR-47833": "레이즈", "KR-49901": "썬칩스", "KR-49839": "카메", "KR-48755": "로투스푸즈", "KR-48313": "사워패치", "KR-51267": "졸리랜처", "KR-40946": "슈웹스", "KR-67576": "if", "KR-68990": "환타", "KR-68950": "스프라이트", "KR-10428": "유니프레지던트", "KR-64301": "트리코", "KR-81120": "도브", "KR-538568": "NANFANG", "KR-104174": "셀시어스", "KR-70285": "스니커즈", "KR-70495": "스키틀즈", "KR-70221": "도브초콜릿", "KR-17600": "오이시", "KR-80353": "웨이리", "KR-363083": "정산당(ZHENG SHAN TANG)", "KR-52022": "베어", "KR-70720": "알라니뉴트리션", "KR-50163": "에어헤즈", "KR-6077": "yeos", "KR-168534": "VEDAN", "KR-167696": "KIMLAN", "KR-1745": "금마방", "KR-564067": "LOCKFUN", "KR-478643": "MIXUE 밀설빙성", "KR-164984": "M & M's", "KR-85529": "흰토끼사탕", "KR-69955": "로투스", "KR-50010": "비스코프", "KR-47769": "오빌레덴바커", "KR-51769": "굿앤플렌티", "KR-59210": "페라라", "KR-111343": "블룸", "KR-47452": "스키니팝", "KR-56142": "일렉트롤릿", "KR-260": "모츠", "KR-47886": "사워펀치", "KR-37854": "래피태피", "KR-133171": "Fresca", "KR-6008": "올리팝", "KR-5320": "포피", "KR-70879": "프로펠", "KR-69976": "프링글스", "KR-50232": "오레오", "KR-303429": "A&W SINCE 1919 ROOT BEER", "KR-51232": "브래치스", "KR-50391": "트위즐러", "KR-50260": "프랭크스", "KR-69070": "마운틴듀", "KR-100994": "타키스", "KR-40947": "닥터페퍼", "KR-69134": "게토레이", "KR-69232": "미닛메이드", "KR-68961": "코카콜라", "KR-27618": "스타벅스", "KR-133534": "ARCTICOCEAN"}
# 냉개 바코드(EAN-13) — 확인된 것만. 공식 브랜드 상품은 쿠팡이 GTIN 을 요구한다
GTINS = {"PR-261022-0006|과립 오렌지": "6975682480058"}
# 500px 미만 사진 목록 — 파일이 없으면 빈 목록 (2026-12-16: 파일이 사라져 import 가 실패하던 것 보정)
SMALL = {u for u, _ in json.load(open("/private/market/small_imgs.json"))} if os.path.exists("/private/market/small_imgs.json") else set()
# 미국(아마존) 상품 (2026-12-14 사용자: "미국거도 다 팔거라") — 출고지·반품지는 중국 웨이하이가 아니라 미국용을 써야 한다.
#   쿠팡 Wing 에 미국 출고지·반품지를 등록한 뒤 값을 넣는다. 비어 있으면 연습(--dry)만 되고 실제 등록은 건너뛴다.
#   키: outboundShippingPlaceCode · returnCenterCode · returnChargeName · returnZipCode · returnAddress · returnAddressDetail · companyContactNumber
#   2026-12-15 등록: 출고지 25856554 '아마존 미국 해외배송'(US, Amazon Export Sales 주소) · 반품지 1002718528 '붕붕'(국내 배방)
US_PLACES = {"outboundShippingPlaceCode": 25856554, "returnCenterCode": "1002718528", "returnChargeName": "붕붕",
             "returnZipCode": "31486", "returnAddress": "충청남도 아산시 배방읍 북수로 33", "returnAddressDetail": "한양수자인",
             "companyContactNumber": "010-7931-7429"}


# 미국 브랜드 → 쿠팡 brandId (2026-12-16, 쿠팡 등록 거절 메시지가 알려 준 값). 키 = 상세 정보 '브랜드 · 제조사' 의 영문 브랜드
# 공식 브랜드(brandId)는 옵션마다 GTIN(아마존 UPC → product_option.barcode)이 있어야 등록된다. 없으면 등록하지 않고 목록으로 남긴다
US_BRAND_IDS = {"Dr Pepper": "KR-40947", "Gatorade": "KR-69134", "Propel": "KR-70879", "Mountain Dew": "KR-69070", "OREO": "KR-50232",
                "Oreo": "KR-50232", "Frank's RedHot": "KR-50260", "Takis": "KR-100994", "Pringles": "KR-69976", "Lotus Biscoff": "KR-69955",
                # 12/14 상세는 브랜드를 한글로 적어 둠
                "닥터페퍼": "KR-40947", "게토레이": "KR-69134", "프로펠": "KR-70879", "마운틴듀": "KR-69070", "오레오": "KR-50232",
                "프랭크스 레드핫": "KR-50260", "프랭크스": "KR-50260", "타키스": "KR-100994", "프링글스": "KR-69976", "로투스": "KR-69955", "로투스 비스코프": "KR-69955",
                # 12/16 Wing '내 브랜드' 등록 (Manager) — 이 브랜드들은 brandId 로 등록
                "A&W": "KR-303429", "Coca-Cola": "KR-68961", "Fresca": "KR-133171", "트위즐러스": "KR-50391", "TWIZZLERS": "KR-50391",
                "래피 태피": "KR-37854", "Laffy Taffy": "KR-37854", "Sour Punch": "KR-47886", "Brach's": "KR-51232", "OLIPOP": "KR-6008", "올리팝": "KR-6008",
                "Poppi": "KR-5320", "포피": "KR-5320", "Mott's": "KR-260", "모츠": "KR-260", "SkinnyPop": "KR-47452", "스키니팝": "KR-47452",
                "Electrolit": "KR-56142", "일렉트롤릿": "KR-56142", "Good & Plenty": "KR-51769", "Orville Redenbacher's": "KR-47769",
                # 12/16 기존 브랜드 내 브랜드 추가 (로고 확인)
                "졸리 랜처": "KR-51267", "Jolly Rancher": "KR-51267", "Sour Patch Kids": "KR-48313", "Lotus Foods": "KR-48755",
                "KA-ME": "KR-49839", "Panda": "KR-47576", "SunChips": "KR-49901", "Wiley Wallaby": "KR-48766", "Lay's": "KR-47833",
# 12/18 쿠팡 거절 메시지가 알려 준 값 (퀘스트 프로틴바 926)
"Quest Nutrition": "KR-61654", "퀘스트 뉴트리션": "KR-61654", "퀘스트뉴트리션": "KR-61654"}
BRAND_OFFICIAL["KR-61654"] = "퀘스트뉴트리션"
_OZ = re.compile(r"\s*\(\s*[\d.]+\s*(?:fl\.?\s*)?(?:oz|lb|lbs)\s*\)", re.I)


def _nsp(s):
    return re.sub(r"\s+", "", (s or "")).replace("×", "x").lower()


def cp_name(title, flavor, amts, counts, country="CN"):
    """쿠팡 상품명 = {제품명} {규격 한 번} {맛 키워드 중복 없이} (2026-12-16 사용자: 상품명 중복 수정, 11번가 title_11st 와 같은 방식).
    - 괄호 oz · lb 병기 제거, 제품명에 이미 있는 용량 · 개수는 다시 붙이지 않는다 (355ml x 12캔 355ml x 12캔 → 한 번)
    - 맛 이름이 제품명에 이미 있으면 붙이지 않는다. 100자."""
    t = re.sub(r"\s*[x×]\s*$", "", _OZ.sub("", title or "")).strip()
    nt = _nsp(t)
    amt_txt = "/".join(a for a in amts if _nsp(a) not in nt)
    cnt_txt = "/".join(c for c in counts.split("/") if c and _nsp(c) not in nt)
    spec = f"{amt_txt} x {cnt_txt}" if amt_txt and cnt_txt else (amt_txt or cnt_txt)   # 제품명에 있는 쪽은 빼고 한 번만
    if not amt_txt and cnt_txt and re.search(r"\d(?:ml|mL|L|g|kg)\s*$", t):
        spec = f"x {cnt_txt}"         # 제품명이 용량으로 끝나면 '3.6kg x 1개'
    parts = [t, spec]
    if flavor and _nsp(flavor) not in nt and _nsp(flavor) not in _nsp(spec):
        parts.append(flavor)
    return re.sub(r"\s{2,}", " ", " ".join(p for p in parts if p)).strip()[:100]


def rep_url(u):
    # 쿠팡 대표이미지는 최소 500×500 — 작은 사진은 흰 여백을 더한 _sq 판을 쓴다
    if u in SMALL:
        return u.rsplit(".", 1)[0] + "_sq.jpg"
    return u


try:
    DONE = {"|".join(l.strip().split("|")[:2]) for l in open("/private/market/cp_done.txt") if l.strip()}
except FileNotFoundError:
    DONE = set()


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s); LOG.write(s + "\n"); LOG.flush()


async def q(conn, s, *a):
    return await conn.execute_query_dict(s, list(a) if a else None)


W_ONLY = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|mL|ML|L|l|g|G|kg|KG)(?![A-Za-z])")
def parse_spec(s):
    m = SPEC_RE.search(s or "")
    if not m:
        w = W_ONLY.search(s or "")   # 무게만 있는 옵션 (예: 120g, 357g 병차) — 1개로 본다 (2026-10-31)
        if not w:
            return None
        amt, unit = w.groups()
        if "." in amt:
            amt = amt.rstrip("0").rstrip(".")
        return {"amt": amt, "unit": UNIT[unit], "cnt": 1, "word": "개"}
    amt, unit, cnt, word = m.groups()
    if "." in amt:
        amt = amt.rstrip("0").rstrip(".")
    return {"amt": amt, "unit": UNIT[unit], "cnt": int(cnt), "word": word or "개"}


from utils.option_spec import spec_dict as _spec_dict   # 규격 구조 칸 (2026-11-22)


def option_spec(r):
    """옵션 행 → (sp, 옵션 1개의 총 개수). product_option 구조 칸(unit_amount · total_count …)이 있으면 그것,
    비어 있으면 예전처럼 parse_spec(option2). 구조 칸에서 온 sp 에는 "total" 이 있다."""
    sp = _spec_dict(r)
    if sp:
        return sp, sp["total"]
    sp = parse_spec(r.get("option2"))
    return (sp, sp["cnt"]) if sp else (None, None)


def spec_name(sp, total, r):
    """아이템 이름 "3g×16티백". 섞인 구성(과일칩 4개입 + 티백 3g×8개)은 규격 글자 그대로 (+ 묶음이면 ×N)."""
    if sp.get("mixed"):
        bq = r.get("bundle_qty") or 1
        name = re.sub(r"\s{2,}", " ", re.sub(r"[\u4e00-\u9fff]+", "", r.get("option2") or "")).strip()
        return f"{name} ×{bq}" if bq > 1 else name
    return f"{sp['amt']}{sp['unit']}×{total}{sp['word']}"


# 원산지 = 제조사 국가 기준 (2026-12-05: 융푸 플래시브루는 일본 제조사 ハニー珈琲 → 일본). 네이버 originAreaCode 는 /v1/product-origin-areas 로 확인한 값.
ORIGIN_NAVER_CODE = {"중국": "0200037", "일본": "0200036", "미국": "0204000", "멕시코": "0205007", "벨기에": "0201017"}
def origin_code(im):
    # 상세페이지 원산지 값 앞의 나라 이름으로 찾는다 ("멕시코 (통 라벨 표기)" 등). 못 찾으면 구매 국가 기준 (미국 상품 = 미국, 2026-12-15)
    v = (im.get("원산지") or "").strip()
    for k, code in ORIGIN_NAVER_CODE.items():
        if v.startswith(k):
            return code
    return ORIGIN_NAVER_CODE["미국"] if im.get("_country") == "US" else "0200037"


# 미국 상품 태그 — 중국 일반 태그를 미국용으로 바꾼다 (네이버 등록 스크립트용, 2026-12-15)
US_TAG_MAP = {"중국음료": "미국음료", "중국직구": "미국직구", "중국과자": "미국과자", "중국간식": "미국간식", "중국식품": "미국식품",
              "중국차": "미국차", "중국현지음료": "아마존직구", "대륙음료": "미국편의점", "대륙간식": "미국간식", "중국편의점": "미국편의점"}
def us_tags(tags, im):
    if im.get("_country") != "US":
        return tags
    out = []
    for t in tags:
        t = US_TAG_MAP.get(t, t)
        if t not in out:
            out.append(t)
    return out


def clean(v):
    v = re.sub(r"\[\[[^\]]*\]\]", "", v or "").strip(" ,·/")
    return v or "상품 상세페이지 참조"


def nutrition_text(content):
    info = content.get("info") or {}
    n = [f"{x.get('label')} {x.get('value')}" for x in (info.get("nutrition") or []) if x.get("value") and "[[" not in x.get("value")]
    if not n:
        return "상품 상세페이지 참조"
    note = info.get("note") or ""
    base = "100ml당 " if "100ml" in note else ("100g당 " if "100g" in note else "")
    return base + ", ".join(n) + " (현지 라벨 기준, 상세페이지 참조)"


async def call(method, path, query="", body=None):
    for i in range(6):
        try:
            return await _coupang_call(method, path, query, body)
        except Exception as e:
            if "429" in str(e) and i < 5:
                await asyncio.sleep(2 + i * 2); continue
            raise


def strip_cn(s):
    s = re.sub(r"\([^)]*[\u4e00-\u9fff][^)]*\)", "", s or "")
    s = HAN.sub("", s)
    return re.sub(r"\s{2,}", " ", s).strip()


async def predict(name):
    r = await call("POST", "/v2/providers/openapi/apis/api/v1/categorization/predict", "", {"productName": name})
    d = r.get("data") or {}
    return int(d.get("predictedCategoryId")), d.get("predictedCategoryName") or ""


async def meta(code):
    if code not in _meta:
        r = await call("GET", f"/v2/providers/seller_api/apis/api/v1/marketplace/meta/category-related-metas/display-category-codes/{code}", "")
        _meta[code] = r.get("data") or {}
    return _meta[code]


def build_attrs(m, sp, total, comp=""):
    out = []
    for a in m.get("attributes", []):
        if a.get("exposed") != "EXPOSED":
            continue
        n = a["attributeTypeName"]
        if "용량" in n and sp["unit"] in ("ml", "L"):
            out.append({"attributeTypeName": n, "attributeValueName": f"{sp['amt']}{sp['unit']}"})
        elif "중량" in n and sp["unit"] in ("g", "kg"):
            out.append({"attributeTypeName": n, "attributeValueName": f"{sp['amt']}{sp['unit']}"})
        elif n in ("총 수량", "수량"):
            units = a.get("usableUnits") or []
            u = "개" if (not units or "개" in units) else units[0]
            out.append({"attributeTypeName": n, "attributeValueName": f"{total}{u}"})
        elif n == "구성품" and comp:   # 선물세트 카테고리 필수 (2026-12-18 '필수 구매 옵션 존재하지 않습니다' 거절)
            out.append({"attributeTypeName": n, "attributeValueName": comp[:50]})
    return out


def build_notices(m, title, im, spec_text, content, food_type):
    cats = m.get("noticeCategories", [])
    cat = next((c for c in cats if c["noticeCategoryName"] == "가공식품"), None) \
        or next((c for c in cats if "식품" in c["noticeCategoryName"]), None) or (cats[0] if cats else None)
    if not cat:
        return []
    bm = im.get("브랜드 · 제조사", "")
    mm = re.search(r"\(([^)]*)\)", bm)
    mfr = mm.group(1) if mm else bm
    val = {
        "제품명": title,
        "식품의 유형": food_type,
        "생산자 및 소재지": f"{clean(mfr)} / {clean(im.get('원산지') or ('미국' if im.get('_country') == 'US' else '중국'))}",
        "제조연월일, 소비기한 또는 품질유지기한": clean(im.get("소비기한")) + " (상세페이지 참조)",
        "포장단위별 내용물의 용량(중량), 수량": spec_text,
        "원재료명 및 함량": clean(im.get("원재료")) + " (현지 라벨 기준, 상세페이지 참조)",
        "영양성분": nutrition_text(content),
        "유전자변형식품에 해당하는 경우의 표시": "해당없음",
        "소비자안전을 위한 주의사항": "상품 상세페이지 참조",
        "수입식품 문구": "해외구매대행 상품 (수입식품등 인터넷 구매대행업 등록번호 20260028639)",
        "소비자상담관련 전화번호": "010-7931-7429",
    }
    return [{"noticeCategoryName": cat["noticeCategoryName"], "noticeCategoryDetailName": d["noticeCategoryDetailName"],
             "content": val.get(d["noticeCategoryDetailName"], "상품 상세페이지 참조")} for d in cat.get("noticeCategoryDetailNames", [])]


async def build_products(conn, pid):
    p = (await q(conn, "select id, code, title_ko, photo_url, source_country from product where id=$1", pid))[0]
    # 2026-12-16 사용자: 미국 '자사몰만' 제한 해제 — 미국은 US_PLACES(출고지 25856554 · 반품지 1002718528)로 쿠팡 등록. 일본은 출고지가 없어 계속 제외
    if (p.get("source_country") or "CN") not in ("CN", "US"):
        log(f"  ! {p['code']} {p.get('source_country')} 상품 — 쿠팡 출고지 없음, 등록 안 함"); return []
    dp = (await q(conn, "select id, content, status from detail_page where product_id=$1", pid))[0]
    if dp["status"] != "approved":
        log(f"  ! {p['code']} not approved"); return []
    content = dp["content"] if isinstance(dp["content"], dict) else json.loads(dp["content"])
    ex = await q(conn, "select files from detail_page_export where page_id=$1 and platform='coupang' order by version desc limit 1", dp["id"])
    if not ex:
        log(f"  ! {p['code']} no coupang export"); return []
    files = ex[0]["files"] if isinstance(ex[0]["files"], list) else json.loads(ex[0]["files"])
    rows = await q(conn, """select o.id oid, o.option1, o.option2, o.photo_url, op.sale_price, op.bundle_qty,
        o.unit_amount, o.unit, o.unit_count, o.count_word, o.pack_count, o.total_count, o.set_qty
        from option_price op join product_pricing pp on pp.id=op.pricing_id join product_option o on o.id=op.option_id and o.deleted_at is null
        where pp.product_id=$1 and pp.platform='coupang' and op.sale_price is not null order by o.id, op.bundle_qty""", pid)
    im = {r.get("label", ""): (r.get("value") or "") for r in ((content.get("info") or {}).get("rows") or [])}
    im["_country"] = p.get("source_country") or "CN"
    title_ko = strip_cn(p["title_ko"])
    brand = re.split(r"[\s(]", title_ko)[0]
    if im["_country"] == "US":   # 미국 — 상세 '브랜드 · 제조사' 의 영문 브랜드 (첫 낱말 자르기는 '굿 앤 플렌티' → '굿' 처럼 틀림, 2026-12-16)
        b = re.split(r"\s*[·/(]", im.get("브랜드 · 제조사", "") or "")[0].strip()
        if b:
            brand = b
    hero_sub = ((content.get("hero") or {}).get("name_sub") or "").split("·")[0].strip()
    groups = OrderedDict()
    for r in rows:
        groups.setdefault((r["option1"] or "").strip(), []).append(r)
    all_flavors = [strip_cn(f) for f in groups if f]
    out = []
    for flavor, rs in groups.items():
        specs = []
        for r in rs:
            sp, per = option_spec(r)
            if not sp:
                log(f"  ! {p['code']} spec parse fail: {r['option2']}"); continue
            total = per * (r["bundle_qty"] or 1) * (r["set_qty"] or 1)   # set_qty = 미국 묶음 판매 개수 (442g x 3개 → 3). 총 개수 칸에는 안 들어 있다 (2026-12-31)
            specs.append((sp, total, spec_name(sp, total, r), r))
        if not specs:
            continue
        # sort by total count
        specs.sort(key=lambda x: (x[0]["amt"], x[1]))
        sp0 = specs[0][0]
        counts = "/".join(dict.fromkeys(f"{t}{s['word']}" for s, t, _, _ in specs))
        title = title_ko
        flavor = strip_cn(flavor)
        # 제품명에 다른 맛 이름이 들어 있으면 이 맛으로 바꾼다 (예: '오렌지꿀맛 스포츠음료' 의 레몬꿀맛)
        if flavor and flavor not in title:
            other = next((o for o in sorted(all_flavors, key=len, reverse=True) if o != flavor and len(o) >= 2 and o in title), None)
            if other:
                title = title.replace(other, flavor, 1)
        amts = list(dict.fromkeys(f"{s['amt']}{s['unit']}" for s, _, _, _ in specs))
        pname = cp_name(title, flavor, amts, counts, im["_country"])     # 2026-12-16 상품명 중복 제거 규칙
        if flavor and flavor not in title:
            title = f"{title} {flavor}"
        out.append({"pid": pid, "code": p["code"], "country": im["_country"], "flavor": flavor, "pname": pname, "title": title, "brand": brand,
                    "photo": next((x[3]["photo_url"] for x in specs if x[3]["photo_url"]), None) or p["photo_url"],
                    "files": files, "content": content, "im": im, "specs": specs,
                    "notice_title": f"{title} ({hero_sub})" if hero_sub and HAN.search(hero_sub) else title})
    return out


def payload(pr, cat_code, m, food_type):
    keys = ("vendorId", "saleEndedAt", "deliveryMethod", "deliveryCompanyCode", "deliveryChargeType", "deliveryCharge",
            "freeShipOverAmount", "deliveryChargeOnReturn", "remoteAreaDeliverable", "unionDeliveryType", "returnCenterCode",
            "returnChargeName", "companyContactNumber", "returnZipCode", "returnAddress", "returnAddressDetail", "exchangeType",
            "outboundShippingPlaceCode", "vendorUserId")
    body = {k: copy.deepcopy(TEMPLATE[k]) for k in keys}
    mm = re.search(r"\(([^)]*)\)", pr["im"].get("브랜드 · 제조사", ""))
    heavy = any(s["unit"] in ("ml", "g") and float(s["amt"]) * t > 8000 or s["unit"] in ("L", "kg") and float(s["amt"]) * t > 8 for s, t, _, _ in pr["specs"])
    body.update({"displayCategoryCode": cat_code, "sellerProductName": pr["pname"], "displayProductName": pr["pname"],
                 "brand": pr["brand"], "generalProductName": pr["title"][:100], "productGroup": "",
                 "saleStartedAt": "2026-10-26T00:00:00", "returnCharge": 10000 if heavy else 5000,
                 "afterServiceInformation": "상품 상세페이지 참조", "afterServiceContactNumber": "010-7931-7429",
                 "manufacture": clean(mm.group(1) if mm else pr["brand"]), "requested": True,
                 "requiredDocuments": [], "extraInfoMessage": ""})
    if pr.get("country") == "US":   # 미국 상품 — 미국 출고지·반품지 (US_PLACES)
        if US_PLACES:
            body.update(copy.deepcopy(US_PLACES))
        else:
            body["_us_place_missing"] = True
    tags = [re.sub(r"[^0-9A-Za-z가-힣]", "", t) for t in [pr["brand"], pr["flavor"], "중국음료", "해외직구", "중국직구", "구매대행"]]
    tags = [t for t in dict.fromkeys(tags) if 1 < len(t) <= 20][:20]
    contents = [{"contentsType": "IMAGE_NO_SPACE", "contentDetails": [{"content": PUB + f["url"], "detailType": "IMAGE"} for f in pr["files"]]}]
    base = {k: v for k, v in TEMPLATE["items"][0].items() if k in (
        "offerCondition", "offerDescription", "maximumBuyCount", "maximumBuyForPerson", "outboundShippingTimeDay",
        "maximumBuyForPersonPeriod", "adultOnly", "taxType", "parallelImported", "overseasPurchased", "pccNeeded",
        "emptyBarcode", "emptyBarcodeReason", "barcode", "saleAgentCommission", "modelNo", "certifications")}
    items = []
    for sp, total, name, r in pr["specs"]:
        bq = r["bundle_qty"] or 1
        it = copy.deepcopy(base)
        it.update({"itemName": name, "originalPrice": r["sale_price"], "salePrice": r["sale_price"], "unitCount": total,
                   "externalVendorSku": f"{pr['code']}-{r['oid']}" + (f"x{bq}" if bq > 1 else ""), "searchTags": tags,
                   "images": [{"imageOrder": 0, "imageType": "REPRESENTATION", "vendorPath": PUB + rep_url(pr["photo"])}],
                   "attributes": build_attrs(m, sp, total, re.sub(r"\s{2,}", " ", f"{pr['brand']} {pr['flavor']} {name}").strip()), "contents": contents,
                   "notices": build_notices(m, pr["notice_title"], pr["im"], name if sp.get("mixed") else f"{sp['amt']}{sp['unit']} × {total}{sp['word']}", pr["content"], food_type)})
        items.append(it)
    body["items"] = items
    return body


async def main(args):
    dry = "--dry" in args
    pids = [int(a) for a in args if a.isdigit()]
    await Tortoise.init(config=TORTOISE_ORM)
    conn = Tortoise.get_connection("default")
    for pid in pids:
        try:
            prs = await build_products(conn, pid)
        except Exception as e:
            log(f"  ! pid {pid} build error {e}"); continue
        for pr in prs:
            try:
                cat, catname = await predict(pr["pname"])
                ov = OVERRIDE.get(catname)
                if ov:
                    cat, catname = ov
                m = await meta(cat)
            except Exception as e:
                log(f"  ! {pr['code']} predict/meta error {str(e)[:200]}"); continue
            food_type = catname.split(">")[-1].strip() if catname else "상품 상세페이지 참조"
            body = payload(pr, cat, m, food_type)
            log(f"== {pr['code']} [{pr['flavor']}] {pr['pname']} | cat {cat} {catname} | brand {pr['brand']} | "
                + str([(i['itemName'], i['salePrice'], i['externalVendorSku'], [a['attributeValueName'] for a in i['attributes']]) for i in body['items']]))
            if dry:
                json.dump(body, open(f"/private/market/cpnew_{pr['code']}.json", "w"), ensure_ascii=False)
                continue
            if pr["brand"] in BRAND_IDS:
                body["brandId"] = BRAND_IDS[pr["brand"]]
            g = GTINS.get(f"{pr['code']}|{pr['flavor']}")
            if g:
                for it in body["items"]:
                    it["attributes"].append({"attributeTypeName": "Global Trade Item Number", "attributeValueName": g})
            key = f"{pr['code']}|{pr['flavor']}"
            if key in DONE:
                log(f"   skip (done)"); continue
            if "--nobrand" in args:
                body["brand"] = ""
            for attempt in range(2):
                try:
                    r = await call("POST", SP, "", body)
                    msg = r.get("message") or ""
                    log(f"   POST {r.get('code')} spid={r.get('data')} {msg[:100]}")
                    if r.get("code") == "SUCCESS" and r.get("data"):
                        DONE.add(key); open("/private/market/cp_done.txt", "a").write(f"{key}|{r.get('data')}\n")
                        break
                    if attempt == 0 and body["brand"] and not body.get("brandId") and ("브랜드" in msg or "MPN/GTIN" in msg):
                        log("   retry without brand"); body["brand"] = ""; continue
                    break
                except Exception as e:
                    log(f"   ERR {str(e)[:300]}"); break
            await asyncio.sleep(0.4 if dry else 1.0)
    await Tortoise.close_connections()

asyncio.run(main(sys.argv[1:]))
