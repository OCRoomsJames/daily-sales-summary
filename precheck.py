import os
from datetime import datetime

from slack_sdk import WebClient

from sales_input import ET, read_history, report_date


client = WebClient(token=os.environ["SLACK_BOT_TOKEN"])


def set_output(value: bool, reason: str) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output_file:
            output_file.write(f"should_run={'true' if value else 'false'}\n")
            output_file.write(f"reason={reason}\n")

    print(reason)


def already_posted(report_date: str) -> bool:
    history = read_history(client, os.environ["SLACK_SUMMARY_CHANNEL"], "the summary channel")

    for message in history:
        text = message.get("text", "")
        if "Daily Sales Summary" in text and report_date in text:
            return True

    return False


event_name = os.environ.get("GITHUB_EVENT_NAME", "")

# Manual runs always proceed so you can still generate a report on demand.
if event_name == "workflow_dispatch":
    set_output(True, "Manual run requested; proceeding.")
    raise SystemExit(0)

# GitHub's scheduler can be delayed substantially. Accept delayed scheduled
# attempts through late morning, while duplicate protection ensures only one
# report is posted for each report date.
now_et = datetime.now(ET)
minutes_after_midnight = now_et.hour * 60 + now_et.minute
window_start = 8 * 60 + 30
window_end = 11 * 60 + 30

if not (window_start <= minutes_after_midnight <= window_end):
    set_output(
        False,
        f"Scheduled attempt arrived at {now_et:%I:%M %p ET}, outside the 8:30-11:30 AM window; skipping.",
    )
    raise SystemExit(0)

target = report_date(now_et).strftime("%m/%d/%Y")

if already_posted(target):
    set_output(False, f"Daily Sales Summary for {target} already exists; skipping duplicate.")
else:
    set_output(True, f"No Daily Sales Summary found for {target}; proceeding.")
