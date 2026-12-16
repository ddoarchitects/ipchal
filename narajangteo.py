"""Collect and classify architectural opportunities from the PPS OpenAPI."""

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import re
import subprocess
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree


KST = timezone(timedelta(hours=9), "KST")
BASE = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService02/"
SERVICES = "getBidPblancListInfoServc02"
SEARCH = "getBidPblancListInfoServcPPSSrch02"
OTHER = "getBidPblancListInfoEtcPPSSrch02"
LICENSES = "getBidPblancListInfoLicenseLimit02"
REGIONS = "getBidPblancListInfoPrtcptPsblRgn02"
BASIS = "getBidPblancListInfoServcBsisAmount02"   # 기초금액·예가 범위
ARCHITECT = re.compile(r"(?<!\d)4817(?!\d)|건축사\s*사무소")
TITLE_TYPES = [
    ("설계공모", r"설계.{0,5}공모|공모.{0,5}설계"),
    ("해체", r"해체.{0,6}(?:계획|감리)"),
    ("감리·사업관리", r"감리|건설사업관리"),
    ("건축기획", r"건축\s*기획|공공건축\s*사업계획"),
    ("건축설계", r"건축.{0,6}설계|설계\s*용역|기본\s*(?:및\s*)?실시\s*설계|실시\s*설계"),
    ("연구", r"연구(?!원|재단|소|센터|단|기관)|학술\s*용역"),
]
BUILDING = re.compile(r"건축|신축|증축|리모델링|공간재구조화|개축|청사|학교|내진|그린스마트|해체")
RESEARCH_TOPIC = re.compile(r"건축|공간|시설|청사|건립|주거(?!래)|주택|도시|경관|리모델링|재생|노후\s*건물")
OTHER_TRADE = re.compile(r"소방|전기|통신|조경|상하수도|도로|하천|교량|토목|기계설비|전시")
CITY_ALIASES = dict(zip(
    ("서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원",
     "충북", "충남", "전북", "전남", "경북", "경남", "제주"),
    ("서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시",
     "대전광역시", "울산광역시", "세종특별자치시", "경기도", "강원특별자치도",
     "충청북도", "충청남도", "전북특별자치도", "전라남도", "경상북도",
     "경상남도", "제주특별자치도"),
))
CITY_ALIASES.update({"강원도": "강원특별자치도", "전라북도": "전북특별자치도", "제주도": "제주특별자치도"})


class ServiceError(Exception):
    """Error suitable for display without printing request credentials."""


def value(row, name):
    item = row.get(name)
    return str(item).strip() if item is not None else ""


def date(value):
    if not value or len(value) < 16:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(KST) if stamp.tzinfo else stamp.replace(tzinfo=KST)
    except ValueError:
        return None


def positive_amount(row, field):
    try:
        amount = int(value(row, field).replace(",", ""))
        return amount if amount > 0 else None
    except ValueError:
        return None


def has_joint_share(row):
    try:
        return Decimal(value(row, "rgnDutyJntcontrctRt").rstrip("%").strip()) > 0
    except InvalidOperation:
        return False


def notice_id(row):
    number, order = value(row, "bidNtceNo"), value(row, "bidNtceOrd")
    if not number or (order and not order.isdecimal()):
        raise ServiceError("조달청 응답에 공고번호 또는 차수가 누락되었습니다.")
    return number, int(order or "0")


def g2b_link(url):
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname in {"g2b.go.kr", "www.g2b.go.kr"}:
            return url
    except ValueError:
        pass
    return ""


def decode_page(raw):
    try:
        result = json.loads(raw)["response"]
        code = str(result["header"]["resultCode"])
        if code == "03" and "NODATA" in re.sub(r"[^A-Z]", "", result["header"].get("resultMsg", "").upper()):
            return [], 0
        if code not in {"00", "0"}:
            raise ServiceError(f"조달청 API 오류 코드 {code if code.isdecimal() else '미상'}")
        body = result["body"]
        items = body.get("items") or []
        if isinstance(items, dict):
            items = items.get("item") or []
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError
        return items, int(body["totalCount"])
    except json.JSONDecodeError:
        try:
            root = ElementTree.fromstring(raw)
            code = root.findtext(".//returnReasonCode") or root.findtext(".//resultCode")
            if code and code.isdecimal():
                raise ServiceError(f"조달청 API 오류 코드 {code}") from None
        except ElementTree.ParseError:
            pass
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    raise ServiceError("조달청 API 응답 형식을 확인할 수 없습니다.")


