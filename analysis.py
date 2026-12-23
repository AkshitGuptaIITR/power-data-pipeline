"""Example analysis of the power table, written to output/analysis.md.

    uv run analysis.py                       # dates and states from config.yaml
    uv run analysis.py --states Kerala       # part of the table

It only reads the database. Every figure and finding is worked out from the table, so the report
stays correct if the data is corrected.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
from pathlib import Path

from pipeline.settings import ROOT, InputError, Settings, load_settings

# Percentages are total shortfall / total required, not an average of daily percentages,
# and days without data are left out of both.
STATES = """
SELECT state,
       COUNT(energy_required_mu)                      AS days,
       ROUND(SUM(energy_required_mu), 2)              AS required,
       ROUND(SUM(energy_supplied_mu), 2)              AS supplied,
       ROUND(SUM(energy_shortfall_mu), 2)             AS shortfall,
       ROUND(100 * SUM(energy_shortfall_mu) / SUM(energy_required_mu), 2) AS pct,
       COALESCE(SUM(energy_shortfall_mu > 0), 0)      AS short_days,
       ROUND(100 * SUM(energy_shortfall_mu) / SUM(SUM(energy_shortfall_mu)) OVER (), 1) AS share
FROM week GROUP BY state ORDER BY SUM(energy_shortfall_mu) DESC, state"""

DAYS = "SELECT supply_date, state, shortfall_pct FROM week ORDER BY supply_date, state"

WORST = """
WITH ranked AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY state ORDER BY energy_shortfall_mu DESC, supply_date) AS worst,
              ROW_NUMBER() OVER (PARTITION BY state ORDER BY energy_required_mu DESC, supply_date) AS highest
    FROM week WHERE energy_required_mu IS NOT NULL)
SELECT w.state, w.supply_date AS worst_day, w.energy_shortfall_mu AS shortfall, w.shortfall_pct AS pct,
       w.energy_required_mu AS required, h.supply_date AS highest_day, h.energy_required_mu AS highest_required
FROM ranked w JOIN ranked h ON h.state = w.state AND h.highest = 1
WHERE w.worst = 1 AND w.energy_shortfall_mu > 0 ORDER BY w.energy_shortfall_mu DESC, w.state"""

# Each state's worst day compared with the day before it, if the day before is in the table.
CHANGES = """
SELECT w.state, w.supply_date,
       ROUND(w.energy_required_mu  - b.energy_required_mu, 2)  AS required,
       ROUND(w.energy_supplied_mu  - b.energy_supplied_mu, 2)  AS supplied,
       ROUND(w.energy_shortfall_mu - b.energy_shortfall_mu, 2) AS shortfall
FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY state ORDER BY energy_shortfall_mu DESC, supply_date) AS worst
      FROM week WHERE energy_shortfall_mu > 0) w
JOIN week b ON b.state = w.state AND b.supply_date = DATE(w.supply_date, '-1 day')
WHERE w.worst = 1 AND b.energy_required_mu IS NOT NULL
ORDER BY w.energy_shortfall_mu DESC, w.state"""

TRUST = """
SELECT state, COUNT(*) AS days,
       SUM(comparison_status = 'agreed')        AS agreed,
       SUM(comparison_status = 'conflict')      AS conflict,
       SUM(comparison_status = 'single_source') AS single,
       SUM(comparison_status = 'missing')       AS missing,
       MAX(ABS(supplied_diff_mu))               AS supplied_diff,
       MAX(ABS(shortfall_diff_mu))              AS shortfall_diff,
       SUM(quality_flags <> '')                 AS flagged
