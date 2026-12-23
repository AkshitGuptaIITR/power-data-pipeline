"""Build the power table from the saved reports. No internet connection is needed.

    uv run run_pipeline.py                                   # dates and states from config.yaml
    uv run run_pipeline.py --states Kerala,Punjab            # other states, for this run only
    uv run run_pipeline.py --start 2026-12-18 --end 2026-12-18

Exit code: 0 = finished, 1 = failed (the power table is unchanged), 2 = bad input.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pipeline.build import read_power, run, write_csv
from pipeline.database import connect
from pipeline.settings import ROOT, InputError, load_settings


def show(value, width: int) -> str:
    return ("-" if value is None else f"{value:.2f}").rjust(width)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the power table from the saved reports.")
    parser.add_argument("--start", help="first supply date, such as 2026-12-16")
    parser.add_argument("--end", help="last supply date, such as 2026-12-22")
    parser.add_argument("--states", help="state names separated by commas")
    parser.add_argument("--samples", type=Path, default=ROOT / "data" / "samples", help="folder with the reports")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "power.db", help="SQLite database file")
    parser.add_argument("--out", type=Path, default=ROOT / "output" / "power.csv", help="CSV copy of the result")
    args = parser.parse_args()
    try:
        settings = load_settings(args.start, args.end, args.states)
        result = run(settings, args.samples, args.db)
    except InputError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        print(f"The run failed, and the power table was not changed.\n{type(error).__name__}: {error}",
              file=sys.stderr)
        return 1

    rows = read_power(args.db, settings)
    write_csv(rows, args.out)
    print(f"Run {result['run_id']}: {result['loaded']} files loaded, {result['rejected']} rejected; "
          f"{result['added']} rows added, {result['changed']} changed, {result['unchanged']} unchanged\n")
    print(f"{'State':<18}{'Date':<12}{'Required':>9}{'Supplied':>10}{'Shortfall':>11}{'%':>7}  Status")
    for row in rows:
        flags = f"  [{row['quality_flags']}]" if row["quality_flags"] else ""
        print(f"{row['state'][:17]:<18}{row['supply_date']:<12}{show(row['energy_required_mu'], 9)}"
              f"{show(row['energy_supplied_mu'], 10)}{show(row['energy_shortfall_mu'], 11)}"
              f"{show(row['shortfall_pct'], 7)}  {row['comparison_status']}{flags}")

    connection = connect(args.db)
    problems = connection.execute(
        "SELECT issue_key, status, times_seen, details FROM quality_issues "
        "WHERE last_run = ? ORDER BY issue_key", (result["run_id"],)).fetchall()
    connection.close()
    print(f"\nQuality issues seen in this run: {len(problems)}")
    for issue in problems:
        print(f"  {issue['issue_key']}  ({issue['status']}, seen {issue['times_seen']}x)\n      {issue['details']}")
    print(f"\nSaved: {args.db}\n       {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
