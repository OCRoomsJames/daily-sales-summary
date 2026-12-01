"""Exercise the workflow entry points without reading or posting real Slack data."""

import contextlib
import datetime
import io
import os
from pathlib import Path
import runpy
import sys
import tempfile
import traceback
import types
import unittest
from unittest.mock import patch

import sales_input


TODAY = datetime.datetime(2026, 12, 1, 8, 45, tzinfo=sales_input.ET)
HERE = Path(__file__).parent
ENV = {
    "SLACK_BOT_TOKEN": "test-token",
    "SLACK_FENWICK_CHANNEL": "fenwick",
    "SLACK_PARK_PLACE_CHANNEL": "park",
    "SLACK_SUMMARY_CHANNEL": "summary",
}
SENTINEL = "PRIVATE-FAKE-DIAGNOSTIC"


def report(current="11/30/2026", prior="12/01/2025", revenue="$1,201.50"):
    return (
        f"*{prior}*\n"
        "Revenue  $1,000.50\nADR $105.05\nRev Par $14.31\nRooms Sold  10\n\n"
        f"*{current}*\n"
        f"Revenue  {revenue}\nADR $110.05\nRevPAR $15.31\nRooms Sold  11\n"
    )


class FakeClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return TODAY.astimezone(tz) if tz else TODAY.replace(tzinfo=None)


class FakeSlack:
    def __init__(self):
        self.histories = {"fenwick": [report()], "park": [report()], "summary": []}
        self.posts = []
        self.history_error = False
        self.post_error = False

    def conversations_history(self, *, channel, limit):
        if self.history_error:
            raise RuntimeError(SENTINEL)
        return {"messages": [{"text": text} for text in self.histories[channel]]}

    def chat_postMessage(self, **message):
        if self.post_error:
            raise RuntimeError(SENTINEL)
        self.posts.append(message)


class EntryPointTests(unittest.TestCase):
    def setUp(self):
        self.slack = FakeSlack()
        sdk = types.ModuleType("slack_sdk")
        sdk.WebClient = lambda **kwargs: self.slack
        self.enterContext(patch.dict(sys.modules, {"slack_sdk": sdk}))
        self.enterContext(patch.dict(os.environ, ENV))
        self.enterContext(patch.object(sales_input, "datetime", FakeClock))

    def run_summary(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            runpy.run_path(str(HERE / "main.py"), run_name="__main__")
        return output.getvalue()

    def assert_holds(self, expected):
        with self.assertRaisesRegex(sales_input.ReportError, expected) as raised:
            self.run_summary()
        error = raised.exception
        rendered = "".join(traceback.format_exception(error))
        self.assertNotIn(SENTINEL, rendered)
        self.assertEqual(self.slack.posts, [])

    def test_complete_reports_post_both_properties_without_logged_figures(self):
        self.slack.histories["park"] = ["Please review revenue when you can.", report()]
        out = self.run_summary()
        self.assertEqual(out, "Daily sales summary posted for 11/30/2026.\n")
        self.assertEqual(len(self.slack.posts), 1)
        payload = self.slack.posts[0]
        self.assertEqual(payload["channel"], "summary")
        self.assertEqual(payload["text"].split(". ")[0], "Daily Sales Summary — 11/30/2026 vs 12/01/2025")
        rows = payload["blocks"][2]["rows"]
        self.assertEqual([row[0]["text"] for row in rows], ["Hotel", "Fenwick", "Park Place"])
        self.assertIn("$1,201.50", rows[2][1]["text"])

    def test_one_line_correction_holds_stale_data(self):
        self.slack.histories["park"] = [f"Actually revenue $700. {SENTINEL}", report()]
        self.assert_holds("newer sales note")

    def test_newer_full_replacement_wins(self):
        self.slack.histories["park"] = [report(revenue="$700"), "Actually revenue $700.", report()]
        self.run_summary()
        self.assertIn("$700.00", self.slack.posts[0]["blocks"][2]["rows"][2][1]["text"])

    def test_negative_currency_both_ways_is_flagged_not_posted(self):
        for amount in ("-$123.45", "$-123.45", "−$123.45"):
            with self.subTest(amount=amount):
                self.slack.histories["park"] = [report(revenue=amount) + SENTINEL]
                self.assert_holds("negative figures")

    def test_other_business_date_is_never_used(self):
        self.slack.histories["park"] = [report(current="11/29/2026")]
        self.assert_holds("no complete report found")

    def test_dated_correction_for_another_day_does_not_block(self):
        self.slack.histories["park"] = ["Corrected revenue for 11/29/2026 is $700", report()]
        self.run_summary()
        self.assertEqual(len(self.slack.posts), 1)

    def test_different_comparison_dates_are_flagged(self):
        self.slack.histories["park"] = [report(prior="11/30/2025")]
        self.assert_holds("different prior-year comparison dates")

    def test_truncated_dated_report_does_not_fall_back(self):
        self.slack.histories["park"] = [report().replace("Rooms Sold  11", SENTINEL), report()]
        self.assert_holds("incomplete or invalid")

    def test_slack_errors_do_not_leak_response(self):
        self.slack.history_error = True
        self.assert_holds("Could not read Slack history")
        self.slack.history_error = False
        self.slack.post_error = True
        self.assert_holds("did not confirm")

    def test_precheck_manual_still_proceeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(path), "GITHUB_EVENT_NAME": "workflow_dispatch"}):
                with self.assertRaises(SystemExit) as halted, contextlib.redirect_stdout(io.StringIO()):
                    runpy.run_path(str(HERE / "precheck.py"))
                self.assertEqual(halted.exception.code, 0)
            self.assertIn("should_run=true", path.read_text())

    def test_precheck_skips_duplicate_of_eastern_business_date(self):
        self.slack.histories["summary"] = ["Daily Sales Summary — 11/30/2026 vs 12/01/2025."]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(path), "GITHUB_EVENT_NAME": "schedule"}):
                with patch.object(datetime, "datetime", FakeClock), contextlib.redirect_stdout(io.StringIO()):
                    runpy.run_path(str(HERE / "precheck.py"))
            self.assertIn("should_run=false", path.read_text())

    def test_date_uses_eastern_business_day_not_utc(self):
        now = datetime.datetime(2026, 12, 1, 3, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(sales_input.report_date(now).isoformat(), "2026-11-29")

    def test_weekday_matched_december_comparison_can_be_same_calendar_year(self):
        row, prior, _ = sales_input.select_report(
            [{"text": report(current="12/31/2026", prior="01/01/2026")}],
            "Park Place", datetime.date(2026, 12, 31),
        )
        self.assertEqual(str(prior), "2026-01-01")
        self.assertEqual(row["rooms_2026"], 11)


if __name__ == "__main__":
    unittest.main()
