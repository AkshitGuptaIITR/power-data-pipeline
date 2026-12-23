"""Runs the pipeline: files -> readings -> power, with every step logged."""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from .database import Issues, connect, now
from .files import EXTENSIONS, date_in_name, read_manifest, sha256
from .parsers import PARSER_VERSION, PARSERS, BadReport, parse
from .settings import InputError, Settings, Source, State


def run(settings: Settings, samples: Path, database: Path | str) -> dict:
    """One complete run. If anything fails, the power table stays as it was."""
    for source in settings.sources_needed():
        if source.name not in PARSERS:
            raise InputError(f"there is no parser for {source.name} yet; add one in pipeline/parsers.py")

    connection = connect(database)
    try:
        # Saved before any data changes, so a failed run is still on record.
        run_id = connection.execute(
            "INSERT INTO pipeline_runs (started_at, status, settings) VALUES (?, 'running', ?)",
            (now(), describe(settings))).lastrowid
        try:
            connection.execute("BEGIN IMMEDIATE")
            counts = load_files(connection, run_id, settings, samples)
            issues = Issues(connection, run_id)
            check_files(connection, issues, settings)
            counts.update(build_power(connection, run_id, issues, settings))
            connection.execute("COMMIT")
        except BaseException as error:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            connection.execute(
                "UPDATE pipeline_runs SET finished_at = ?, status = 'failed', error = ? WHERE run_id = ?",
                (now(), f"{type(error).__name__}: {error}", run_id))
            raise
        connection.execute(
            """UPDATE pipeline_runs SET finished_at = :finished, status = 'success',
                   files_loaded = :loaded, files_rejected = :rejected, rows_added = :added,
                   rows_changed = :changed, rows_unchanged = :unchanged WHERE run_id = :run_id""",
            {**counts, "finished": now(), "run_id": run_id})
        return {"run_id": run_id, **counts}
    finally:
        connection.close()


def describe(settings: Settings) -> str:
    states = ",".join(state.code for state in settings.states)
    return f"{settings.dates[0]} to {settings.dates[-1]}; {states}"


# ------------------------------------------------------------------ bronze and silver

def load_files(connection: sqlite3.Connection, run_id: int, settings: Settings, samples: Path) -> dict:
    """Read files that have not been loaded before. Known files are skipped by their hash."""
    counts = {"loaded": 0, "rejected": 0}
    manifest = {row["file"]: row for row in read_manifest(samples)}
    for source in settings.sources_needed():
        for path in sorted((samples / source.name).glob("*")):
            day = date_in_name(source.name, path.name)
            if path.suffix.lower() not in EXTENSIONS[source.name] or day not in settings.dates:
                continue
            origin = manifest.get(path.relative_to(samples).as_posix(), {})
            file_hash = sha256(path.read_bytes())
            known = connection.execute(
                "SELECT status, parser_version FROM raw_files WHERE file_hash = ?", (file_hash,)).fetchone()
            if known and known["status"] == "loaded" and known["parser_version"] == PARSER_VERSION:
                continue  # a rejected file is tried again, in case the parser has improved

            report, reason = None, ""
            try:
                if origin.get("sha256", file_hash) != file_hash:
                    raise BadReport("the file has changed since it was downloaded")
                report = parse(source.name, path, day, settings.state_list)
            except BadReport as error:
                reason = str(error)
            save_file(connection, run_id, source, path, day, file_hash, origin, report, reason)
            counts["loaded" if report else "rejected"] += 1
    return counts


def save_file(connection, run_id, source: Source, path: Path, day, file_hash: str,
              origin: dict, report, reason: str) -> None:
    connection.execute(
        """INSERT INTO raw_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (file_hash) DO UPDATE SET status = excluded.status, reason = excluded.reason,
               unknown_names = excluded.unknown_names, parser_version = excluded.parser_version""",
        (file_hash, source.name, day.isoformat(), path.name, origin.get("url", ""),
         origin.get("published_at", ""), origin.get("downloaded_at", ""),
         "loaded" if report else "rejected", reason,
         ", ".join(report.unknown_names) if report else "", PARSER_VERSION, run_id))
    connection.execute("DELETE FROM readings WHERE file_hash = ?", (file_hash,))  # only after a parser change
    connection.execute("DELETE FROM region_totals WHERE file_hash = ?", (file_hash,))
    if not report:
        return
    connection.executemany(
        "INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(file_hash, source.name, r.state.code, day.isoformat(), r.supplied, r.shortfall,
          r.required, r.problem) for r in report.readings])
    connection.executemany(
        "INSERT INTO region_totals VALUES (?, ?, ?, ?)",
        [(file_hash, region, printed, report.added_totals.get(region, 0.0))
         for region, printed in report.printed_totals.items() if printed is not None])


