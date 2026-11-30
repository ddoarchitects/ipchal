from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bid_report
from narajangteo import (
    KST, LICENSES, OTHER, REGIONS, SEARCH, SERVICES, ServiceError, active, category,
    classify, collect, decode_page, region_state, windows,
)


NOW = datetime(2026, 11, 30, 12, tzinfo=KST)
BASE_ROW = {
    "bidNtceNo": "TEST-1", "bidNtceOrd": "000", "bidNtceNm": "도서관 신축 설계공모",
    "bidNtceDt": "2026-11-27 09:00", "bidClseDt": "2026-12-09 17:00",
}


class FixtureApi:
    def __init__(self, revised=False):
        self.revised = revised

    def rows(self, operation, **params):
        if operation in {SERVICES, SEARCH}:
            if params["inqryDiv"] == "3":
                return [dict(BASE_ROW, bidNtceOrd="001", ntceKindNm="취소공고")] if self.revised else []
            return [BASE_ROW]
        if operation == LICENSES:
            return [dict(BASE_ROW, lcnsLmtNm="건축사사무소", permsnIndstrytyList="4817")]
        if operation == REGIONS:
            return [dict(BASE_ROW, prtcptPsblRgnNm="부산광역시")]
        if operation == OTHER:
            return []
        raise AssertionError(operation)


class BidReportTests(unittest.TestCase):
    def test_architect_match_and_competition_deadlines(self):
        bids = collect(FixtureApi(), NOW, NOW, {}, "부산 해운대구")
        bid = bids["TEST-1"]
        self.assertTrue(active(bid, NOW))
        self.assertTrue(bid["industry"])
        self.assertEqual(bid["region_state"], "본점과 지역 표기 일치")
        report = bid_report.render(bids, NOW, "부산 해운대구", NOW)
        self.assertIn("공모 참가등록</dt><dd>공고문에서 확인", report)
        self.assertIn("나라장터 입찰마감</dt><dd>2026.12.09 17:00", report)

    def test_cancelled_revision_replaces_prior_candidate(self):
        bids = collect(FixtureApi(), NOW, NOW, {}, "")
        updated = collect(FixtureApi(revised=True), NOW, NOW, bids, "")
        bid = updated["TEST-1"]
        self.assertEqual(bid["revision"], 1)
        self.assertFalse(active(bid, NOW))
        self.assertIn("최근 취소공고 (1)", bid_report.render(updated, NOW, "", NOW))

    def test_region_and_trade_screening(self):
        self.assertEqual(region_state(["부산광역시 기장군"], "부산"), "시·군·구 확인")
        self.assertEqual(
            region_state(["부산광역시 기장군"], "부산광역시 해운대구"), "본점과 지역 표기 다름",
        )
        self.assertEqual(category({"bidNtceNm": "초등학교 전기공사 설계용역"}), "")
        self.assertEqual(category({"bidNtceNm": "노후 건축물 해체감리 용역"}), "해체")

    def test_nationwide_work_requires_source_review_and_valid_deadline(self):
        bid = classify(dict(BASE_ROW, cmmnSpldmdMethdNm="공동이행 허용"), [], [], True, "부산")
        self.assertEqual(bid_report.entry_status(bid, {}, "부산", NOW), "review")
        self.assertIn('data-status="review" hidden', bid_report.render({"TEST-1": bid}, NOW, "부산", NOW))
        review = {
            "scope": "nationwide", "fingerprint": bid["fingerprint"], "deadline": "2026-12-02 16:00",
        }
        rendered = bid_report.render({"TEST-1": bid}, NOW, "부산", NOW, reviews={"TEST-1": review})
        self.assertIn('data-status="eligible"', rendered)
        self.assertIn("전국 단독 가능", rendered)
        self.assertIn("다음 참가 마감</dt><dd>2026.12.02 16:00", rendered)
        self.assertEqual(bid_report.entry_status(bid, review, "부산", datetime(2026, 12, 4, 12, tzinfo=KST)), "closed")

    def test_mandatory_conditions_override_review(self):
        row = dict(BASE_ROW, pqEvalYn="Y", arsltCmptYn="Y", rgnDutyJntcontrctRt="49.0")
        bid = classify(row, [], [], True, "부산")
        review = {"scope": "nationwide", "deadline": "2026-12-02 16:00"}
        self.assertEqual(bid["exclusions"], ["PQ 사전심사", "입찰참가 실적 제한", "지역의무공동도급"])
        self.assertEqual(bid_report.entry_status(bid, review, "부산", NOW), "excluded")

    def test_local_review_is_bound_to_office_and_latest_notice(self):
        allowed = [{"prtcptPsblRgnNm": "부산광역시"}]
        bid = classify(BASE_ROW, [], allowed, True, "부산 해운대구")
        review = {
            "scope": "office", "office": "부산 해운대구",
            "fingerprint": bid["fingerprint"], "deadline": "2026-12-02 16:00",
        }
        self.assertEqual(bid_report.entry_status(bid, review, "부산 해운대구", NOW), "eligible")
        self.assertEqual(bid_report.matching_review(bid, review, "울산 남구"), {})
        self.assertEqual(bid_report.entry_status(bid, {}, "울산 남구", NOW), "excluded")
        changed = classify(dict(BASE_ROW, chgDt="2026-11-30 11:00"), [], allowed, True, "부산 해운대구")
        self.assertEqual(bid_report.matching_review(changed, review, "부산 해운대구"), {})

    def test_api_no_data_and_gateway_error(self):
        self.assertEqual(
            decode_page(b'{"response":{"header":{"resultCode":"03","resultMsg":"NODATA_ERROR"}}}'),
            ([], 0),
        )
        with self.assertRaisesRegex(ServiceError, "오류 코드 30"):
            decode_page(b"<OpenAPI_ServiceResponse><cmmMsgHeader>"
                        b"<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")

    def test_query_windows_never_exceed_seven_calendar_days(self):
        start = datetime(2026, 11, 22, 11, tzinfo=KST)
        spans = list(windows(start, NOW))
        self.assertEqual([span["inqryBgnDt"] for span in spans], ["202611220000", "202611290000"])
        self.assertEqual([span["inqryEndDt"] for span in spans], ["202611282359", "202611302359"])

    def test_refresh_preserves_previous_state_if_api_fails(self):
        bid = classify(BASE_ROW, [], [], True, "")
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as root:
            path = Path(root)
            state, report, config = path / "state.json", path / "index.html", path / "config.json"
            bid_report.save_json(state, {"updated": NOW.isoformat(), "notices": {"TEST-1": bid}})
            snapshot = state.read_bytes()
            bid_report.save_json(config, {"service_key": "fixture-secret"})

            def unavailable(_key):
                raise ServiceError("조달청 API에 접속하지 못했습니다.")

            with patch.multiple(bid_report, STATE=state, REPORT=report, CONFIG=config):
                with self.assertRaises(ServiceError):
                    bid_report.refresh(30, unavailable)
            self.assertEqual(snapshot, state.read_bytes())
            self.assertIn("조달청 API에 접속하지 못했습니다.", report.read_text(encoding="utf-8"))
            self.assertNotIn("fixture-secret", report.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
