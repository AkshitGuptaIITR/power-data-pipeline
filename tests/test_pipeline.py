"""What the pipeline promises: reruns, corrections, gaps, failures and logs."""

import shutil

import pytest

from conftest import ROOT, SAMPLES
from pipeline import build
from pipeline.build import read_power, run, write_csv
from pipeline.settings import InputError, load_settings

DAY = "2026-12-18"

# Read by eye from the seven Grid-India PDFs, before the parser existed.
READ_FROM_PDF = {
    "AS": [(29.7, 0.59), (29.2, 0.37), (30.0, 0.80), (29.6, 0.23), (27.6, 0.00), (29.9, 0.32), (30.2, 0.39)],
    "KL": [(95.5, 0.71), (94.0, 0.00), (93.4, 0.00), (87.8, 0.00), (81.0, 0.00), (83.5, 0.00), (89.7, 0.00)],
    "RJ": [(336.9, 4.35), (340.4, 2.55), (341.5, 5.15), (341.1, 7.70), (341.6, 2.46), (340.3, 3.63), (350.8, 5.17)],
}


def test_full_week_matches_the_printed_reports(tmp_path):
    settings = load_settings("2026-12-16", "2026-12-22", "Assam,Kerala,Rajasthan")
    result = run(settings, SAMPLES, tmp_path / "power.db")
    rows = read_power(tmp_path / "power.db", settings)
    assert result["loaded"] == 21 and result["rejected"] == 0 and len(rows) == 21
    for code, printed in READ_FROM_PDF.items():
        ours = [row for row in rows if row["state_code"] == code]
        for row, (supplied, shortfall) in zip(ours, printed, strict=True):
            assert row["energy_supplied_mu"] == pytest.approx(supplied, abs=0.051)
            assert row["energy_shortfall_mu"] == shortfall
            assert row["energy_required_mu"] == pytest.approx(row["energy_supplied_mu"] + shortfall)
        assert {row["comparison_status"] for row in ours} == {"single_source" if code == "AS" else "agreed"}


def test_rerun_changes_nothing(project, tmp_path):
    project.run()
    before = project.query("SELECT * FROM power"), project.query("SELECT * FROM power_log")
    write_csv(read_power(project.db, project.settings), tmp_path / "1.csv")
    result = project.run()
    write_csv(read_power(project.db, project.settings), tmp_path / "2.csv")
    assert (result["loaded"], result["added"], result["changed"], result["unchanged"]) == (0, 0, 0, 3)
    assert before == (project.query("SELECT * FROM power"), project.query("SELECT * FROM power_log"))
    assert (tmp_path / "1.csv").read_bytes() == (tmp_path / "2.csv").read_bytes()
    assert len(project.query("SELECT * FROM pipeline_runs WHERE status = 'success'")) == 2


def test_correction_changes_only_its_own_row(project):
    project.run()
    others = [project.power("AS"), project.power("KL")]
    project.add_changed_grid_file("18.12.26_NLDC_PSP_new.xlsx", {"Rajasthan": {"shortfall": 5.65}},
                                  "2026-12-20T10:00:00+05:30")
    project.run()
    row = project.power("RJ")
    assert (row["energy_shortfall_mu"], row["energy_required_mu"], row["revision_no"]) == (5.65, 347.13, 2)
    assert row["comparison_status"] == "conflict"  # NRLDC still says 5.15
    log = project.query("SELECT * FROM power_log WHERE state_code = 'RJ' ORDER BY revision_no")
    assert [entry["event"] for entry in log] == ["CREATED", "CORRECTED"]
    assert (log[1]["old_shortfall"], log[1]["new_shortfall"]) == (5.15, 5.65)
    versions = project.query("SELECT shortfall_mu FROM readings WHERE state_code = 'RJ' AND source = 'grid_india'")
    assert {version["shortfall_mu"] for version in versions} == {5.15, 5.65}
    measures = ("energy_required_mu", "energy_supplied_mu", "energy_shortfall_mu")
    for old, new in zip(others, [project.power("AS"), project.power("KL")]):
        assert [old[m] for m in measures] == [new[m] for m in measures]


def test_older_file_arriving_late_does_not_win(project):
    project.list_in_manifest(next((project.samples / "grid_india").glob("*")), "2026-12-19T10:46:00+05:30")
    project.run()
    project.add_changed_grid_file("18.12.26_NLDC_PSP_old.xlsx", {"Rajasthan": {"shortfall": 1.00}},
                                  "2026-12-19T08:00:00+05:30")
    result = project.run()
    assert result["loaded"] == 1 and result["changed"] == 0
    assert project.power("RJ")["energy_shortfall_mu"] == 5.15


