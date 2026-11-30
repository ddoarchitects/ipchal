"""매일 아침 GitHub Actions에서 실행한다.

1. 조달청 나라장터에서 건축사 업무 공고를 모은다 (narajangteo.py).
2. 전국 공고 + 부산 지역제한 공고만 남기고, 건설사업관리·안전점검은 뺀다.
3. docs/data/bids.json 에 저장한다 → 웹 앱(docs/index.html)이 이 파일을 보여 준다.
4. 새로 올라온 공고를 카카오톡으로 알린다.

PC에서 시험할 때: python -X utf8 daily.py --no-kakao
"""

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import award_stats
import kakao
from narajangteo import BASIS, KST, SERVICES, PublicBids, ServiceError, active, collect, date

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / "settings.json"
STATE = ROOT / "state" / "notices.json"
SEEN = ROOT / "state" / "seen.json"
HISTORY = ROOT / "state" / "award_history.json"
OUTPUT = ROOT / "docs" / "data" / "bids.json"

NATIONWIDE = {"전국", "전국(지역제한없음)", "지역제한없음", "제한없음"}


def region_label(regions, office):
    """참가가능지역 목록 → '전국' / '부산' / '부산 일부 구·군', 다른 지역 제한이면 None.

    행정구역 이름이 바뀌어도(예: 전남광주통합특별시) 흔들리지 않도록
    '사무소 시·도 이름이 들어 있는지'만 본다.
    """
    cleaned = [re.sub(r"\s+", " ", r).strip() for r in regions if r.strip()]
    if not cleaned or all(r.replace(" ", "") in NATIONWIDE for r in cleaned):
        return "전국"
    city = office.split()[0]
    short = city[:2]  # 부산광역시 → 부산
    mine = [r for r in cleaned if r.split()[0] in {city, short}]
    if not mine:
        return None
    return "부산" if any(len(r.split()) == 1 for r in mine) else "부산 일부 구·군"


def read_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
        json.dump(data, file, ensure_ascii=False, indent=1)
        temporary = Path(file.name)
    temporary.replace(path)


def group_of(bid):
    title, label = bid["title"], bid["category"]
    if "감리" in title:
        return "감리"
    if label == "연구":
        return "연구"
    if "설계" in title:
        return "설계"
    if label in {"설계공모", "건축설계", "건축기획", "해체"}:
        return "설계"
    return "기타"


PRICE_RACE = re.compile(r"적격심사|최저가|하한율|소액수의")


def price_race(bid):
    """복수예비가격 + 낙찰하한율 방식이라 투찰금액으로 당락이 갈리는 공고인가."""
    if "공모" in bid.get("title", "") or bid.get("lower_rate", "") in {"", "100"}:
        return False  # 설계공모는 작품 심사라 가격 추천이 의미 없다 (하한율 100으로 등록된 경우도 있음)
    return bool(PRICE_RACE.search(bid.get("method", ""))) and "복수예가" in bid.get("prearng", "")


def amount(text):
    try:
        number = int(float(str(text).replace(",", "")))
        return number if number > 0 else None
    except ValueError:
        return None


def enrich(api, bids, now):
    """진행 중 공고에 투찰 시작일·낙찰방법(예전에 저장된 공고)과 기초금액을 채운다.

    한 건이 실패해도 전체 수집은 계속한다. 호출 수: 공고당 0~2회.
    """
    for bid in bids:
        try:
            if "begin" not in bid:
                rows = [r for r in api.rows(SERVICES, inqryDiv="2", bidNtceNo=bid["number"])
                        if str(r.get("bidNtceOrd", "")).lstrip("0") == str(bid["revision"]).lstrip("0")]
                row = rows[-1] if rows else {}
                for key, field in (("begin", "bidBeginDt"), ("contract", "cntrctCnclsMthdNm"),
                                   ("method", "sucsfbidMthdNm"), ("prearng", "prearngPrceDcsnMthdNm"),
                                   ("lower_rate", "sucsfbidLwltRate")):
                    bid[key] = str(row.get(field) or "").strip()
            if price_race(bid) and not bid.get("base"):
                rows = list(api.rows(BASIS, inqryDiv="2", bidNtceNo=bid["number"]))
                if rows:
                    row = rows[-1]
                    bid["base"] = amount(row.get("bssamt"))
                    bid["range"] = [row.get("rsrvtnPrceRngBgnRate", ""), row.get("rsrvtnPrceRngEndRate", "")]
        except ServiceError as failure:
            print(f"추가 정보 실패 {bid['number']}: {failure}")


def biddable_today(item, now):
    """오늘 안에 투찰서를 낼 수 있는가: 투찰 시작이 오늘 이전이고 아직 마감 전."""
    begin, closing = date(item.get("begin", "")), date(item.get("closing", ""))
    end_of_today = now.replace(hour=23, minute=59, second=59)
    return bool(begin and closing and begin <= end_of_today and closing > now)


