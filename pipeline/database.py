"""The SQLite tables, and the rules the database itself enforces."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

SCHEMA = """
-- BRONZE: one entry per different file received. The files stay in data/samples.
CREATE TABLE IF NOT EXISTS raw_files (
    file_hash      TEXT PRIMARY KEY,           -- SHA-256, so the same file is never loaded twice
    source         TEXT NOT NULL,
    supply_date    TEXT NOT NULL,
    file_name      TEXT NOT NULL,
    url            TEXT NOT NULL,
    published_at   TEXT NOT NULL,
    downloaded_at  TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('loaded', 'rejected')),
    reason         TEXT NOT NULL,              -- why it was rejected
    unknown_names  TEXT NOT NULL,
    parser_version INTEGER NOT NULL,
    first_run      INTEGER NOT NULL
) STRICT;

-- SILVER: every state row of every file version. Nothing is replaced.
CREATE TABLE IF NOT EXISTS readings (
    file_hash    TEXT NOT NULL REFERENCES raw_files,
    source       TEXT NOT NULL,
    state_code   TEXT NOT NULL,
    supply_date  TEXT NOT NULL,
    supplied_mu  REAL,
    shortfall_mu REAL,
    required_mu  REAL,                         -- only when the report prints it
    problem      TEXT NOT NULL,                -- not empty = quarantined, never used
    PRIMARY KEY (file_hash, state_code)
) STRICT;

CREATE TABLE IF NOT EXISTS region_totals (
    file_hash TEXT NOT NULL REFERENCES raw_files,
    region    TEXT NOT NULL,
    printed   REAL NOT NULL,                   -- shortfall total as printed
    added_up  REAL NOT NULL,                   -- shortfall of the region's rows
    PRIMARY KEY (file_hash, region)
) STRICT;

-- The newest usable reading for each source, state and date.
CREATE VIEW IF NOT EXISTS current_readings AS
SELECT * FROM (
    SELECT r.*, f.published_at, ROW_NUMBER() OVER (
        PARTITION BY r.source, r.state_code, r.supply_date
        ORDER BY f.published_at DESC, f.downloaded_at DESC, f.file_hash) AS newest
    FROM readings r JOIN raw_files f USING (file_hash)
    WHERE r.problem = '' AND f.status = 'loaded')
WHERE newest = 1;

-- GOLD: the final table. One row per state and day, even when there is no data.
CREATE TABLE IF NOT EXISTS power (
    state_code          TEXT NOT NULL,
    state               TEXT NOT NULL,
    supply_date         TEXT NOT NULL,
    energy_required_mu  REAL,
    energy_supplied_mu  REAL,
    energy_shortfall_mu REAL,
    shortfall_pct       REAL,
    requirement_method  TEXT CHECK (requirement_method IN ('derived', 'reported')),
    source_used         TEXT,
    source_file_hash    TEXT REFERENCES raw_files,
    comparison_status   TEXT NOT NULL
        CHECK (comparison_status IN ('agreed', 'conflict', 'single_source', 'missing')),
    compared_with       TEXT,                  -- the second source
    supplied_diff_mu    REAL,                  -- source used minus second source
    shortfall_diff_mu   REAL,
    quality_flags       TEXT NOT NULL,
    revision_no         INTEGER NOT NULL,
    updated_at          TEXT NOT NULL,
    PRIMARY KEY (state_code, supply_date)
) STRICT;

-- LOGS
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id         INTEGER PRIMARY KEY,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    status         TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    settings       TEXT NOT NULL,
    files_loaded   INTEGER,
    files_rejected INTEGER,
    rows_added     INTEGER,
    rows_changed   INTEGER,
    rows_unchanged INTEGER,
    error          TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS power_log (
    log_id        INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES pipeline_runs,
    logged_at     TEXT NOT NULL,
    state_code    TEXT NOT NULL,
    supply_date   TEXT NOT NULL,
    revision_no   INTEGER NOT NULL,
    event         TEXT NOT NULL,
    reason        TEXT NOT NULL,
    old_required  REAL, new_required  REAL,
    old_supplied  REAL, new_supplied  REAL,
    old_shortfall REAL, new_shortfall REAL,
    old_source    TEXT, new_source    TEXT,
    old_status    TEXT, new_status    TEXT NOT NULL,
    old_file_hash TEXT, new_file_hash TEXT,
    UNIQUE (state_code, supply_date, revision_no)
) STRICT;

CREATE TRIGGER IF NOT EXISTS power_log_no_update BEFORE UPDATE ON power_log
BEGIN SELECT RAISE(ABORT, 'power_log is add-only'); END;
CREATE TRIGGER IF NOT EXISTS power_log_no_delete BEFORE DELETE ON power_log
BEGIN SELECT RAISE(ABORT, 'power_log is add-only'); END;

CREATE TABLE IF NOT EXISTS quality_issues (
    issue_key    TEXT PRIMARY KEY,             -- one entry per problem, however often it is seen
    check_name   TEXT NOT NULL,
    source       TEXT NOT NULL,
    subject      TEXT NOT NULL,                -- a state code or region
    supply_date  TEXT NOT NULL,
    details      TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('open', 'accepted', 'resolved')),
    first_run    INTEGER NOT NULL,
    last_run     INTEGER NOT NULL,             -- the last run that saw it
    times_seen   INTEGER NOT NULL,
    resolved_run INTEGER
) STRICT;
"""


def now() -> str:
    india = dt.timezone(dt.timedelta(hours=5, minutes=30))
    return dt.datetime.now(india).isoformat(timespec="seconds")


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, isolation_level=None)  # transactions are started by hand
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA)
    return connection


class Issues:
    """Records each problem once, and counts how many runs have seen it."""

    def __init__(self, connection: sqlite3.Connection, run_id: int):
        self.connection, self.run_id = connection, run_id

    def check(self, failed: bool, check_name: str, source: str = "", subject: str = "",
              supply_date: str = "", details: str = "", accepted: bool = False) -> bool:
        """Call this for every check, passed or failed. A pass resolves an earlier problem."""
        key = "|".join(part for part in (check_name, source, subject, supply_date) if part)
        if failed:
            self.connection.execute(
                """INSERT INTO quality_issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL)
                   ON CONFLICT (issue_key) DO UPDATE SET
                       details = excluded.details, status = excluded.status,
                       last_run = excluded.last_run, times_seen = times_seen + 1, resolved_run = NULL
                   WHERE excluded.last_run > last_run""",
                (key, check_name, source, subject, supply_date, details,
                 "accepted" if accepted else "open", self.run_id, self.run_id))
        else:
            self.connection.execute(
                """UPDATE quality_issues SET status = 'resolved', resolved_run = ?
                   WHERE issue_key = ? AND status <> 'resolved'""", (self.run_id, key))
        return failed
