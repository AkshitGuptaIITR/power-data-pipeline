"""Demonstration: rerunning the pipeline, a late file and a corrected file.

    uv run demo.py

It works on a copy of the reports in data/demo, with its own database, and starts fresh every time.
Your data/power.db and data/samples are not touched. The dates and states are fixed, so the
results are always the same. Exit code: 0 = every check passed, 1 = something did not.

The correction is SYNTHETIC. No corrected report was published for this week, so the demo copies the
real 18 December Grid-India report and changes one figure.
"""

from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path

import openpyxl
from python_calamine import CalamineWorkbook

from pipeline.build import read_power, run, write_csv
from pipeline.database import connect
from pipeline.files import read_manifest, sha256
from pipeline.settings import ROOT, load_settings

SAMPLES = ROOT / "data" / "samples"
FOLDER = ROOT / "data" / "demo"
WEEK = ("2026-12-16", "2026-12-22", "Assam,Kerala,Rajasthan")
FIGURES = ("energy_required_mu", "energy_supplied_mu", "energy_shortfall_mu")
CORRECTED_NAME = "18.12.26_NLDC_PSP_SYNTHETIC.xlsx"


def changed_copy(original: Path, target: Path, changes: dict[str, dict]) -> None:
    """Copy a Grid-India report, replacing only the given figures: {"Rajasthan": {"shortfall": 5.65}}."""
    column = {"supplied": 4, "shortfall": 8}  # position in the state table, counted from 0
    rows = CalamineWorkbook.from_path(str(original)).get_sheet_by_name("MOP_E").to_python(skip_empty_area=False)
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "MOP_E"
    for row in rows:
        row = list(row)
        for name, value in changes.get(row[1], {}).items():
            row[column[name]] = value
        sheet.append([None if cell == "" else cell for cell in row])
    note = (f"SYNTHETIC TEST FILE, not a Grid-India report. "
            f"Copy of {original.name} with these figures changed: {changes}")
    book.create_sheet("NOTE").append([note])
    book.save(target)