# ------------------------------------------------------------------ checks

def newest_file(connection, source: str, day: str, only_loaded: bool = False):
    return connection.execute(
        f"""SELECT * FROM raw_files WHERE source = ? AND supply_date = ?
            {"AND status = 'loaded'" if only_loaded else ""}
            ORDER BY published_at DESC, downloaded_at DESC, file_hash LIMIT 1""", (source, day)).fetchone()


def check_files(connection, issues: Issues, settings: Settings) -> None:
    """Checks on whole files: is there one, was it accepted, do its totals add up?"""
    for source in settings.sources_needed():
        covered = [state for state in settings.states if source.covers(state)]
        for date in settings.dates:
            day = date.isoformat()
            newest = newest_file(connection, source.name, day)
            issues.check(newest is None, "file_missing", source.name, "", day, "no file has been saved")
            rejected = newest is not None and newest["status"] == "rejected"
            issues.check(rejected, "file_rejected", source.name, "", day,
                         f"{newest['file_name']}: {newest['reason']}" if rejected else "")
            used = newest_file(connection, source.name, day, only_loaded=True)
            if used is None:
                continue
            issues.check(bool(used["unknown_names"]), "unknown_name", source.name, "", day,
                         f"not in states.yaml: {used['unknown_names']}")
            for region in sorted({state.region for state in covered}):
                total = connection.execute("SELECT * FROM region_totals WHERE file_hash = ? AND region = ?",
                                           (used["file_hash"], region)).fetchone()
                gap = round(total["added_up"] - total["printed"], 2) if total else 0
                issues.check(abs(gap) > settings.tolerance_shortfall, "regional_total", source.name, region, day,
                             f"rows add up to {total['added_up']:.2f} MU, but the printed total is "
                             f"{total['printed']:.2f} MU" if total else "")
            for state in covered:
                row = connection.execute("SELECT problem FROM readings WHERE file_hash = ? AND state_code = ?",
                                         (used["file_hash"], state.code)).fetchone()
                problem = row["problem"] if row else "the state is not in the report"
                issues.check(bool(problem), "row_rejected", source.name, state.code, day, problem)


# ------------------------------------------------------------------ gold

COMPARED = ["energy_required_mu", "energy_supplied_mu", "energy_shortfall_mu", "shortfall_pct",
            "requirement_method", "source_used", "source_file_hash", "comparison_status",
            "compared_with", "supplied_diff_mu", "shortfall_diff_mu", "quality_flags"]
MEASURES = COMPARED[:3]


def build_power(connection, run_id: int, issues: Issues, settings: Settings) -> dict:
    counts = {"added": 0, "changed": 0, "unchanged": 0}
    for state in settings.states:
        sources = settings.sources_for(state)
        issues.check(len(sources) == 1, "no_second_source", "", state.code, "",
                     f"only {sources[0].name} covers {state.name}, so its figures cannot be cross-checked",
                     accepted=True)
        for date in settings.dates:
            row = choose_row(connection, issues, settings, state, sources, date.isoformat())
            counts[save_row(connection, run_id, row)] += 1
    return counts


