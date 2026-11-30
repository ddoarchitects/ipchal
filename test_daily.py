from datetime import datetime
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

import daily
from narajangteo import KST, LICENSES, OTHER, REGIONS, SEARCH, SERVICES

NOW = datetime(2026, 11, 30, 12, tzinfo=KST)
SETTINGS = {"office": "부산광역시", "exclude_words": ["건설사업관리", "안전점검"]}


def row(no, title, **extra):
    return {"bidNtceNo": no, "bidNtceOrd": "000", "bidNtceNm": title, "dminsttNm": "기관",
            "bidNtceDt": "2026-11-29 09:00", "bidClseDt": "2099-12-09 17:00", **extra}


ROWS = [
    row("A1", "○○도서관 신축 건축설계 공모"),                  # 전국, 건축사 → 포함
    row("A2", "△△청사 건축공사 감리용역"),                    # 부산 제한 → 포함
    row("A3", "□□초 건축설계 용역"),                          # 서울 제한 → 제외
    row("A4", "◇◇센터 건설사업관리 용역"),                    # 제외 단어
    row("A5", "공공건축물 정기안전점검 용역"),                 # 제외 단어
    row("A6", "공공건축 기본구상 연구용역"),                   # 면허제한 없음 → 포함
    row("A7", "학교 건축 리모델링 설계 연구"),                 # 엔지니어링만 → 제외
    row("A8", "○○ 건축설계 용역", ntceKindNm="취소공고"),      # 취소 → 제외
]
LICENSE = {"A1": "건축사사무소", "A2": "건축사사무소", "A3": "건축사사무소",
           "A4": "건축사사무소", "A5": "건축사사무소", "A7": "엔지니어링사업자"}
REGION = {"A2": "부산광역시", "A3": "서울특별시"}


class Fixture:
    def __init__(self, _key):
        pass

    def rows(self, operation, **params):
        if operation == SEARCH:
            return [r for r in ROWS if LICENSE.get(r["bidNtceNo"]) == "건축사사무소"]
        if operation in {SERVICES, OTHER}:
            return ROWS if operation == SERVICES and params["inqryDiv"] == "1" else []
        no = params["bidNtceNo"]
        if operation == LICENSES:
            return [row(no, "", lcnsLmtNm=LICENSE[no])] if no in LICENSE else []
        if operation == REGIONS:
            return [row(no, "", prtcptPsblRgnNm=REGION[no])] if no in REGION else []
        raise AssertionError(operation)


class DailyTests(unittest.TestCase):
    def test_filters_and_message(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            files = dict(STATE=path / "s.json", SEEN=path / "seen.json", OUTPUT=path / "bids.json",
                         SETTINGS=path / "settings.json")
            files["SETTINGS"].write_text(json.dumps(SETTINGS), encoding="utf-8")
            sent = []
            with patch.multiple(daily, **files), patch.dict("os.environ", {"G2B_SERVICE_KEY": "x"}), \
                    patch.object(daily.kakao, "send", lambda text, url: sent.append(text)):
                self.assertEqual(daily.run(14, True, Fixture), 0)
                data = json.loads(files["OUTPUT"].read_text(encoding="utf-8"))
                got = {i["number"]: (i["group"], i["region"]) for i in data["items"]}
                self.assertEqual(got, {"A1": ("설계", "전국"), "A2": ("감리", "부산"), "A6": ("연구", "전국")})
                self.assertIn("새 공고 3건", sent[0])
                self.assertLessEqual(len(daily.kakao.clip(sent[0])), 200)
                # 다음 날 다시 돌리면 같은 공고는 '새 공고'가 아니다.
                daily.run(14, True, Fixture)
                self.assertIn("새 공고 0건", sent[1])

    def test_api_failure_keeps_previous_list(self):
        def broken(_key):
            raise daily.ServiceError("조달청 API에 접속하지 못했습니다.")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            files = dict(STATE=path / "s.json", SEEN=path / "seen.json", OUTPUT=path / "bids.json",
                         SETTINGS=path / "settings.json")
            files["SETTINGS"].write_text(json.dumps(SETTINGS), encoding="utf-8")
            with patch.multiple(daily, **files), patch.dict("os.environ", {"G2B_SERVICE_KEY": "secret-x"}):
                self.assertEqual(daily.run(14, False, broken), 1)
                text = files["OUTPUT"].read_text(encoding="utf-8")
                self.assertIn("접속하지 못했습니다", text)
                self.assertNotIn("secret-x", text)


if __name__ == "__main__":
    unittest.main()
