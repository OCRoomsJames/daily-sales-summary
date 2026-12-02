import os
import re

from slack_sdk import WebClient

from sales_input import (
    MissingReport, ReportError, ReportUnavailable, read_history, report_date, select_report,
)


client = WebClient(token=os.environ["SLACK_BOT_TOKEN"])

CHANNELS = {
    "Fenwick": os.environ["SLACK_FENWICK_CHANNEL"],
    "Park Place": os.environ["SLACK_PARK_PLACE_CHANNEL"],
}


def extract_beach_income(text: str, labels: list[str]) -> float:
    for label in labels:
        match = re.search(
            rf"\b{label}\b\s*:?\s*\$?\s*([\d,]+(?:\.\d+)?)",
            text,
            flags=re.IGNORECASE,
        )

        if match:
            return float(match.group(1).replace(",", ""))

    return 0.0


def percent_change(current: float, prior: float) -> float:
    if prior == 0:
        return 0.0

    return (current - prior) / prior * 100


def money(value: float) -> str:
    return f"${value:,.2f}"


def signed_money(value: float) -> str:
    sign = "+" if value >= 0 else "-"
    return f"{sign}${abs(value):,.2f}"


def signed_percent(value: float) -> str:
    sign = "+" if value >= 0 else "-"
    return f"{sign}{abs(value):.1f}%"


def signed_number(value: int) -> str:
    if value > 0:
        return f"+{value}"

    return str(value)


def performance_indicator(change: float, flat_threshold: float = 1.0) -> str:
    if abs(change) <= flat_threshold:
        return "⚪"

    if change > 0:
        return "🟢"

    return "🔴"


def rooms_indicator(change: int) -> str:
    if change == 0:
        return "⚪"

    if change > 0:
        return "🟢"

    return "🔴"


def number_word(value: int) -> str:
    words = {
        0: "zero",
        1: "one",
        2: "two",
        3: "three",
        4: "four",
        5: "five",
        6: "six",
        7: "seven",
        8: "eight",
        9: "nine",
        10: "ten",
    }

    return words.get(value, str(value))


def join_names(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]

    if len(names) == 2:
        return f"{names[0]} and {names[1]}"

    return f"{', '.join(names[:-1])}, and {names[-1]}"


def raw_cell(text: str) -> dict:
    return {
        "type": "raw_text",
        "text": text,
    }


def add_comparisons(row):
    row["revenue_change"] = (
        row["revenue_2026"]
        - row["revenue_2025"]
    )

    row["revenue_pct"] = percent_change(
        row["revenue_2026"],
        row["revenue_2025"],
    )

    row["adr_pct"] = percent_change(
        row["adr_2026"],
        row["adr_2025"],
    )

    row["revpar_pct"] = percent_change(
        row["revpar_2026"],
        row["revpar_2025"],
    )

    row["rooms_change"] = (
        row["rooms_2026"]
        - row["rooms_2025"]
    )
    return row


def build_table(rows_by_hotel, unavailable):
    table_rows = [
        [
            raw_cell("Hotel"),
            raw_cell("Revenue Now / Prior"),
            raw_cell("ADR Now / Prior"),
            raw_cell("RevPAR Now / Prior"),
            raw_cell("Rooms Now / Prior"),
        ]
    ]


    for hotel in CHANNELS:
        if hotel in unavailable:
            status = "No figures reported" if unavailable[hotel].startswith("No hotel") else "Corrected report needed"
            table_rows.append([raw_cell(hotel), raw_cell(status), *[raw_cell("—") for _ in range(3)]])
            continue
        row = rows_by_hotel[hotel]
        revenue_cell = (
            f"{money(row['revenue_2026'])} / "
            f"{money(row['revenue_2025'])}\n"
            f"{performance_indicator(row['revenue_pct'])} "
            f"{signed_percent(row['revenue_pct'])}"
        )

        adr_cell = (
            f"{money(row['adr_2026'])} / "
            f"{money(row['adr_2025'])}\n"
            f"{performance_indicator(row['adr_pct'])} "
            f"{signed_percent(row['adr_pct'])}"
        )

        revpar_cell = (
            f"{money(row['revpar_2026'])} / "
            f"{money(row['revpar_2025'])}\n"
            f"{performance_indicator(row['revpar_pct'])} "
            f"{signed_percent(row['revpar_pct'])}"
        )

        rooms_cell = (
            f"{row['rooms_2026']} / "
            f"{row['rooms_2025']}\n"
            f"{rooms_indicator(row['rooms_change'])} "
            f"{signed_number(row['rooms_change'])}"
        )

        table_rows.append(
            [
                raw_cell(row["hotel"]),
                raw_cell(revenue_cell),
                raw_cell(adr_cell),
                raw_cell(revpar_cell),
                raw_cell(rooms_cell),
            ]
        )


    return {
        "type": "table",
        "column_settings": [
            {
                "align": "left",
                "is_wrapped": True,
            },
            {
                "align": "right",
                "is_wrapped": True,
            },
            {
                "align": "right",
                "is_wrapped": True,
            },
            {
                "align": "right",
                "is_wrapped": True,
            },
            {
                "align": "right",
                "is_wrapped": True,
            },
        ],
        "rows": table_rows,
    }


