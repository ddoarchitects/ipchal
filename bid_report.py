"""Refresh the local report and open the official KakaoTalk subscription page."""

import argparse
from datetime import datetime, timedelta
from getpass import getpass
from html import escape
import json
import os
from pathlib import Path
from string import Template
import tempfile
import webbrowser

from narajangteo import KST, PublicBids, ServiceError, active, collect, date, region_state


ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.local.json"
DATA = ROOT / ".data"
STATE = DATA / "notices.json"
REVIEWS = DATA / "reviews.json"
REPORT = DATA / "입찰공고.html"
HUB_ALERTS = "https://www.hub.go.kr/portal/pbp/itp/idx-itp-list.do"


def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeError):
        raise ServiceError(f"{path.name}의 JSON 형식을 확인해 주세요.") from None


def replace_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.stem}-", encoding="utf-8", mode="w", delete=False,
    ) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save_json(path, data):
    replace_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def setup():
    config = read_json(CONFIG, {})
    key = getpass("공공데이터포털 일반 인증키를 입력하세요 (Enter로 유지): ").strip()
    if key:
        config["service_key"] = key
    office = input("나라장터 본점 소재지 (예: 부산광역시 해운대구, Enter로 유지): ").strip()
    if office:
        config["office"] = office
    save_json(CONFIG, config)
    print("설정을 저장했습니다.")


def display_date(raw):
    parsed = date(raw)
    return parsed.strftime("%Y.%m.%d %H:%M") if parsed else "원문 확인"


def money(amount):
    return f"{amount:,}원"


def exclusions(bid, office):
    if region_state(bid["regions"], office) == "본점과 지역 표기 다름":
        return [*bid.get("exclusions", []), "참가가능지역이 본점과 다름"]
    return bid.get("exclusions", [])


def matching_review(bid, review, office):
    if not bid.get("fingerprint") or review.get("fingerprint") != bid["fingerprint"]:
        return {}
    if review.get("scope") == "office" and (not office or review.get("office") != office):
        return {}
    return review


def entry_status(bid, review, office, now):
    if exclusions(bid, office) or review.get("scope") == "reject":
        return "excluded"
    region = region_state(bid["regions"], office)
    if review.get("scope") == "nationwide" and region not in {"전국", "API 지역 목록 없음"}:
        return "review"
    if review.get("scope") in {"nationwide", "office"}:
        deadline = date(review.get("deadline", ""))
        return "eligible" if deadline and deadline > now else "closed"
    return "review"


def card(bid, review, office, status):
    matched = "4817 확인" if bid["industry"] else "업종 원문 확인"
    restrictions = " · ".join(bid["licenses"]) or "API 면허 목록 없음"
    regions = " · ".join(bid["regions"])
    location = " · ".join(filter(None, (region_state(bid["regions"], office), regions)))
    dates = [("나라장터 입찰마감", display_date(bid["closing"]))]
    if status == "eligible":
        dates.insert(0, ("다음 참가 마감", display_date(review["deadline"])))
    elif bid["category"] == "설계공모":
        dates.insert(0, ("공모 참가등록", "공고문에서 확인"))
    for key, label in (
        ("qualification", "입찰참가자격 등록"), ("joint_deadline", "공동수급협정"),
        ("pq_deadline", "PQ 신청"),
    ):
        if date(bid.get(key, "")):
            dates.append((label, display_date(bid[key])))
    for key, label in (("estimated", "추정가격"), ("budget", "배정예산")):
        if bid[key]:
            dates.append((label, money(bid[key])))
    info = "".join(f"<div><dt>{escape(label)}</dt><dd>{escape(val)}</dd></div>" for label, val in dates)
    notes = [location, restrictions, bid["joint"], *exclusions(bid, office), review.get("reason")]
    if status == "eligible":
        notes.append("원문에서 단독 참가 및 추가 자격 조건 확인 완료")
    else:
        notes.extend(bid["flags"])
    notes_html = "".join(f"<li>{escape(note)}</li>" for note in dict.fromkeys(notes) if note)
    doc = (f'<a class="secondary" href="{escape(bid["document"])}">공고문</a>' if bid["document"] else "")
    identity = f'{bid["number"]} · {bid["revision"]:03d}차'
    badges = {
        "eligible": "전국 단독 가능" if review.get("scope") == "nationwide" else "본점 지역 단독 가능",
        "review": "원문 확인 대기", "excluded": "조건 제외",
    }
    hidden = " hidden" if status != "eligible" else ""
    deadline = escape(review.get("deadline", "")) if status == "eligible" else ""
    return f"""
      <article class="bid" data-category="{escape(bid['category'])}" data-status="{status}"{hidden}
               data-deadline="{deadline}">
        <div class="meta"><span>{escape(bid['category'])}</span><span>{escape(badges[status])}</span>
          <span>{escape(matched)}</span>
          <span>{escape(bid['kind'])}</span></div>
        <h2>{escape(bid['title'])}</h2>
        <p class="agency">{escape(bid['agency'])} · {escape(identity)}</p>
        <dl>{info}</dl>
        <details><summary>참가 조건</summary><ul>{notes_html}</ul></details>
        <div class="links"><a href="{escape(bid['url'])}">나라장터 원문</a>{doc}</div>
      </article>"""