FROM week GROUP BY state ORDER BY state"""


def day(value: str) -> str:
    date = dt.date.fromisoformat(value)
    return f"{date:%a} {date.day} {date:%b}"


def number(value) -> str:
    return "-" if value is None else f"{value:.2f}"


def change(value) -> str:
    return "-" if value is None else f"{value:+.2f}"


def listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def table(headings: list[str], rows: list[list]) -> str:
    lines = [headings, ["---"] * len(headings), *rows]
    return "\n".join("| " + " | ".join(str(cell) for cell in line) + " |" for line in lines)


def findings(states, worst, changes, trust) -> list[str]:
    """Plain sentences, each worked out from the query results."""
    found = []
    known = [row for row in states if row["days"]]
    total = sum(row["shortfall"] for row in known)
    if not known:
        return ["There is no data for these dates and states."]
    if total == 0:
        return ["No shortfall was reported for these dates and states."]

    top = known[0]
    by_rate = sorted(known, key=lambda row: -row["pct"])
    if len(known) > 1:
        text = f"**{top['state']} has most of the shortfall in energy terms:** " if top["share"] > 50 else (
            f"**{top['state']} has the largest shortfall in energy terms:** ")
        found.append(f"{text}{number(top['shortfall'])} of {number(total)} MU ({top['share']:.0f}%).")
        first, second = by_rate[:2]
        if first["pct"] - second["pct"] < 0.1:
            found.append(f"**As a share of what each state needed, {first['state']} and {second['state']} are "
                         f"practically level:** {number(first['pct'])}% and {number(second['pct'])}%. "
                         "Looking only at MU would hide this, because the states differ in size.")
        else:
            found.append(f"**{first['state']} has the highest shortfall rate:** {number(first['pct'])}% of what it "
                         f"needed, followed by {second['state']} at {number(second['pct'])}%.")

    same = [row["state"] for row in worst if row["worst_day"] == row["highest_day"]]
    if same:
        found.append(f"**In {listed(same)}, the worst day was also the day with the highest requirement.**")
    for row in worst:
        if row["state"] not in same:
            text = (f"**In {row['state']}, it was not:** " if same
                    else f"**In {row['state']}, the worst day was not the day with the highest requirement:** ")
            text += (f"the shortfall peaked on {day(row['worst_day'])}, while the requirement peaked on "
                     f"{day(row['highest_day'])}.")
            step = next((c for c in changes if c["state"] == row["state"]), None)
            if step and step["required"] > 0 > step["supplied"]:
                text += (f" On {day(row['worst_day'])} the requirement rose by {number(step['required'])} MU from "
                         f"the day before, while supply fell by {number(-step['supplied'])} MU.")
            found.append(text)

    single = [row["state"] for row in trust if row["single"] == row["days"]]
    if single:
        found.append(f"**{listed(single)}'s figures are less certain,** because no second source covers "
                     f"{'it' if len(single) == 1 else 'them'}.")
    conflicts = [row["state"] for row in trust if row["conflict"]]
    if conflicts:
        found.append(f"**The sources disagree on at least one day for {listed(conflicts)}.** "
                     "Check those rows before relying on them.")
    return found


def report(connection: sqlite3.Connection, settings: Settings) -> str:
    codes = [state.code for state in settings.states]
    connection.execute(
        f"""CREATE TEMP TABLE week AS SELECT * FROM power
            WHERE supply_date BETWEEN ? AND ? AND state_code IN ({', '.join('?' * len(codes))})""",
        (settings.dates[0].isoformat(), settings.dates[-1].isoformat(), *codes))
    states, days, worst, changes, trust = (
        connection.execute(sql).fetchall() for sql in (STATES, DAYS, WORST, CHANGES, TRUST))
    if not states:
        raise InputError("the power table has no rows for these dates and states; run run_pipeline.py first")

    names = sorted({row["state"] for row in days})
    by_day: dict[str, dict] = {}
    for row in days:
        by_day.setdefault(row["supply_date"], {})[row["state"]] = row["shortfall_pct"]

    parts = [
        "# Example analysis",
        f"{listed(names)}, {day(settings.dates[0].isoformat())} to {day(settings.dates[-1].isoformat())} "
        f"{settings.dates[-1].year}. Energy is in million units (MU, the same as GWh).",
        "This file is written by `uv run analysis.py`. Edit the script, not this file.",
        "## Main findings",
        "\n".join(f"- {text}" for text in findings(states, worst, changes, trust)),
        "## Which state fell shortest?",
        table(["State", "Days with data", "Required", "Supplied", "Shortfall", "Shortfall %", "Days with a shortfall"],
              [[r["state"], r["days"], number(r["required"]), number(r["supplied"]), number(r["shortfall"]),
                number(r["pct"]), r["short_days"]] for r in states]),
        "The percentage is total shortfall ÷ total required, not an average of the daily percentages.",
        "## How did the shortfall change from day to day?",
        "Shortfall as a percentage of what was required:",
        table(["Day", *names], [[day(date), *(number(row.get(name)) for name in names)]
                                for date, row in by_day.items()]),
    ]
    if worst:
        parts += [
            "## Was the worst day the day with the highest requirement?",
            table(["State", "Worst day", "Shortfall", "%", "Required that day", "Highest requirement", "On"],
                  [[r["state"], day(r["worst_day"]), number(r["shortfall"]), number(r["pct"]), number(r["required"]),
                    number(r["highest_required"]), day(r["highest_day"])] for r in worst])]
    if changes:
        parts += [
            "What changed on the worst day, compared with the day before (where that day is included):",
            table(["State", "Day", "Required", "Supplied", "Shortfall"],
                  [[r["state"], day(r["supply_date"]), change(r["required"]), change(r["supplied"]),
                    change(r["shortfall"])] for r in changes])]
    parts += [
        "## How far can the figures be trusted?",
        table(["State", "Sources agree", "Sources disagree", "One source only", "No data",
               "Largest supplied difference", "Largest shortfall difference", "Days with a warning"],
              [[r["state"], r["agreed"], r["conflict"], r["single"], r["missing"], number(r["supplied_diff"]),
                number(r["shortfall_diff"]), r["flagged"]] for r in trust]),
        "The middle columns count days; the differences are in MU. Agreement shows that two reports are consistent. "
        "It does not prove the figure, because both rely on data from the states and utilities.",
        "## What this cannot tell you",
        "- **Why** a shortfall happened. The table has no cause, such as an outage or a lack of supply.\n"
        "- **Whether anyone lost power.** Zero means no shortfall was reported.\n"
        "- **What usually happens.** One week is too short to show a trend, a season or a weekend effect.\n"
        "- **An exact ranking of states.** States may estimate shortage in different ways, "
        "so small differences between them mean little.",
    ]
    return "\n\n".join(parts) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Write an example analysis of the power table.")
    parser.add_argument("--start", help="first supply date, such as 2026-12-16")
    parser.add_argument("--end", help="last supply date, such as 2026-12-22")
    parser.add_argument("--states", help="state names separated by commas")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "power.db")
    parser.add_argument("--out", type=Path, default=ROOT / "output" / "analysis.md")
    args = parser.parse_args()
    if not args.db.exists():
        print(f"No database at {args.db}. Run this first: uv run run_pipeline.py", file=sys.stderr)
        return 2
    connection = sqlite3.connect(f"{args.db.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        text = report(connection, load_settings(args.start, args.end, args.states))
    except InputError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    finally:
        connection.close()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(text.replace("÷", "/"))  # some Windows terminals cannot print the sign
    print(f"Saved: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
