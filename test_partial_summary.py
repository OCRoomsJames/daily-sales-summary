"""Exercise the production entry points without real Slack credentials."""
import io
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sales_input


TARGET = date(2026, 12, 1)
ENV = dict(SLACK_BOT_TOKEN="fake", SLACK_FENWICK_CHANNEL="fenwick",
           SLACK_PARK_PLACE_CHANNEL="park", SLACK_SUMMARY_CHANNEL="summary")


def full(current="12/01/2026", prior="12/02/2025"):
    return {"text": f"{prior}\nRevenue $200\nADR $100\nRevPAR $40\nRooms Sold 2\n"
                    f"{current}\nRevenue $360\nADR $120\nRevPAR $60\nRooms Sold 3"}


class FakeSlack:
    def __init__(self, fenwick=(), park=(), error=None, post_error=False):
        self.histories = {"fenwick": fenwick, "park": park, "summary": []}
        self.error = error
        self.post_error = post_error
        self.posts = []

    def conversations_history(self, *, channel, limit):
        if channel == self.error:
            raise RuntimeError("fake private API response")
        return {"messages": self.histories[channel]}

    def chat_postMessage(self, **payload):
        if self.post_error:
            raise RuntimeError("fake private API response")
        self.posts.append(payload)


class PartialSummaryTests(unittest.TestCase):
    def run_summary(self, client):
        with (patch.dict(os.environ, ENV, clear=True),
              patch.dict(sys.modules, {"slack_sdk": SimpleNamespace(WebClient=lambda **_: client)}),
              patch.object(sales_input, "report_date", return_value=TARGET),
              redirect_stdout(io.StringIO())):
            try:
                runpy.run_path("main.py", run_name="__main__")
            except SystemExit as exc:
                self.assertEqual(exc.code, 0)
        self.assertEqual(len(client.posts), 1)
        return client.posts[0]

    def test_park_place_missing(self):
        result = self.run_summary(FakeSlack(fenwick=[full()], park=[full(current="11/30/2026")]))
        flat = str(result)
        self.assertIn("Park Place: No hotel sales figures reported for 12/01/2026.", result["text"])
        self.assertIn("Fenwick: revenue $360.00", result["text"])
        self.assertIn("12/02/2025", flat)
        for key in ("ADR Now / Prior", "RevPAR Now / Prior", "Rooms Now / Prior"):
            self.assertIn(key, flat)
        for key in ("Total Revenue", "largest revenue gain", "Beach Income", "$0.00"):
            self.assertNotIn(key, flat)

    def test_partial_uses_the_original_table_and_columns(self):
        partial = self.run_summary(FakeSlack(fenwick=[full()]))
        complete = self.run_summary(FakeSlack(fenwick=[full()], park=[full()]))
        partial_table = next(b for b in partial["blocks"] if b["type"] == "table")
        complete_table = next(b for b in complete["blocks"] if b["type"] == "table")
        self.assertEqual(partial_table["column_settings"], complete_table["column_settings"])
        self.assertEqual(partial_table["rows"][:2], complete_table["rows"][:2])
        self.assertEqual([c["text"] for c in partial_table["rows"][2]],
                         ["Park Place", "No figures reported", "—", "—", "—"])

    def test_incomplete_report_has_distinct_row_status(self):
        partial = self.run_summary(FakeSlack(
            fenwick=[full()], park=[{"text": "12/01/2026 corrected revenue $999.01"}],
        ))
        table = next(b for b in partial["blocks"] if b["type"] == "table")
        self.assertEqual([c["text"] for c in table["rows"][2]],
                         ["Park Place", "Corrected report needed", "—", "—", "—"])

    def test_fenwick_missing(self):
        result = self.run_summary(FakeSlack(park=[full()]))
        self.assertIn("Fenwick: No hotel sales figures reported", result["text"])
        self.assertIn("Park Place: revenue $360.00", result["text"])

    def test_both_missing(self):
        result = self.run_summary(FakeSlack())
        self.assertIn("0 of 2 hotels reported", result["text"])
        self.assertEqual(result["text"].count("No hotel sales figures reported"), 2)
        self.assertNotIn("$", str(result))

    def test_newer_incomplete_note_hides_older_report(self):
        result = self.run_summary(FakeSlack(
            fenwick=[full()], park=[{"text": "12/01/2026 corrected revenue $999.01"}, full()],
        ))
        self.assertIn("Park Place: No usable sales figures", result["text"])
        self.assertNotIn("$999.01", str(result))
        self.assertNotIn("Park Place: revenue", result["text"])

    def test_negative_report_does_not_publish_its_figures(self):
        bad = {"text": full()["text"].replace("$360", "-$360")}
        result = self.run_summary(FakeSlack(fenwick=[full()], park=[bad]))
        self.assertIn("Park Place: No usable sales figures", result["text"])
        self.assertNotIn("-$360", str(result))

    def test_both_valid_keep_existing_summary(self):
        result = self.run_summary(FakeSlack(fenwick=[full()], park=[full()]))
        self.assertIn("Total Revenue", str(result))
        self.assertIn("$720.00", str(result))
        self.assertIn("Management Read", str(result))

    def test_still_rejects_mismatched_prior_dates_for_full_summary(self):
        client = FakeSlack(fenwick=[full()], park=[full(prior="12/01/2025")])
        with self.assertRaisesRegex(sales_input.ReportError, "different prior-year"):
            self.run_summary(client)
        self.assertEqual(client.posts, [])

    def test_slack_read_error_is_not_missing_figures(self):
        client = FakeSlack(fenwick=[full()], error="park")
        with self.assertRaisesRegex(sales_input.ReportError, "Could not read Slack history for Park Place"):
            self.run_summary(client)
        self.assertEqual(client.posts, [])

    def test_slack_write_error_stays_an_error(self):
        with self.assertRaisesRegex(sales_input.ReportError, "Slack did not confirm"):
            self.run_summary(FakeSlack(fenwick=[full()], post_error=True))

    def test_precheck_recognizes_partial_post_as_existing(self):
        client = FakeSlack(fenwick=[full()])
        result = self.run_summary(client)
        client.histories["summary"] = [result]
        class Morning(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 2, 9, 0, tzinfo=tz)

        for event_name, expected in (("schedule", "false"), ("workflow_dispatch", "true")):
            with self.subTest(event=event_name), tempfile.TemporaryDirectory() as folder:
                output = Path(folder) / "output"
                env = dict(ENV, GITHUB_EVENT_NAME=event_name, GITHUB_OUTPUT=str(output))
                with (patch.dict(os.environ, env, clear=True),
                      patch.dict(sys.modules, {"slack_sdk": SimpleNamespace(WebClient=lambda **_: client)}),
                      patch("datetime.datetime", Morning),
                      patch.object(sales_input, "report_date", return_value=TARGET),
                      redirect_stdout(io.StringIO())):
                    try:
                        runpy.run_path("precheck.py", run_name="__main__")
                    except SystemExit as exc:
                        self.assertEqual(exc.code, 0)
                self.assertIn(f"should_run={expected}", output.read_text())


if __name__ == "__main__":
    unittest.main()