# 조달청 서버가 잠깐 빈 응답(curl 52)을 주고 끊는 일이 있어 간격을 늘려 가며 다시 시도한다 (2026-12-16).
RETRY_WAITS = (5, 15, 30, 60)


def curl_get(url, waits=RETRY_WAITS):
    """GitHub 서버에서는 파이썬 SSL 접속이 조달청에서 시간 초과되어 curl을 쓴다 (2026-11-30 확인)."""
    attempts = len(waits) + 1
    for attempt in range(attempts):
        done = subprocess.run(
            ["curl", "-sS", "--max-time", "40", "-H", "Accept: application/json", "-w", "\n%{http_code}", url],
            capture_output=True,
        )
        body, _, status = done.stdout.rpartition(b"\n")
        if done.returncode == 0 and status.strip().isdigit():
            if int(status) >= 400:
                try:
                    decode_page(body)
                except ServiceError as failure:
                    if "오류 코드" in str(failure):
                        raise
                raise ServiceError(f"조달청 API 접속 실패 (HTTP {int(status)})")
            return body
        if attempt == attempts - 1:
            # curl 오류문에는 주소가 들어가지 않는다 (예: "curl: (28) Operation timed out").
            message = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["알 수 없음"]
            raise ServiceError(f"조달청 API에 접속하지 못했습니다. ({message[0][:120]})")
        print(f"조달청 API 접속 재시도 {attempt + 1}/{attempts - 1} ({waits[attempt]}초 후)", flush=True)
        sleep(waits[attempt])


class PublicBids:
    def __init__(self, key, base=BASE, page_size=100):
        self.key = unquote(key)
        self.base, self.page_size = base, page_size

    def rows(self, operation, **params):
        page, seen = 1, 0
        while True:
            query = urlencode(dict(params, serviceKey=self.key, type="json", pageNo=page, numOfRows=self.page_size))
            url = f"{self.base}{operation}?{query}"
            try:
                if os.environ.get("G2B_HTTP") == "curl":
                    items, total = decode_page(curl_get(url))
                else:
                    with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=25) as response:
                        items, total = decode_page(response.read())
            except HTTPError as error:
                try:
                    decode_page(error.read())
                except ServiceError as failure:
                    if "오류 코드" in str(failure):
                        raise failure from None
                raise ServiceError(f"조달청 API 접속 실패 (HTTP {error.code})") from None
            except (URLError, TimeoutError, OSError) as error:
                reason = getattr(error, "reason", error)
                raise ServiceError(f"조달청 API에 접속하지 못했습니다. ({type(reason).__name__}: {reason})") from None
            yield from items
            seen += len(items)
            if seen >= total:
                return
            if not items or page >= 200:
                raise ServiceError("조달청 API에서 목록 일부만 받았습니다.")
            page += 1


def windows(start, end):
    current = start.date()
    while current <= end.date():
        last = min(current + timedelta(days=6), end.date())
        yield {
            "inqryDiv": "1",
            "inqryBgnDt": datetime.combine(current, time.min).strftime("%Y%m%d%H%M"),
            "inqryEndDt": datetime.combine(last, time(23, 59)).strftime("%Y%m%d%H%M"),
        }
        current = last + timedelta(days=1)


def category(row):
    title = value(row, "bidNtceNm")
    for label, pattern in TITLE_TYPES:
        if not re.search(pattern, title, re.I):
            continue
        if label in {"설계공모", "건축기획", "해체"}:
            return label
        if label == "연구":
            # '학교'·'대학교'만으로는 건축 연구가 아니다 (예: 교육과정 연구).
            if RESEARCH_TOPIC.search(title):
                return label
            continue
        if BUILDING.search(title) and not OTHER_TRADE.search(title):
            return label
        if re.search(r"건축\s*(?:공사\s*)?(?:설계|감리)|건축사", title):
            return label
    return ""