def test_second_source_fills_in_then_late_file_takes_over(empty):
    empty.add("nrldc")
    empty.add("srldc")
    empty.run()
    row = empty.power("RJ")
    assert (row["source_used"], row["requirement_method"], row["energy_required_mu"]) == ("nrldc", "reported", 346.63)
    assert row["comparison_status"] == "single_source"
    assert empty.issue(f"file_missing|grid_india|{DAY}")["status"] == "open"

    assam = empty.power("AS")  # no source at all: the row exists, with empty figures
    assert assam["comparison_status"] == "missing" and assam["energy_shortfall_mu"] is None
    assert empty.issue(f"no_data|AS|{DAY}")["status"] == "open"

    empty.add("grid_india")
    empty.run()
    assert empty.power("RJ")["source_used"] == "grid_india"
    assert empty.power("RJ")["comparison_status"] == "agreed"
    assert empty.issue(f"file_missing|grid_india|{DAY}")["status"] == "resolved"
    assert empty.issue(f"no_data|AS|{DAY}")["resolved_run"] == 2
    events = {row["state_code"]: row["event"] for row in empty.query("SELECT * FROM power_log WHERE run_id = 2")}
    assert events == {"AS": "FILLED", "KL": "SOURCE_CHANGED", "RJ": "SOURCE_CHANGED"}


def test_failure_halfway_leaves_the_old_table(project, monkeypatch):
    project.run()
    before = project.query("SELECT * FROM power"), project.query("SELECT * FROM raw_files")
    project.add_changed_grid_file("18.12.26_NLDC_PSP_new.xlsx", {"Assam": {"shortfall": 9.99}},
                                  "2026-12-20T10:00:00+05:30")
    real, calls = build.save_row, []

    def fails_on_second_row(*args):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(*args)

    monkeypatch.setattr(build, "save_row", fails_on_second_row)
    with pytest.raises(OSError):
        project.run()
    assert before == (project.query("SELECT * FROM power"), project.query("SELECT * FROM raw_files"))
    failed = project.query("SELECT * FROM pipeline_runs WHERE run_id = 2")[0]
    assert failed["status"] == "failed" and "disk full" in failed["error"]
    monkeypatch.undo()
    project.run()
    assert project.power("AS")["energy_shortfall_mu"] == 9.99


def test_bad_files_are_rejected_and_the_rest_continue(project):
    damaged = next((project.samples / "nrldc").glob("*"))
    damaged.write_bytes(damaged.read_bytes()[:5000])
    wrong_day = next((SAMPLES / "srldc").glob("19*"))
    shutil.copy(wrong_day, next((project.samples / "srldc").glob("*")))
    result = project.run()
    assert (result["loaded"], result["rejected"]) == (1, 2)
    assert "could not be read" in project.issue(f"file_rejected|nrldc|{DAY}")["details"]
    assert "the report is for 2026-12-19" in project.issue(f"file_rejected|srldc|{DAY}")["details"]
    assert project.power("RJ")["comparison_status"] == "single_source"


def test_file_edited_after_download_is_rejected(project):
    path = next((project.samples / "grid_india").glob("*"))
    (project.samples / "manifest.csv").write_text(f"file,sha256\ngrid_india/{path.name},not-the-real-hash\n")
    project.run()
    assert "changed since it was downloaded" in project.issue(f"file_rejected|grid_india|{DAY}")["details"]
    assert project.power("RJ")["source_used"] == "nrldc"


@pytest.mark.parametrize("bad", [None, "-", -1.0])
def test_unusable_shortfall_is_never_read_as_zero(empty, bad):
    empty.add("nrldc")
    empty.add_changed_grid_file("18.12.26_NLDC_PSP_1.xlsx",
                                {"Rajasthan": {"shortfall": bad}, "Assam": {"shortfall": bad}}, "")
    empty.run()
    assert empty.power("RJ")["source_used"] == "nrldc"
    assert empty.power("AS")["energy_shortfall_mu"] is None
    assert empty.issue(f"row_rejected|grid_india|AS|{DAY}")["status"] == "open"


def test_missing_column_and_unknown_state(empty):
    empty.add_changed_grid_file("18.12.26_NLDC_PSP_1.xlsx", {"States": {"shortfall": "Something else"}}, "")
    empty.run()
    assert "energyshortage" in empty.issue(f"file_rejected|grid_india|{DAY}")["details"]