def choose_row(connection, issues: Issues, settings: Settings, state: State,
               sources: list[Source], day: str) -> dict:
    """Pick the best source for one state and day. A row never mixes two sources."""
    usable = []
    for source in sources:
        reading = connection.execute(
            "SELECT * FROM current_readings WHERE source = ? AND state_code = ? AND supply_date = ?",
            (source.name, state.code, day)).fetchone()
        if reading:
            usable.append(reading)

    row = dict.fromkeys(COMPARED)
    row.update(state_code=state.code, state=state.name, supply_date=day,
               comparison_status="missing", quality_flags="")
    issues.check(not usable, "no_data", "", state.code, day, "no source has a usable figure")
    if not usable:
        issues.check(False, "sources_disagree", "", state.code, day)
        return row

    best = usable[0]
    required = best["required_mu"]
    row.update(
        requirement_method="derived" if required is None else "reported",
        energy_required_mu=round(best["supplied_mu"] + best["shortfall_mu"], 2) if required is None else required,
        energy_supplied_mu=best["supplied_mu"], energy_shortfall_mu=best["shortfall_mu"],
        source_used=best["source"], source_file_hash=best["file_hash"], comparison_status="single_source")
    row["shortfall_pct"] = round(100 * row["energy_shortfall_mu"] / row["energy_required_mu"], 2)

    disagree = False
    if len(usable) > 1:
        other = usable[1]
        supplied_gap = round(best["supplied_mu"] - other["supplied_mu"], 2)
        shortfall_gap = round(best["shortfall_mu"] - other["shortfall_mu"], 2)
        disagree = (abs(supplied_gap) > settings.tolerance_supplied
                    or abs(shortfall_gap) > settings.tolerance_shortfall)
        row.update(compared_with=other["source"], supplied_diff_mu=supplied_gap,
                   shortfall_diff_mu=shortfall_gap, comparison_status="conflict" if disagree else "agreed")
    issues.check(disagree, "sources_disagree", "", state.code, day,
                 f"{row['source_used']} minus {row['compared_with']}: supplied {row['supplied_diff_mu']} MU, "
                 f"shortfall {row['shortfall_diff_mu']} MU")

    total = connection.execute("SELECT * FROM region_totals WHERE file_hash = ? AND region = ?",
                               (best["file_hash"], state.region)).fetchone()
    if total and abs(total["added_up"] - total["printed"]) > settings.tolerance_shortfall:
        row["quality_flags"] = "regional_total_mismatch"
    return row


def save_row(connection, run_id: int, row: dict) -> str:
    """Write a power row and its log entry together, or neither if nothing changed."""
    old = connection.execute("SELECT * FROM power WHERE state_code = ? AND supply_date = ?",
                             (row["state_code"], row["supply_date"])).fetchone()
    if old and all(old[name] == row[name] for name in COMPARED):
        return "unchanged"

    row["revision_no"] = old["revision_no"] + 1 if old else 1
    row["updated_at"] = now()
    names = list(row)
    connection.execute(
        f"""INSERT INTO power ({', '.join(names)}) VALUES ({', '.join(':' + n for n in names)})
            ON CONFLICT (state_code, supply_date) DO UPDATE SET
            {', '.join(f'{n} = excluded.{n}' for n in names if n not in ('state_code', 'supply_date'))}""", row)

    event, reason = explain_change(old, row)
    before = old or dict.fromkeys(COMPARED)
    connection.execute(
        "INSERT INTO power_log VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, row["updated_at"], row["state_code"], row["supply_date"], row["revision_no"], event, reason,
         before["energy_required_mu"], row["energy_required_mu"],
         before["energy_supplied_mu"], row["energy_supplied_mu"],
         before["energy_shortfall_mu"], row["energy_shortfall_mu"],
         before["source_used"], row["source_used"],
         before["comparison_status"], row["comparison_status"],
         before["source_file_hash"], row["source_file_hash"]))
    return "changed" if old else "added"


def explain_change(old, new: dict) -> tuple[str, str]:
    if old is None:
        return "CREATED", "first load" if new["source_used"] else "no data yet"
    if old["source_used"] is None:
        return "FILLED", f"data arrived from {new['source_used']}"
    if old["source_used"] != new["source_used"]:
        return "SOURCE_CHANGED", f"{old['source_used']} to {new['source_used']}"
    if any(old[name] != new[name] for name in MEASURES):
        return "CORRECTED", f"a newer {new['source_used']} file has different figures"
    if old["source_file_hash"] != new["source_file_hash"]:
        return "FILE_REPLACED", f"a newer {new['source_used']} file has the same figures"
    return "STATUS_CHANGED", "the comparison or a quality flag changed"


# ------------------------------------------------------------------ output

EXPORTED = ["state_code", "state", "supply_date", *COMPARED, "revision_no"]


def read_power(database: Path | str, settings: Settings) -> list[sqlite3.Row]:
    connection = connect(database)
    try:
        codes = [state.code for state in settings.states]
        return connection.execute(
            f"""SELECT {', '.join(EXPORTED)} FROM power
                WHERE supply_date BETWEEN ? AND ? AND state_code IN ({', '.join('?' * len(codes))})
                ORDER BY state, supply_date""",
            (settings.dates[0].isoformat(), settings.dates[-1].isoformat(), *codes)).fetchall()
    finally:
        connection.close()


def write_csv(rows: list[sqlite3.Row], path: Path) -> None:
    """The same table gives exactly the same file. updated_at is left out for that reason."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(EXPORTED)
        writer.writerows(tuple(row) for row in rows)
