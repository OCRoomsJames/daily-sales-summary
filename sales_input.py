"""Select and validate the Slack inputs before publishing a daily summary."""

import math
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


ET = ZoneInfo("America/New_York")
DATE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
CURRENCY = rf"(?:-\s*\$?|\$\s*-?)?\s*{NUMBER}(?:\.\d{{1,2}})?"
LABELS = {
    "revenue": r"Rev(?:enue)?",
    "adr": r"ADR",
    "revpar": r"Rev\s*Par",
    "rooms": r"Rooms?\s*Sold",
}
METRICS = {
    key: re.compile(
        rf"^[ \t]*(?:[•\-][ \t]+)?(?:{label})[ \t]*:?[ \t]*"
        rf"({CURRENCY if key != 'rooms' else '-?' + NUMBER})[ \t]*$",
        re.IGNORECASE | re.MULTILINE,
    )
    for key, label in LABELS.items()
}
SALES_NOTE = re.compile(
    r"\b(?:Rev(?:enue)?|ADR|Rev\s*Par|Rooms?\s*Sold|Beach\s*Sales)\b",
    re.IGNORECASE,
)
CORRECTION = re.compile(r"\b(?:correct(?:ed|ions?)?|revis(?:e|ed|ion))\b", re.IGNORECASE)


class ReportError(RuntimeError):
    """Only fixed descriptions, hotel names and business dates go in these errors."""


class ReportUnavailable(ReportError):
    """The hotel had no usable report, rather than a Slack service failure."""


class MissingReport(ReportUnavailable):
    """No report or sales update was found for the target date."""


def report_date(now=None):
    eastern = datetime.now(ET) if now is None else now.astimezone(ET)
    return eastern.date() - timedelta(days=1)


def read_history(client, channel_id, description):
    try:
        return client.conversations_history(channel=channel_id, limit=100).get("messages", [])
    except Exception:
        raise ReportError(f"Could not read Slack history for {description}.") from None


def date_matches(text):
    result = []
    for match in DATE.finditer(text):
        try:
            result.append((datetime.strptime(match[0], "%m/%d/%Y").date(), match))
        except ValueError:
            continue
    return result


def parse_section(text):
    text = text.replace("\r\n", "\n").replace("*", "").replace("_", "").replace("\u2212", "-")
    values = {}
    for key, pattern in METRICS.items():
        matches = pattern.findall(text)
        if len(matches) != 1:
            return None
        normalized = re.sub(r"[$,\s]", "", matches[0])
        try:
            value = int(normalized) if key == "rooms" else float(normalized)
            if not math.isfinite(value):
                return None
        except (ValueError, OverflowError):
            return None
        values[key] = value
    return values


def select_report(history, hotel, target):
    label = f"{hotel} for {target:%m/%d/%Y}"
    for message in history:  # Slack returns newest first.
        if message.get("subtype"):
            continue
        text = message.get("text", "")
        matches = date_matches(text)
        dates = [when for when, _ in matches]

        if len(matches) == 2 and dates[1] == target:
            older, newer = (match for _, match in matches)
            prior = parse_section(text[older.end():newer.start()])
            current = parse_section(text[newer.end():])
            if not 358 <= (target - dates[0]).days <= 372 or not prior or not current:
                raise ReportUnavailable(f"{label}: latest dated report is incomplete or invalid; waiting for a corrected full report.")
            if any(value < 0 for block in (prior, current) for value in block.values()):
                raise ReportUnavailable(f"{label}: report contains negative figures; waiting for a corrected full report.")
            row = {"hotel": hotel}
            for key in LABELS:
                row[f"{key}_2025"] = prior[key]
                row[f"{key}_2026"] = current[key]
            return row, dates[0], text

        if dates and target not in dates:
            continue
        correction = CORRECTION.search(text)
        if (target in dates and correction) or (
            SALES_NOTE.search(text) and (re.search(r"\d", text) or correction)
        ):
            raise ReportUnavailable(f"{label}: newer sales note is not a complete report; waiting for a corrected full report.")

    raise MissingReport(f"{label}: no complete report found.")