def render(notices, now, office, since, error="", reviews=None):
    reviews = reviews or {}
    entries = []
    for bid in notices.values():
        if not active(bid, now):
            continue
        review = matching_review(bid, reviews.get(bid["number"], {}), office)
        status = entry_status(bid, review, office, now)
        if status != "closed":
            entries.append((bid, review, status))
    entries.sort(key=lambda item: (
        date(item[1].get("deadline", "") or item[0]["closing"]) or datetime.max.replace(tzinfo=KST),
        item[0]["number"],
    ))
    categories = sorted({bid["category"] for bid, _, _ in entries})
    options = "".join(f'<option value="{escape(name)}">{escape(name)}</option>' for name in categories)
    cancel_list = [
        bid for bid in notices.values()
        if bid["cancelled"] and (date(bid["changed"]) or date(bid["published"]) or since or now)
        >= now - timedelta(days=14)
    ]
    cancellations = "".join(
        f'<li><a href="{escape(bid["url"])}">{escape(bid["title"])}</a> '
        f'· {escape(bid["number"])} {bid["revision"]:03d}차</li>' for bid in cancel_list
    )
    cancel_html = f"<details><summary>최근 취소공고 ({len(cancel_list)})</summary><ul>{cancellations}</ul></details>" if cancel_list else ""
    warning = f'<p class="warning" role="status">{escape(error)}</p>' if error else ""
    updated = since.strftime("%Y.%m.%d %H:%M") if since else "아직 수집 전"
    template = Template((ROOT / "report.html").read_text(encoding="utf-8"))
    return template.substitute(
        site=escape(office or "미설정"), updated=updated,
        count=sum(status == "eligible" for _, _, status in entries),
        pending=sum(status == "review" for _, _, status in entries),
        excluded=sum(status == "excluded" for _, _, status in entries),
        options=options, notices="".join(card(bid, review, office, status) for bid, review, status in entries),
        cancelled=cancel_html, warning=warning, alerts=HUB_ALERTS,
    )


def refresh(days, api_factory=PublicBids):
    config = read_json(CONFIG, {})
    key = os.environ.get("G2B_SERVICE_KEY", "").strip() or config.get("service_key", "")
    office = config.get("office", "")
    saved = read_json(STATE, {})
    last = date(saved.get("updated", ""))
    now = datetime.now(KST)
    cached = saved.get("notices", {})
    reviews = read_json(REVIEWS, {})
    try:
        if not key:
            raise ServiceError("공공데이터포털 인증키를 설정하면 나라장터 공고를 불러올 수 있습니다.")
        # Repeat one previous calendar day to include records published during the last refresh.
        start = now - timedelta(days=days - 1)
        if last and days == 30:
            start = min(now, last) - timedelta(days=1)
        notices = collect(api_factory(key), start, now, cached, office)
        save_json(STATE, {"updated": now.isoformat(), "notices": notices})
        replace_text(REPORT, render(notices, now, office, now, reviews=reviews))
    except ServiceError as error:
        replace_text(REPORT, render(cached, now, office, last, str(error), reviews))
        raise


def save_review(number, scope, deadline, reason):
    office = read_json(CONFIG, {}).get("office", "")
    saved = read_json(STATE, {})
    notices = saved.get("notices", {})
    bid = notices.get(number)
    now = datetime.now(KST)
    if not bid or not bid.get("fingerprint") or not active(bid, now):
        raise ServiceError("최근 수집한 진행 중 공고번호를 입력해 주세요.")
    review = {"fingerprint": bid["fingerprint"], "scope": scope, "office": office, "reason": reason}
    if scope != "reject":
        parsed = date(deadline)
        latest = date(bid["closing"])
        if not parsed or parsed <= now or (latest and parsed > latest):
            raise ServiceError("공고문에서 확인한 다음 참가 마감을 입력해 주세요. 예: 2026-12-03 16:00")
        review["deadline"] = parsed.isoformat()
        if not matching_review(bid, review, office) or entry_status(bid, review, office, now) != "eligible":
            raise ServiceError("지역 정보 또는 참가 제한을 확인해 주세요. 이 공고는 현재 조건으로 추가할 수 없습니다.")
    reviews = read_json(REVIEWS, {})
    reviews[number] = review
    save_json(REVIEWS, reviews)
    replace_text(REPORT, render(notices, now, office, date(saved.get("updated", "")), reviews=reviews))


def open_page(target):
    if not webbrowser.open(target):
        print(target)


def main():
    parser = argparse.ArgumentParser(description="건축사사무소 나라장터 공고 목록")
    parser.add_argument("action", nargs="?", choices=("refresh", "setup", "alerts", "review"), default="refresh")
    parser.add_argument("number", nargs="?")
    parser.add_argument("--days", type=int, choices=range(1, 91), default=30, metavar="1~90")
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--scope", choices=("nationwide", "office", "reject"))
    parser.add_argument("--deadline", default="")
    parser.add_argument("--reason", default="")
    args = parser.parse_args()
    try:
        if args.action == "setup":
            setup()
        elif args.action == "alerts":
            open_page(HUB_ALERTS)
        elif args.action == "review":
            if not args.number or not args.scope:
                parser.error("review에는 공고번호와 --scope가 필요합니다.")
            save_review(args.number.upper(), args.scope, args.deadline, args.reason)
            print("원문 확인 결과를 반영했습니다.")
        else:
            try:
                refresh(args.days)
            finally:
                if REPORT.exists() and not args.no_open:
                    open_page(REPORT.as_uri())
            print(REPORT)
    except (ServiceError, OSError) as error:
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