def test_problem_is_logged_once_counted_and_reopened(project):
    key = f"file_missing|nrldc|{DAY}"
    path = next((project.samples / "nrldc").glob("*"))
    other_day = load_settings("2026-12-19", "2026-12-19", "Rajasthan")
    hidden = path.rename(project.samples / "hidden.pdf")
    project.run()
    project.run()
    assert project.issue(key)["times_seen"] == 2
    project.run(other_day)
    assert project.issue(key)["status"] == "open"  # a run for another day cannot resolve it
    hidden.rename(path)
    project.run()
    assert project.issue(key)["status"] == "resolved"
    keys = [row["issue_key"] for row in project.query("SELECT issue_key FROM quality_issues")]
    assert len(keys) == len(set(keys))


def test_resolved_problem_that_returns_reopens_the_same_entry(tmp_path):
    from pipeline.database import Issues, connect
    connection = connect(tmp_path / "t.db")
    for run_id, failed in enumerate([True, False, True], start=1):
        Issues(connection, run_id).check(failed, "file_missing", "nrldc", "", DAY, "gone")
        Issues(connection, run_id).check(failed, "file_missing", "nrldc", "", DAY, "gone")  # twice in one run
    rows = connection.execute("SELECT status, first_run, last_run, times_seen FROM quality_issues").fetchall()
    assert [tuple(row) for row in rows] == [("open", 1, 3, 2)]


def test_regional_total_mismatch_is_reported(project):
    project.run()
    issue = project.issue(f"regional_total|grid_india|NR|{DAY}")
    assert "10.25" in issue["details"] and "10.18" in issue["details"]
    assert project.power("RJ")["quality_flags"] == "regional_total_mismatch"
    assert project.power("KL")["quality_flags"] == ""


def test_every_row_has_a_log_and_the_log_is_add_only(project):
    project.run()
    unlogged = project.query("""SELECT * FROM power p WHERE revision_no <> (SELECT MAX(revision_no) FROM power_log l
                                WHERE l.state_code = p.state_code AND l.supply_date = p.supply_date)
                                OR NOT EXISTS (SELECT 1 FROM power_log l WHERE l.event = 'CREATED'
                                AND l.state_code = p.state_code AND l.supply_date = p.supply_date)""")
    assert unlogged == [] and len(project.query("SELECT * FROM power_log")) == 3
    for sql in ("UPDATE power_log SET new_shortfall = 0", "DELETE FROM power_log"):
        with pytest.raises(Exception, match="add-only"):
            project.query(sql)


def test_no_state_is_a_special_case():
    """Coverage comes from the configuration, so any state follows the same rules."""
    settings = load_settings("2026-12-18", "2026-12-18", "Bihar,Tamil Nadu,UP,assam")
    covering = {s.code: [source.name for source in settings.sources_for(s)] for s in settings.states}
    assert covering == {"BR": ["grid_india"], "TN": ["grid_india", "srldc"],
                        "UP": ["grid_india", "nrldc"], "AS": ["grid_india"]}
    code = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "pipeline").glob("*.py"))
    for name in ("Assam", "Kerala", "Rajasthan"):
        assert name not in code


def test_other_states_work_without_code_changes(project):
    settings = load_settings(DAY, DAY, "Bihar,Tamil Nadu,Punjab")
    project.run(settings)
    rows = {row["state_code"]: row for row in read_power(project.db, settings)}
    assert {code: row["comparison_status"] for code, row in rows.items()} == {
        "BR": "single_source", "TN": "agreed", "PB": "agreed"}
    assert rows["BR"]["energy_shortfall_mu"] == 4.14


def test_new_source_gives_a_state_a_second_source(tmp_path):
    """Adding one entry to config.yaml is enough for the pipeline to expect a new report."""
    text = (ROOT / "config.yaml").read_text(encoding="utf-8")
    config = tmp_path / "config.yaml"
    config.write_text(text.replace("sources:\n", "sources:\n  nerldc:\n    priority: 2\n    regions: [NER]\n"))
    settings = load_settings(states="Assam", config_path=config)
    assert [source.name for source in settings.sources_needed()] == ["grid_india", "nerldc"]
    with pytest.raises(InputError, match="no parser for nerldc"):
        run(settings, SAMPLES, tmp_path / "power.db")


@pytest.mark.parametrize("options", [
    {"start": "2026-12-18", "end": "2026-12-01"}, {"states": "Kerela"},
    {"start": "18/12/2026"}, {"start": "2026-01-01"}])
def test_wrong_input_is_refused(options):
    with pytest.raises(InputError):
        load_settings(**options)
