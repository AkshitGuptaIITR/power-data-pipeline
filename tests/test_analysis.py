"""The analysis must match sums done separately, and must cope with gaps and corrections."""

import shutil
import sqlite3

import pytest

from analysis import report
from conftest import SAMPLES
from demo import Demo
from pipeline.build import read_power, run
from pipeline.settings import InputError, load_settings

WEEK = ("2026-12-16", "2026-12-22", "Assam,Kerala,Rajasthan")


def analyse(database, *options) -> str:
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return report(connection, load_settings(*options))
    finally:
        connection.close()


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    path = tmp_path_factory.mktemp("analysis") / "power.db"
    run(load_settings(*WEEK), SAMPLES, path)
    return path


def test_totals_match_a_separate_sum(database):
    text = analyse(database, *WEEK)
    rows = read_power(database, load_settings(*WEEK))
    for state in ("Assam", "Kerala", "Rajasthan"):
        mine = [row for row in rows if row["state"] == state]
        required, supplied, shortfall = (sum(row[name] for row in mine) for name in (
            "energy_required_mu", "energy_supplied_mu", "energy_shortfall_mu"))
        short_days = sum(row["energy_shortfall_mu"] > 0 for row in mine)
        assert (f"| {state} | 7 | {required:.2f} | {supplied:.2f} | {shortfall:.2f} | "
                f"{100 * shortfall / required:.2f} | {short_days} |") in text


def test_findings_for_the_week(database):
    text = analyse(database, *WEEK)
    assert "31.01 of 34.42 MU (90%)" in text
    assert "Assam and Rajasthan are practically level:** 1.29% and 1.28%" in text
    assert "peaked on Sat 19 Dec, while the requirement peaked on Tue 22 Dec" in text
    assert "| Rajasthan | Sat 19 Dec | +2.21 | -0.34 | +2.55 |" in text


def test_same_data_gives_the_same_report(database):
    assert analyse(database, *WEEK) == analyse(database, *WEEK)


def test_no_shortfall_and_no_rows(database):
    assert "No shortfall was reported" in analyse(database, "2026-12-17", "2026-12-22", "Kerala")
    with pytest.raises(InputError, match="no rows"):
        analyse(database, "2026-12-16", "2026-12-22", "Bihar")


def test_missing_day_is_left_out_not_counted_as_zero(tmp_path, capsys):
    demo = Demo(tmp_path / "demo")
    shutil.copytree(SAMPLES, demo.reports)
    demo.first_run()  # Assam has no figures for 22 December
    text = analyse(demo.db, *WEEK)
    assert "| Assam | 6 | 178.28 | 175.97 | 2.31 | 1.30 | 5 |" in text
    assert "| Tue 22 Dec | - | 0.00 | 1.45 |" in text


def test_correction_reaches_the_analysis(tmp_path, capsys):
    demo = Demo(tmp_path / "demo")
    demo.play()
    text = analyse(demo.db, *WEEK)
    assert "31.51 of 34.92 MU" in text and "sources disagree on at least one day for Rajasthan" in text
