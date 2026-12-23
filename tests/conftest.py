"""Shared helpers. The tests use the real reports in data/samples."""

import datetime as dt
import shutil
import sys
from pathlib import Path

import openpyxl
import pytest
from python_calamine import CalamineWorkbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SAMPLES = ROOT / "data" / "samples"

from pipeline.build import read_power, run  # noqa: E402
from pipeline.database import connect  # noqa: E402
from pipeline.settings import load_settings  # noqa: E402


class Project:
    """A temporary copy of the project, for one day of reports: 18 December."""

    def __init__(self, folder: Path):
        self.samples, self.db = folder / "samples", folder / "power.db"
        self.settings = load_settings("2026-12-18", "2026-12-18", "Assam,Kerala,Rajasthan")

    def add(self, source: str, pattern: str = "*18*12*2*") -> Path:
        original = next((SAMPLES / source).glob(pattern))
        target = self.samples / source / original.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(original, target)
        return target

    def add_changed_grid_file(self, name: str, changes: dict, published: str) -> Path:
        """A copy of the 18 December Grid-India file with some state figures replaced."""
        original = next((SAMPLES / "grid_india").glob("18.12.26*"))
        rows = CalamineWorkbook.from_path(str(original)).get_sheet_by_name("MOP_E").to_python(skip_empty_area=False)
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "MOP_E"
        for row in rows:
            row = list(row)
            if row[1] in changes:
                for column, value in changes[row[1]].items():
                    row[{"supplied": 4, "shortfall": 8}[column]] = value
            sheet.append([None if cell == "" else cell for cell in row])
        target = self.samples / "grid_india" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        book.save(target)
        self.list_in_manifest(target, published)
        return target

    def list_in_manifest(self, path: Path, published: str) -> None:
        manifest = self.samples / "manifest.csv"
        if not manifest.exists():
            manifest.write_text("file,published_at\n")
        with open(manifest, "a") as handle:
            handle.write(f"{path.relative_to(self.samples).as_posix()},{published}\n")

    def run(self, settings=None) -> dict:
        return run(settings or self.settings, self.samples, self.db)

    def power(self, code: str) -> dict:
        rows = read_power(self.db, self.settings)
        return dict(next(row for row in rows if row["state_code"] == code))

    def query(self, sql: str) -> list[dict]:
        connection = connect(self.db)
        try:
            return [dict(row) for row in connection.execute(sql)]
        finally:
            connection.close()

    def issue(self, key: str) -> dict | None:
        found = [row for row in self.query("SELECT * FROM quality_issues") if row["issue_key"] == key]
        return found[0] if found else None


@pytest.fixture
def empty(tmp_path) -> Project:
    return Project(tmp_path)


@pytest.fixture
def project(empty) -> Project:
    for source in ("grid_india", "nrldc", "srldc"):
        empty.add(source)
    return empty


WEEK = [dt.date(2026, 12, 16) + dt.timedelta(days=i) for i in range(7)]
