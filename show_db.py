"""Print a table from the database. It only reads, so it cannot change anything.

    uv run show_db.py                      # list of tables, then the power table
    uv run show_db.py power_log            # one table
    uv run show_db.py readings --rows 50   # more rows (default 30)
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

DATABASE = Path(__file__).resolve().parent / "data" / "power.db"
WIDEST = 40


def text(value) -> str:
    if value is None:
        return "-"
    value = f"{value:.2f}" if isinstance(value, float) else str(value)
    if len(value) == 64 and " " not in value:  # a file hash: the first characters are enough
        return value[:10]
    return value if len(value) <= WIDEST else value[:WIDEST - 3] + "..."


def print_rows(columns: list[str], rows: list[tuple]) -> None:
    """Print the rows. If they are wider than the window, continue the other columns below."""
    window = shutil.get_terminal_size(fallback=(200, 0)).columns - 1
    lines = [["#", *columns]] + [[str(n), *map(text, row)] for n, row in enumerate(rows, start=1)]
    widths = [max(len(line[i]) for line in lines) for i in range(len(columns) + 1)]
    lines.insert(1, ["-" * width for width in widths])

    blocks, used = [[0]], widths[0]
    for i in range(1, len(widths)):
        if used + 2 + widths[i] > window and len(blocks[-1]) > 1:
            blocks.append([0])  # every block starts with the row number
            used = widths[0]
        blocks[-1].append(i)
        used += 2 + widths[i]
    for block in blocks:
        for line in lines:
            print("  ".join(line[i].ljust(widths[i]) for i in block).rstrip())
        print()


def main() -> int:
    parser = argparse.ArgumentParser(description="Print a table from the database.")
    parser.add_argument("table", nargs="?", help="table name; leave out for the list and the power table")
    parser.add_argument("--rows", type=int, default=30, help="most rows to print (default 30)")
    parser.add_argument("--db", type=Path, default=DATABASE)
    args = parser.parse_args()
    if not args.db.exists():
        print(f"No database at {args.db}. Run this first: uv run run_pipeline.py", file=sys.stderr)
        return 2

    connection = sqlite3.connect(f"{args.db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        names = [name for (name,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'")]
        if args.table and args.table not in names:
            print(f"No table called {args.table}. Choose from: {', '.join(names)}", file=sys.stderr)
            return 2
        if not args.table:
            print_rows(["table", "rows"], [
                (name, connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in names])
        table = args.table or "power"
        total = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        found = connection.execute(f"SELECT * FROM {table} LIMIT ?", (args.rows,))
        rows = found.fetchall()
        print(f"{table}: showing {len(rows)} of {total} rows\n")
        print_rows([column[0] for column in found.description], rows)
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