def pick(bid, now, settings):
    """조건에 맞으면 화면용 항목을, 아니면 None을 돌려준다."""
    if not active(bid, now):
        return None
    if re.search("|".join(map(re.escape, settings["exclude_words"])), bid["title"].replace(" ", "")):
        return None
    region = region_label(bid["regions"], settings["office"])
    if not region:
        return None
    # 면허 제한이 있는데 건축사사무소가 없으면 건축사는 단독으로 낼 수 없다.
    if bid["licenses"] and not bid["industry"]:
        return None
    return {
        "number": bid["number"], "revision": bid["revision"], "title": bid["title"],
        "group": group_of(bid), "category": bid["category"], "agency": bid["agency"],
        "kind": bid["kind"], "region": region, "regions": bid["regions"],
        "licenses": bid["licenses"], "architect": bid["industry"],
        "closing": bid["closing"], "published": bid["published"],
        "estimated": bid["estimated"], "budget": bid["budget"],
        "notes": [*bid.get("exclusions", []), *bid.get("flags", [])],
        "url": bid["url"], "document": bid["document"],
        "begin": bid.get("begin", ""), "contract": bid.get("contract", ""),
        "method": bid.get("method", ""), "lower_rate": bid.get("lower_rate", ""),
        "price_race": price_race(bid), "base": bid.get("base"), "range": bid.get("range"),
    }


def app_url():
    if os.environ.get("APP_URL"):
        return os.environ["APP_URL"]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return "https://github.com"


def message(new_items, items, now):
    """카톡 본문 (200자 안). 오늘 투찰 가능한 공고를 먼저, 마감 빠른 순으로."""
    today = [i for i in items if biddable_today(i, now)]
    closing_today = [i for i in today if date(i["closing"]).date() == now.date()]
    lines = [f"[건축사 공고] {now:%m/%d}",
             f"오늘 투찰 가능 {len(today)}건(오늘마감 {len(closing_today)})",
             f"새 공고 {len(new_items)}건 · 진행 중 {len(items)}건"]
    for item in sorted(today, key=lambda i: i["closing"])[:4]:
        closing = date(item["closing"])
        when = "오늘" if closing.date() == now.date() else f"~{closing:%m/%d}"
        lines.append(f"·{when} [{item['group']}] {item['title'][:18]}")
    return "\n".join(lines)


def run(days, use_kakao, api_factory=PublicBids, award_factory=award_stats.award_api):
    settings = read_json(SETTINGS, {})
    key = os.environ.get("G2B_SERVICE_KEY", "").strip()
    if not key:
        key = read_json(ROOT / "config.local.json", {}).get("service_key", "")
    now = datetime.now(KST)
    saved = read_json(STATE, {})
    previous = output = None
    error = ""
    try:
        if not key:
            raise ServiceError("공공데이터포털 인증키(G2B_SERVICE_KEY)가 설정되지 않았습니다.")
        last = date(saved.get("updated", ""))
        start = min(now, last) - timedelta(days=1) if last and not days else now - timedelta(days=(days or 14) - 1)
        api = api_factory(key)
        notices = collect(api, start, now, saved.get("notices", {}), settings["office"])
        # 마감 후 60일 지난 공고는 지운다 (파일이 계속 커지지 않게).
        cutoff = now - timedelta(days=60)
        notices = {n: b for n, b in notices.items() if not (date(b["closing"]) and date(b["closing"]) < cutoff)}
        enrich(api, [b for b in notices.values() if pick(b, now, settings)], now)
        write_json(STATE, {"updated": now.isoformat(), "notices": notices})
    except ServiceError as failure:
        error = str(failure)
        notices = saved.get("notices", {})

    history = read_json(HISTORY, {})
    if key:
        fetched = award_stats.update_history(award_factory(key), history, now)
        write_json(HISTORY, history)
        print(f"낙찰 자료: 새로 {fetched}일, 보관 {len(history.get('days', []))}일 · {len(history.get('bids', {}))}건")

    items = [entry for entry in (pick(b, now, settings) for b in notices.values()) if entry]
    for item in items:
        item["recommend"] = award_stats.recommend(item, history)
    items.sort(key=lambda i: (i["closing"] or "9999", i["number"]))
    seen = read_json(SEEN, {})
    new_items = [i for i in items if i["number"] not in seen] if not error else []
    for item in items:
        seen.setdefault(item["number"], now.strftime("%Y-%m-%d"))
        item["first_seen"] = seen[item["number"]]
    write_json(SEEN, seen)
    write_json(OUTPUT, {
        "updated": now.isoformat(timespec="minutes"), "error": error,
        "office": settings["office"], "exclude_words": settings["exclude_words"], "items": items,
    })
    print(f"진행 중 {len(items)}건, 새 공고 {len(new_items)}건" + (f", 오류: {error}" if error else ""))

    if use_kakao:
        text = (f"[나라장터 건축사 공고] 수집 실패\n{error}\n이전 목록을 보여 줍니다."
                if error else message(new_items, items, now))
        try:
            kakao.send(text, app_url())
            print("카카오톡 알림을 보냈습니다.")
        except kakao.KakaoError as failure:
            print(f"카카오톡 알림 실패: {failure}")
            return 1
    return 1 if error else 0


def main():
    parser = argparse.ArgumentParser(description="나라장터 건축사 공고 매일 수집")
    parser.add_argument("--days", type=int, default=0, help="처음부터 다시 모을 날 수 (기본: 이어서)")
    parser.add_argument("--no-kakao", action="store_true", help="카카오톡을 보내지 않음")
    args = parser.parse_args()
    return run(args.days, not args.no_kakao)


if __name__ == "__main__":
    sys.exit(main())