class Demo:
    def __init__(self, folder: Path):
        self.folder, self.reports, self.db = folder, folder / "reports", folder / "power.db"
        self.settings = load_settings(*WEEK)
        self.failed = 0

    # ---------------------------------------------------------------- helpers

    def title(self, text: str) -> None:
        print(f"\n{'=' * 78}\n{text}\n{'=' * 78}")

    def check(self, passed: bool, text: str) -> None:
        self.failed += not passed
        print(f"  {'[ok]    ' if passed else '[FAILED]'} {text}")

    def run(self) -> dict:
        result = run(self.settings, self.reports, self.db)
        print(f"  Run {result['run_id']}: {result['loaded']} new file(s) loaded; {result['added']} rows added, "
              f"{result['changed']} changed, {result['unchanged']} unchanged\n")
        return result

    def query(self, sql: str, *values) -> list[dict]:
        connection = connect(self.db)
        try:
            return [dict(row) for row in connection.execute(sql, values)]
        finally:
            connection.close()

    def table(self) -> dict[tuple, dict]:
        rows = read_power(self.db, self.settings)
        return {(row["state"], row["supply_date"]): dict(row) for row in rows}

    def csv(self, name: str) -> bytes:
        path = self.folder / name
        write_csv(read_power(self.db, self.settings), path)
        return path.read_bytes()

    def count(self, table: str) -> int:
        return self.query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]

    def issue(self, key: str) -> dict:
        found = self.query("SELECT * FROM quality_issues WHERE issue_key = ?", key)
        return found[0] if found else {"status": "none", "details": ""}

    def show_day(self, day: str) -> None:
        print(f"  {'State':<11}{'Required':>9}{'Supplied':>10}{'Shortfall':>11}  {'Source':<12}{'Status':<15}Revision")
        for (state, date), row in self.table().items():
            if date == day:
                figures = ["-" if row[name] is None else f"{row[name]:.2f}" for name in FIGURES]
                print(f"  {state:<11}{figures[0]:>9}{figures[1]:>10}{figures[2]:>11}  "
                      f"{row['source_used'] or '-':<12}{row['comparison_status']:<15}{row['revision_no']}")
        print()

    def show_log(self, run_id: int) -> None:
        def arrow(old, new) -> str:
            old, new = ("empty" if value is None else f"{value:.2f}" for value in (old, new))
            return new if old == new else f"{old} -> {new}"

        print(f"  New entries in power_log:\n  {'State':<11}{'Date':<12}{'Event':<16}{'Required':<19}Shortfall")
        for row in self.query("""SELECT l.*, p.state FROM power_log l JOIN power p USING (state_code, supply_date)
                                 WHERE run_id = ? ORDER BY state, supply_date""", run_id):
            print(f"  {row['state']:<11}{row['supply_date']:<12}{row['event']:<16}"
                  f"{arrow(row['old_required'], row['new_required']):<19}"
                  f"{arrow(row['old_shortfall'], row['new_shortfall'])}")
        print()

    # ---------------------------------------------------------------- steps

    def play(self) -> int:
        if self.folder.exists():
            shutil.rmtree(self.folder)
        shutil.copytree(SAMPLES, self.reports)
        self.first_run()
        self.rerun("2. The same files again", "after_first_run.csv", "after_rerun.csv")
        self.late_file()
        self.correction()
        self.rerun("5. The same files again, after the correction", "after_correction.csv", "after_last_rerun.csv")
        self.title("Result")
        print(f"  {'Every check passed.' if not self.failed else f'{self.failed} checks FAILED.'}")
        return 1 if self.failed else 0

    def first_run(self) -> None:
        self.title("1. First run. Grid-India's report for 22 December has not arrived yet")
        self.late = next((self.reports / "grid_india").glob("22.12.26*"))
        self.late.rename(self.folder / self.late.name)  # held back until step 3
        result = self.run()
        self.show_day("2026-12-22")
        self.csv("after_first_run.csv")
        rows = self.table()
        self.check(result["loaded"] == 20 and len(rows) == 21, "20 files give 21 rows: every state and day has one")
        assam = rows["Assam", "2026-12-22"]
        self.check(assam["comparison_status"] == "missing" and all(assam[name] is None for name in FIGURES),
                   "Assam has no other source, so its figures are empty, not zero")
        self.check(rows["Kerala", "2026-12-22"]["source_used"] == "srldc"
                   and rows["Rajasthan", "2026-12-22"]["source_used"] == "nrldc",
                   "Kerala and Rajasthan use their regional reports instead")
        self.check(self.issue("file_missing|grid_india|2026-12-22")["status"] == "open",
                   "the missing file is recorded in quality_issues")

    def rerun(self, title: str, before_csv: str, after_csv: str) -> None:
        self.title(title)
        entries = self.count("power_log"), self.count("quality_issues")
        result = self.run()
        same = (self.folder / before_csv).read_bytes() == self.csv(after_csv)
        self.check(result["loaded"] == 0 and result["unchanged"] == 21, "no file is loaded twice and no row changes")
        self.check(same, "the exported table is identical, byte for byte")
        self.check(entries == (self.count("power_log"), self.count("quality_issues")),
                   f"nothing is logged twice: still {entries[0]} log entries and {entries[1]} quality issues")

    def late_file(self) -> None:
        self.title("3. The late Grid-India report for 22 December arrives")
        before = self.table()
        (self.folder / self.late.name).rename(self.late)
        result = self.run()
        self.show_day("2026-12-22")
        self.show_log(result["run_id"])
        after = self.table()
        changed = {key for key in after if after[key] != before[key]}
        self.check(changed == {(state, "2026-12-22") for state in ("Assam", "Kerala", "Rajasthan")},
                   "only 22 December changes")
        self.check(after["Assam", "2026-12-22"]["energy_shortfall_mu"] == 0.39, "Assam's gap is filled")
        self.check(after["Rajasthan", "2026-12-22"]["comparison_status"] == "agreed",
                   "Rajasthan moves to the main source, and the two sources agree")
        self.check(self.issue("file_missing|grid_india|2026-12-22")["status"] == "resolved",
                   "the missing-file issue is marked resolved, and stays on record")

    def correction(self) -> None:
        self.title("4. A corrected report for 18 December arrives (SYNTHETIC)")
        print("  Rajasthan's shortfall is changed from 5.15 to 5.65 MU in a copy of the real report.\n")
        before = self.table()
        original = next((self.reports / "grid_india").glob("18.12.26*"))
        target = self.reports / "grid_india" / CORRECTED_NAME
        changed_copy(original, target, {"Rajasthan": {"shortfall": 5.65}})
        self.add_to_manifest(target, published="2026-12-23T12:00:00+05:30")

        result = self.run()
        self.show_day("2026-12-18")
        self.show_log(result["run_id"])
        self.csv("after_correction.csv")
        after = self.table()
        key = ("Rajasthan", "2026-12-18")
        self.check([before[key][name] for name in FIGURES] == [346.63, 341.48, 5.15]
                   and [after[key][name] for name in FIGURES] == [347.13, 341.48, 5.65],
                   "shortfall goes from 5.15 to 5.65, and required from 346.63 to 347.13")
        self.check({k for k in after if any(after[k][n] != before[k][n] for n in FIGURES)} == {key},
                   "no other figure in the table changes")
        self.check({k for k in after if after[k] != before[k]}
                   == {(state, "2026-12-18") for state in ("Assam", "Kerala", "Rajasthan")},
                   "Assam and Kerala only record that they now come from the new file")
        versions = self.query("""SELECT shortfall_mu FROM readings JOIN raw_files USING (file_hash)
                                 WHERE state_code = 'RJ' AND readings.supply_date = '2026-12-18'
                                 AND raw_files.source = 'grid_india' ORDER BY published_at""")
        self.check([row["shortfall_mu"] for row in versions] == [5.15, 5.65], "both versions of the report are kept")
        self.check(after[key]["comparison_status"] == "conflict",
                   "the row is marked conflict, because NRLDC still says 5.15")
        gap = self.issue("regional_total|grid_india|NR|2026-12-18")
        self.check("10.75" in gap["details"], f"the regional total check notices too: {gap['details']}")

    def add_to_manifest(self, path: Path, published: str) -> None:
        rows = read_manifest(self.reports)
        content = path.read_bytes()
        rows.append({"source": "grid_india", "supply_date": "2026-12-18", "published_at": published,
                     "file": path.relative_to(self.reports).as_posix(), "url": "", "downloaded_at": published,
                     "size_bytes": len(content), "sha256": sha256(content), "method": "synthetic"})
        with open(self.reports / "manifest.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def main() -> int:
    try:
        code = Demo(FOLDER).play()
    except PermissionError as error:
        print(f"A demo file is open in another program. Close it and try again.\n{error}", file=sys.stderr)
        return 1
    print("\n  To look at the demo's database:\n"
          "    uv run show_db.py power_log --db data/demo/power.db\n"
          "    uv run show_db.py quality_issues --db data/demo/power.db")
    return code


if __name__ == "__main__":
    sys.exit(main())
