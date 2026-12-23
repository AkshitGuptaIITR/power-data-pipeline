"""What the saved report files look like, and the list of them (manifest.csv)."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import re
from pathlib import Path

# How each source names its files, used to read the supply date from a name.
NAME_DATE = {
    "grid_india": re.compile(r"(\d{2})\.(\d{2})\.(\d{2})_NLDC_PSP", re.I),
    "nrldc": re.compile(r"daily(\d{2})(\d{2})(\d{2})", re.I),
    "srldc": re.compile(r"(\d{2})-(\d{2})-(\d{4})-psp", re.I),
}
EXTENSIONS = {"grid_india": (".xls", ".xlsx"), "nrldc": (".pdf",), "srldc": (".pdf",)}


def date_in_name(source: str, name: str) -> dt.date | None:
    match = NAME_DATE[source].search(name)
    if not match:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return dt.date(year if year > 99 else 2000 + year, month, day)
    except ValueError:
        return None


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_manifest(folder: Path) -> list[dict]:
    path = folder / "manifest.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))
