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


class NoAwards:
    def __init__(self, _key):
        pass

    def rows(self, operation, **params):
        return []


class AwardTests(unittest.TestCase):
    def test_fetch_day_and_recommend(self):
        import award_stats
        from datetime import date

        class Api:
            def rows(self, operation, **params):
                if operation == award_stats.OPENING:
                    return [{"bidNtceNo": f"B{i}", "bidNtceOrd": "000", "bidClsfcNo": "0", "rbidNo": "000",
                             "dminsttNm": "부산광역시교육청"} for i in range(6)]
                rows = []
                for i in range(6):
                    for j in range(15):
                        rows.append({"bidNtceNo": f"B{i}", "bidNtceOrd": "000", "bidClsfcNo": "0", "rbidNo": "000",
                                     "bssamt": "10000000", "plnprc": str(9_950_000 + i * 20_000),
                                     "bsisPlnprc": str(9_700_000 + j * 40_000)})
                return rows
        day = award_stats.fetch_day(Api(), date(2026, 11, 26))
        self.assertEqual(len(day), 6)
        self.assertEqual(next(iter(day.values()))[2], 3)          # 예비가격 ±3%
        history = {"bids": day}
        item = {"price_race": True, "base": 20_000_000, "lower_rate": "90", "range": ["-3", "+3"],
                "agency": "부산광역시교육청"}
        rec = award_stats.recommend(item, history)
        # 사정률 99.5~100.5(0.2 간격 6건), 60% 지점 100.14 → 20,000,000 × 100.14% × 90% = 18,025,200
        self.assertAlmostEqual(rec["amount"], 18_025_200, delta=1)
        self.assertGreater(rec["safe_amount"], rec["amount"])
        self.assertIn("부산광역시교육청 과거 6건", rec["basis"])
        self.assertIsNone(award_stats.recommend(dict(item, price_race=False), history))
        self.assertIsNone(award_stats.recommend(dict(item, range=["-2", "+2"]), history))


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
                self.assertEqual(daily.run(14, True, Fixture, NoAwards), 0)
                data = json.loads(files["OUTPUT"].read_text(encoding="utf-8"))
                got = {i["number"]: (i["group"], i["region"]) for i in data["items"]}
                self.assertEqual(got, {"A1": ("설계", "전국"), "A2": ("감리", "부산"), "A6": ("연구", "전국")})
                self.assertIn("새 공고 3건", sent[0])
                self.assertLessEqual(len(daily.kakao.clip(sent[0])), 200)
                # 다음 날 다시 돌리면 같은 공고는 '새 공고'가 아니다.
                daily.run(14, True, Fixture, NoAwards)
                self.assertIn("새 공고 0건", sent[1])

    def test_region_label_with_new_province_names(self):
        office = "부산광역시"
        self.assertEqual(daily.region_label([], office), "전국")
        self.assertEqual(daily.region_label(["부산광역시"], office), "부산")
        self.assertEqual(daily.region_label(["부산광역시 해운대구"], office), "부산 일부 구·군")
        self.assertIsNone(daily.region_label(["전남광주통합특별시 완도군"], office))
        self.assertEqual(daily.region_label(["경상남도", "부산광역시"], office), "부산")

    def test_research_needs_building_topic(self):
        from narajangteo import category
        self.assertEqual(category({"bidNtceNm": "동국대학교 생성형 AI 의존 비교 연구 용역"}), "")
        self.assertEqual(category({"bidNtceNm": "공공건축 기본구상 연구용역"}), "연구")
        # 실제 공고(2026-11)에서 잘못 잡혔던 예
        self.assertEqual(category({"bidNtceNm": "한국연구재단 주거래은행 사업자 선정"}), "")
        self.assertEqual(category({"bidNtceNm": "한국과학기술연구원 체육시설 관리용역계약"}), "")

    def test_api_failure_keeps_previous_list(self):
        def broken(_key):
            raise daily.ServiceError("조달청 API에 접속하지 못했습니다.")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            files = dict(STATE=path / "s.json", SEEN=path / "seen.json", OUTPUT=path / "bids.json",
                         SETTINGS=path / "settings.json")
            files["SETTINGS"].write_text(json.dumps(SETTINGS), encoding="utf-8")
            with patch.multiple(daily, **files), patch.dict("os.environ", {"G2B_SERVICE_KEY": "secret-x"}):
                self.assertEqual(daily.run(14, False, broken, NoAwards), 1)
                text = files["OUTPUT"].read_text(encoding="utf-8")
                self.assertIn("접속하지 못했습니다", text)
                self.assertNotIn("secret-x", text)


class CurlRetryTests(unittest.TestCase):
    def test_retries_after_empty_reply(self):
        import subprocess
        import narajangteo
        empty = subprocess.CompletedProcess([], 52, b"", b"curl: (52) Empty reply from server")
        good = subprocess.CompletedProcess([], 0, b'{"ok": 1}\n200', b"")
        with patch.object(narajangteo.subprocess, "run", side_effect=[empty, empty, good]) as run, \
                patch.object(narajangteo, "sleep") as wait:
            self.assertEqual(narajangteo.curl_get("https://example"), b'{"ok": 1}')
        self.assertEqual(run.call_count, 3)
        self.assertEqual([c.args[0] for c in wait.call_args_list], [5, 15])

    def test_gives_up_after_all_waits(self):
        import subprocess
        import narajangteo
        empty = subprocess.CompletedProcess([], 52, b"", b"curl: (52) Empty reply from server")
        with patch.object(narajangteo.subprocess, "run", return_value=empty) as run, \
                patch.object(narajangteo, "sleep"):
            with self.assertRaisesRegex(narajangteo.ServiceError, "Empty reply"):
                narajangteo.curl_get("https://example")
        self.assertEqual(run.call_count, 5)


class KakaoRetryTests(unittest.TestCase):
    def test_retries_connection_error_only(self):
        import kakao
        from urllib.error import URLError
        calls = []

        def flaky(request, timeout):
            calls.append(1)
            raise URLError(TimeoutError("timed out"))

        with patch.object(kakao, "urlopen", flaky), patch.object(kakao, "sleep") as wait:
            with self.assertRaisesRegex(kakao.KakaoError, "접속하지 못했습니다. \\(TimeoutError\\)"):
                kakao._post("https://example", {"a": 1})
        self.assertEqual(len(calls), 4)
        self.assertEqual([c.args[0] for c in wait.call_args_list], [5, 15, 30])


if __name__ == "__main__":
    unittest.main()
