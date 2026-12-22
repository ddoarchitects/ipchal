"""과거 개찰 결과로 사정률(예정가격 ÷ 기초금액)을 모아 추천 투찰금액을 계산한다.

자료: 조달청 나라장터 낙찰정보서비스 (data.go.kr 15129397)
  - getOpengResultListInfoServcPreparPcDetail: 용역 개찰의 기초금액·예정가격·예비가격 15개
  - getOpengResultListInfoServc: 같은 개찰의 수요기관 이름

계산 (복수예가 + 낙찰하한율 공고만):
  추천금액 = 기초금액 × 사정률 60% 지점 × 낙찰하한율  (과거 자료상 하한선 이상일 확률 약 60%)
  안전금액 = 기초금액 × 사정률 90% 지점 × 낙찰하한율  (약 90%)
  같은 수요기관·같은 예가 범위 사례가 5건 이상이면 그 기관 값을, 아니면 같은 예가 범위 전체 값을 쓴다.
예정가격은 예비가격 15개 중 4개 추첨으로 정해지므로 통계 참고값일 뿐 낙찰을 보장하지 않는다.
"""

from datetime import timedelta
import math
import statistics

from narajangteo import PublicBids, ServiceError

AWARD_BASE = "https://apis.data.go.kr/1230000/as/ScsbidInfoService/"
PREPARE = "getOpengResultListInfoServcPreparPcDetail"
OPENING = "getOpengResultListInfoServc"
KEEP_DAYS = 120       # 보관 기간
DAYS_PER_RUN = 30     # 한 번 실행에 새로 받을 최대 날짜 수 (하루 약 7회 호출)
MIN_AGENCY_CASES = 5
# 추천금액에 쓰는 사정률 지점(%). 중앙값(50)은 절반이 하한 미달이라 2026-12-22에 60으로 올렸다.
# 올릴수록 미달은 줄지만 더 낮게 쓴 업체에 밀릴 수 있다. 최근 30일 검증: 50→약 50%, 60→약 59%, 70→약 68% 통과.
RECOMMEND_POINT = 60


def award_api(key):
    return PublicBids(key, base=AWARD_BASE, page_size=999)


def _number(text):
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return 0.0


def fetch_day(api, day):
    """하루치 개찰 결과 → {개찰키: [수요기관, 사정률%, 예가범위%, 날짜]}"""
    span = {"inqryDiv": "1", "inqryBgnDt": f"{day:%Y%m%d}0000", "inqryEndDt": f"{day:%Y%m%d}2359"}
    key_of = lambda r: "|".join(str(r.get(f, "")) for f in ("bidNtceNo", "bidNtceOrd", "bidClsfcNo", "rbidNo"))
    agencies = {key_of(r): r.get("dminsttNm") or r.get("ntceInsttNm") or "" for r in api.rows(OPENING, **span)}
    groups = {}
    for row in api.rows(PREPARE, **span):
        groups.setdefault(key_of(row), []).append(row)
    result = {}
    for key, rows in groups.items():
        base, planned = _number(rows[0].get("bssamt")), _number(rows[0].get("plnprc"))
        prices = [_number(r.get("bsisPlnprc")) for r in rows if _number(r.get("bsisPlnprc")) > 0]
        if base <= 0 or planned <= 0 or not prices:
            continue
        spread = round(max(abs(p / base - 1) for p in prices) * 100)   # 예비가격 범위 ±2% 또는 ±3%
        result[key] = [agencies.get(key, ""), round(planned / base * 100, 4), spread, f"{day:%Y-%m-%d}"]
    return result


def update_history(api, history, now, days_per_run=DAYS_PER_RUN, keep_days=KEEP_DAYS):
    """어제부터 거꾸로, 아직 안 받은 날짜를 최대 days_per_run일 받는다. 받은 일수를 돌려준다."""
    done = set(history.setdefault("days", []))
    bids = history.setdefault("bids", {})
    fetched = 0
    for back in range(1, keep_days + 1):
        if fetched >= days_per_run:
            break
        day = (now - timedelta(days=back)).date()
        label = f"{day:%Y-%m-%d}"
        if label in done:
            continue
        try:
            bids.update(fetch_day(api, day))
        except ServiceError as failure:
            print(f"낙찰 자료 {label} 실패: {failure}")
            break
        done.add(label)
        fetched += 1
    oldest = f"{(now - timedelta(days=keep_days)).date():%Y-%m-%d}"
    history["days"] = sorted(d for d in done if d >= oldest)
    history["bids"] = {k: v for k, v in bids.items() if v[3] >= oldest}
    return fetched


def _spread_of(item):
    try:
        return round(abs(float(str(item["range"][1]).replace("+", ""))))
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def recommend(item, history):
    """추천금액 정보 dict, 계산할 수 없으면 None."""
    base, spread = item.get("base"), _spread_of(item)
    try:
        lower = float(item.get("lower_rate") or 0)
    except ValueError:
        return None
    if not item.get("price_race") or not base or not lower or spread is None:
        return None
    records = [v for v in history.get("bids", {}).values() if v[2] == spread]
    same_agency = [v[1] for v in records if v[0] and v[0] == item.get("agency")]
    if len(same_agency) >= MIN_AGENCY_CASES:
        rates, basis = same_agency, f"{item['agency']} 과거 {len(same_agency)}건"
    else:
        rates, basis = [v[1] for v in records], f"예가 ±{spread}% 용역 과거 {len(records)}건"
    if len(rates) < MIN_AGENCY_CASES:
        return None
    points = statistics.quantiles(rates, n=100)
    target, high = points[RECOMMEND_POINT - 1], points[89]   # 추천 지점, 90% 지점
    price = lambda rate: math.ceil(base * rate / 100 * lower / 100)
    return {
        "amount": price(target), "rate": round(target * lower / 100, 3),
        "safe_amount": price(high), "safe_rate": round(high * lower / 100, 3),
        "assess": round(target, 3), "basis": f"{basis} 사정률 {RECOMMEND_POINT}% 지점 {target:.3f}% × 하한율 {lower:g}%",
        "cases": len(rates),
    }