def region_tokens(region):
    tokens = region.split()
    if tokens:
        tokens[0] = CITY_ALIASES.get(tokens[0], tokens[0])
    return tokens


def region_state(regions, office):
    if not regions:
        return "API 지역 목록 없음"
    nationwide = {"전국", "전국(지역제한없음)", "지역제한없음", "제한없음"}
    if all(re.sub(r"\s+", "", region) in nationwide for region in regions):
        return "전국"
    if not office:
        return "본점 소재지 미설정"
    office_tokens = region_tokens(office)
    allowed = [region_tokens(region) for region in regions]
    if any(tokens == office_tokens[:len(tokens)] for tokens in allowed):
        return "본점과 지역 표기 일치"
    if any(office_tokens == tokens[:len(office_tokens)] for tokens in allowed):
        return "시·군·구 확인"
    if any(tokens and tokens[0] not in CITY_ALIASES.values() for tokens in allowed):
        return "지역 표기 확인"
    return "본점과 지역 표기 다름"


def cancelled_notice(row):
    return "취소" in value(row, "ntceKindNm") or bool(
        re.search(r"^\s*(?:\[|\(|【)\s*취소", value(row, "bidNtceNm"))
    )


def classify(row, restrictions, locations, industry_match, office, previous=None):
    number, revision = notice_id(row)
    title = value(row, "bidNtceNm") or (previous or {}).get("title", number)
    kind = value(row, "ntceKindNm")
    cancelled = cancelled_notice(row)
    licenses = sorted({value(item, "lcnsLmtNm") for item in restrictions} - {""})
    license_text = " ".join(
        value(item, field) for item in restrictions for field in ("lcnsLmtNm", "permsnIndstrytyList")
    )
    inline = value(row, "bidQlfctRgstCntnts")
    industry = industry_match or bool(ARCHITECT.search(license_text or "")) or bool(ARCHITECT.search(inline))
    label = category(row) or (previous or {}).get("category") or "기타 건축사 업무"
    regions = sorted({value(item, "prtcptPsblRgnNm") for item in locations} - {""})
    joint = value(row, "cmmnSpldmdMethdNm")
    if not joint:
        joint = {"Y": "공동수급 허용 표기", "N": "공동수급 불허 표기"}.get(value(row, "cmmnSpldmdYn"), "")
    duty = ", ".join(value(row, f"jntcontrctDutyRgnNm{i}") for i in range(1, 4)
                     if value(row, f"jntcontrctDutyRgnNm{i}"))
    closing = value(row, "bidClseDt")
    relevant = industry or bool(category(row)) or bool(previous)
    exclusions = []
    if value(row, "pqEvalYn") == "Y" or value(row, "pqApplDocRcptDt"):
        exclusions.append("PQ 사전심사")
    if value(row, "tpEvalYn") == "Y" or value(row, "tpEvalApplClseDt"):
        exclusions.append("TP 사전심사")
    if value(row, "arsltCmptYn") == "Y" or value(row, "arsltReqstdocRcptDt"):
        exclusions.append("입찰참가 실적 제한")
    if duty or value(row, "rgnDutyJntcontrctYn") == "Y" or has_joint_share(row):
        exclusions.append(f"지역의무공동도급 {duty}".strip())
    if re.search(r"의무|필수|단독\s*(?:참가\s*)?불가", joint):
        exclusions.append("의무 공동수급")
    if value(row, "dsgntCmptYn") == "Y" or "지명경쟁" in value(row, "cntrctCnclsMthdNm"):
        exclusions.append("지명경쟁")
    flags = []
    if label == "설계공모":
        flags.append("공고문에서 참가등록 마감 확인")
    if any(not ARCHITECT.search(name) for name in licenses) or len(restrictions) > 1:
        flags.append("추가·대체 면허 및 분담 여부 확인")
    if value(row, "bidPrtcptLmtYn") == "Y":
        flags.append("기타 참가 제한 확인")
    url = g2b_link(value(row, "bidNtceDtlUrl"))
    if not url:
        url = "https://www.g2b.go.kr/link/PNPE027_01/single/?" + urlencode({
            "bidPbancNo": number, "bidPbancOrd": f"{revision:03d}",
        })
    source = {
        "notice": [number, revision, title, kind, closing, value(row, "chgDt"), inline],
        "method": [joint, duty, value(row, "bidPrtcptLmtYn"), value(row, "bidQlfctRgstDt"), exclusions],
        "licenses": sorted({
            tuple(value(item, field) for field in ("lmtGrpNo", "lmtSno", "lcnsLmtNm", "permsnIndstrytyList"))
            for item in restrictions
        }),
        "regions": regions,
        "documents": [value(row, "stdNtceDocUrl"), *(
            value(row, f"ntceSpecDocUrl{i}") for i in range(1, 11)
        )],
    }
    fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {
        "number": number, "revision": revision, "title": title, "category": label,
        "agency": value(row, "dminsttNm") or value(row, "ntceInsttNm"), "kind": kind,
        "cancelled": cancelled, "relevant": relevant, "industry": industry, "licenses": licenses,
        "regions": regions, "region_state": region_state(regions, office), "joint": joint,
        "closing": closing, "published": value(row, "bidNtceDt") or value(row, "rgstDt"),
        "changed": value(row, "chgDt"), "flags": flags,
        "exclusions": exclusions, "fingerprint": fingerprint,
        "qualification": value(row, "bidQlfctRgstDt"),
        "joint_deadline": value(row, "cmmnSpldmdAgrmntClseDt"),
        "pq_deadline": value(row, "pqApplDocRcptDt"),
        "estimated": positive_amount(row, "presmptPrce"), "budget": positive_amount(row, "asignBdgtAmt"),
        "url": url, "document": g2b_link(value(row, "stdNtceDocUrl")),
        # 투찰 기간·가격 결정 방식 (추천금액 계산용)
        "begin": value(row, "bidBeginDt"), "contract": value(row, "cntrctCnclsMthdNm"),
        "method": value(row, "sucsfbidMthdNm"), "prearng": value(row, "prearngPrceDcsnMthdNm"),
        "lower_rate": value(row, "sucsfbidLwltRate"),
    }


