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

import kakao
from narajangteo import KST, PublicBids, ServiceError, active, collect, date

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / "settings.json"
STATE = ROOT / "state" / "notices.json"
SEEN = ROOT / "state" / "seen.json"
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
    }


def app_url():
    if os.environ.get("APP_URL"):
        return os.environ["APP_URL"]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return "https://github.com"


def message(new_items, total, now):
    head = f"[나라장터 건축사 공고] {now:%m/%d}\n새 공고 {len(new_items)}건 · 진행 중 {total}건"
    if not new_items:
        return head + "\n오늘은 새 공고가 없습니다."
    counts = {}
    for item in new_items:
        counts[item["group"]] = counts.get(item["group"], 0) + 1
    head += "\n(" + ", ".join(f"{k} {v}" for k, v in counts.items()) + ")"
    lines = []
    for item in sorted(new_items, key=lambda i: i["closing"] or "9")[:5]:
        closing = date(item["closing"])
        when = f"~{closing:%m/%d}" if closing else ""
        lines.append(f"· [{item['group']}·{item['region']}] {item['title'][:28]} {when}")
    return head + "\n" + "\n".join(lines)


def run(days, use_kakao, api_factory=PublicBids):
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
        notices = collect(api_factory(key), start, now, saved.get("notices", {}), settings["office"])
        # 마감 후 60일 지난 공고는 지운다 (파일이 계속 커지지 않게).
        cutoff = now - timedelta(days=60)
        notices = {n: b for n, b in notices.items() if not (date(b["closing"]) and date(b["closing"]) < cutoff)}
        write_json(STATE, {"updated": now.isoformat(), "notices": notices})
    except ServiceError as failure:
        error = str(failure)
        notices = saved.get("notices", {})

    items = [entry for entry in (pick(b, now, settings) for b in notices.values()) if entry]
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
                if error else message(new_items, len(items), now))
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