def publish(text, blocks, current_date):
    try:
        client.chat_postMessage(
            channel=os.environ["SLACK_SUMMARY_CHANNEL"],
            text=text,
            blocks=blocks,
        )
    except Exception:
        raise ReportError(
            "Slack did not confirm the daily sales summary post. Check the summary channel before retrying."
        ) from None

    print(f"Daily sales summary posted for {current_date}.")


def publish_partial(reports, rows_by_hotel, unavailable, current_date):
    coverage = f"{len(reports)} of {len(CHANNELS)} hotels reported."
    header = f"Daily Sales Summary for {current_date}. {coverage}"
    comparison = f"*{current_date}*"
    if reports:
        prior = next(iter(reports.values()))[1]
        comparison += f" compared with *{prior:%m/%d/%Y}*"
    fallback = [header]
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Daily Sales Summary", "emoji": True},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"{comparison} · {coverage}"}],
        },
    ]
    for hotel in CHANNELS:
        if hotel in unavailable:
            status = unavailable[hotel]
            fallback.append(f"{hotel}: {status}")
        else:
            row = rows_by_hotel[hotel]
            fallback.append(f"{hotel}: revenue {money(row['revenue_2026'])}; {row['rooms_2026']} rooms sold.")
    blocks.append(build_table(rows_by_hotel, unavailable))
    if reports:
        note = "Portfolio totals and rankings omitted because not all hotels reported."
        fallback.append(note)
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": note}]})
    publish(" ".join(fallback), blocks, current_date)


target = report_date()
current_date = target.strftime("%m/%d/%Y")
reports, unavailable = {}, {}
for hotel, channel_id in CHANNELS.items():
    history = read_history(client, channel_id, hotel)
    try:
        reports[hotel] = select_report(history, hotel, target)
    except MissingReport:
        unavailable[hotel] = f"No hotel sales figures reported for {current_date}."
    except ReportUnavailable:
        unavailable[hotel] = "No usable sales figures. A complete, corrected report is needed."

rows_by_hotel = {hotel: add_comparisons(report[0]) for hotel, report in reports.items()}
if unavailable:
    publish_partial(reports, rows_by_hotel, unavailable, current_date)
    raise SystemExit(0)

rows = list(rows_by_hotel.values())
prior = reports["Fenwick"][1]
if reports["Park Place"][1] != prior:
    raise ReportError("Fenwick and Park Place have different prior-year comparison dates; no summary posted.")

prior_date = prior.strftime("%m/%d/%Y")


total_revenue_2026 = sum(
    row["revenue_2026"]
    for row in rows
)

total_revenue_2025 = sum(
    row["revenue_2025"]
    for row in rows
)

total_revenue_change = (
    total_revenue_2026
    - total_revenue_2025
)

total_revenue_pct = percent_change(
    total_revenue_2026,
    total_revenue_2025,
)

total_rooms_2026 = sum(
    row["rooms_2026"]
    for row in rows
)

total_rooms_2025 = sum(
    row["rooms_2025"]
    for row in rows
)

total_rooms_change = (
    total_rooms_2026
    - total_rooms_2025
)


park_place_beach = extract_beach_income(
    reports["Park Place"][2],
    ["Beach Sales"],
)

largest_gain = max(
    rows,
    key=lambda item: item["revenue_change"],
)

largest_decline = min(
    rows,
    key=lambda item: item["revenue_change"],
)

flat_hotels = [
    row["hotel"]
    for row in rows
    if abs(row["revenue_pct"]) <= 1.0
]


if total_revenue_change >= 0:
    overall_sentence = (
        f"Revenue increased *{abs(total_revenue_pct):.1f}%*"
    )
else:
    overall_sentence = (
        f"Revenue decreased *{abs(total_revenue_pct):.1f}%*"
    )