def collect(api, start, now, existing, office):
    raw, filtered = {}, set()
    for span in windows(start, now):
        for row in api.rows(SEARCH, **span, indstrytyCd="4817", bidClseExcpYn="N"):
            key = notice_id(row)
            raw[key] = row
            filtered.add(key)
        for operation, query in ((OTHER, {"bidNtceNm": "설계공모", "bidClseExcpYn": "N"}), (SERVICES, {})):
            for row in api.rows(operation, **span, **query):
                key = notice_id(row)
                raw[key] = {**raw.get(key, {}), **{name: item for name, item in row.items() if item not in ("", None)}}
    if existing:
        for span in windows(start, now):
            for row in api.rows(SERVICES, **dict(span, inqryDiv="3")):
                key = notice_id(row)
                raw[key] = {**raw.get(key, {}), **{name: item for name, item in row.items() if item not in ("", None)}}
    grouped = defaultdict(list)
    for key, row in raw.items():
        grouped[key[0]].append((key, row))

    result = dict(existing)
    for number, choices in grouped.items():
        key, row = max(choices, key=lambda entry: (
            entry[0][1], value(entry[1], "chgDt"), "취소" in value(entry[1], "ntceKindNm"),
        ))
        previous = existing.get(number)
        if previous and previous["revision"] > key[1]:
            continue
        if not (previous or key in filtered or category(row) or ARCHITECT.search(value(row, "bidQlfctRgstCntnts"))):
            continue
        params = {"inqryDiv": "2", "bidNtceNo": number, "bidNtceOrd": f"{key[1]:03d}"}
        closed = date(value(row, "bidClseDt"))
        if cancelled_notice(row) or (closed and closed <= now):
            licenses, locations = [], []
        else:
            licenses = [item for item in api.rows(LICENSES, **params) if notice_id(item) == key]
            locations = [item for item in api.rows(REGIONS, **params) if notice_id(item) == key]
        result[number] = classify(row, licenses, locations, key in filtered, office, previous)
    for bid in result.values():
        bid["region_state"] = region_state(bid["regions"], office)
    return result


def active(bid, now):
    if bid["cancelled"] or not bid["relevant"]:
        return False
    closing = date(bid["closing"])
    if closing:
        return closing > now
    published = date(bid["published"])
    return bool(published and published > now - timedelta(days=14))