if total_rooms_change > 0:
    overall_sentence += (
        f" while selling *{number_word(total_rooms_change)} "
        f"additional "
        f"{'room' if total_rooms_change == 1 else 'rooms'}*."
    )
elif total_rooms_change < 0:
    overall_sentence += (
        f" while selling *{number_word(abs(total_rooms_change))} "
        f"fewer "
        f"{'room' if abs(total_rooms_change) == 1 else 'rooms'}*."
    )
else:
    overall_sentence += (
        " while selling the same number of rooms."
    )


summary_sentences = [overall_sentence]


if largest_gain["revenue_change"] > 0:
    gain_sentence = (
        f"{largest_gain['hotel']} posted the largest revenue gain, "
        f"up *{money(largest_gain['revenue_change'])} "
        f"({signed_percent(largest_gain['revenue_pct'])})*"
    )

    if (
        largest_gain["adr_pct"] < -1.0
        and largest_gain["rooms_change"] > 0
    ):
        gain_sentence += (
            f", despite ADR decreasing "
            f"*{abs(largest_gain['adr_pct']):.1f}%*, "
            f"with *{number_word(largest_gain['rooms_change'])} "
            f"additional rooms sold*."
        )
    elif largest_gain["adr_pct"] > 1.0:
        gain_sentence += (
            f", with ADR up "
            f"*{largest_gain['adr_pct']:.1f}%*."
        )
    elif largest_gain["rooms_change"] > 0:
        gain_sentence += (
            f", with *{number_word(largest_gain['rooms_change'])} "
            f"additional rooms sold*."
        )
    else:
        gain_sentence += "."

    summary_sentences.append(gain_sentence)


if largest_decline["revenue_change"] < 0:
    decline_sentence = (
        f"{largest_decline['hotel']} experienced the largest "
        f"year-over-year decline. Revenue fell "
        f"*{abs(largest_decline['revenue_pct']):.1f}%*"
    )

    decline_details = []

    if largest_decline["adr_pct"] < -1.0:
        decline_details.append(
            f"ADR down "
            f"*{abs(largest_decline['adr_pct']):.1f}%*"
        )

    if largest_decline["rooms_change"] < 0:
        decline_details.append(
            f"occupancy off "
            f"*{number_word(abs(largest_decline['rooms_change']))} "
            f"{'room' if abs(largest_decline['rooms_change']) == 1 else 'rooms'}*"
        )

    if decline_details:
        decline_sentence += (
            f", with {' and '.join(decline_details)}."
        )
    else:
        decline_sentence += "."

    summary_sentences.append(decline_sentence)


other_flat_hotels = [
    hotel
    for hotel in flat_hotels
    if hotel not in {
        largest_gain["hotel"],
        largest_decline["hotel"],
    }
]

if other_flat_hotels:
    summary_sentences.append(
        f"{join_names(other_flat_hotels)} finished "
        f"essentially flat compared with last year."
    )


table_block = build_table(rows_by_hotel, unavailable)

blocks = [
    {
        "type": "header",
        "text": {
            "type": "plain_text",
            "text": "Daily Sales Summary",
            "emoji": True,
        },
    },
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": (
                    f"*{current_date}* compared with "
                    f"*{prior_date}*"
                ),
            }
        ],
    },
    table_block,
    {
        "type": "section",
        "fields": [
            {
                "type": "mrkdwn",
                "text": (
                    f"*Total Revenue*\n"
                    f"{money(total_revenue_2026)} vs "
                    f"{money(total_revenue_2025)}\n"
                    f"{performance_indicator(total_revenue_pct)} "
                    f"*{signed_money(total_revenue_change)} "
                    f"({signed_percent(total_revenue_pct)})*"
                ),
            },
            {
                "type": "mrkdwn",
                "text": (
                    f"*Total Rooms Sold*\n"
                    f"{total_rooms_2026} vs "
                    f"{total_rooms_2025}\n"
                    f"{rooms_indicator(total_rooms_change)} "
                    f"*{signed_number(total_rooms_change)}*"
                ),
            },
        ],
    },
    {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": (
                f"*Beach Income:* "
                f"Park Place *{money(park_place_beach)}*"
            ),
        },
    },
    {
        "type": "divider",
    },
    {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": (
                "*Management Read*\n"
                + " ".join(summary_sentences)
            ),
        },
    },
]


fallback_text = (
    f"Daily Sales Summary — {current_date} vs {prior_date}. "
    f"Revenue {signed_percent(total_revenue_pct)}; "
    f"rooms sold {signed_number(total_rooms_change)}."
)


publish(fallback_text, blocks, current_date)
