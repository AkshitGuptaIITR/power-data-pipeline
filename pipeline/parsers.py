"""Reads one report file and returns its state figures.

There is one parser per report layout. Every parser finds tables and columns by
their printed names, never by position, and raises BadReport if something it needs
is not there. It never guesses a value.

Raise PARSER_VERSION when a parser changes, so saved files are read again.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
from python_calamine import CalamineWorkbook

from .settings import State, StateList, name_key

PARSER_VERSION = 1
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
BALANCE_LIMIT = 0.05  # MU; allows for the reports' own rounding


class BadReport(Exception):
    """The file cannot be trusted, so none of it is used."""


@dataclass
class Reading:
    state: State
    supplied: float | None
    shortfall: float | None
    required: float | None = None  # only when the report prints it
    problem: str = ""              # why this row must not be used


@dataclass
class Report:
    supply_date: dt.date
    readings: list[Reading] = field(default_factory=list)
    printed_totals: dict[str, float] = field(default_factory=dict)  # region: shortfall as printed
    added_totals: dict[str, float] = field(default_factory=dict)    # region: rows added up
    unknown_names: list[str] = field(default_factory=list)

    def add_row(self, states: StateList, name, region: str, supplied, shortfall,
                required=None, generation=None, imports=None) -> None:
        """Record one printed row, after checking it."""
        self.added_totals[region] = round(self.added_totals.get(region, 0) + (shortfall or 0), 2)
        state = states.find(name)
        if state is None:
            if not states.is_not_a_state(name):
                self.unknown_names.append(" ".join(str(name).split()))
            return
        if any(reading.state == state for reading in self.readings):
            raise BadReport(f"{state.name} appears twice")

        problem = ""
        if supplied is None or supplied <= 0:
            problem = f"supplied energy is not usable: {supplied}"
        elif shortfall is None:
            problem = "shortfall is blank"  # a blank is not a zero
        elif shortfall < 0:
            problem = f"shortfall is negative: {shortfall}"
        elif generation is not None and imports is not None \
                and abs(generation + imports - supplied) > BALANCE_LIMIT:
            problem = f"generation {generation:.2f} + imports {imports:.2f} is not {supplied:.2f}"
        elif required is not None and abs(supplied + shortfall - required) > BALANCE_LIMIT:
            problem = f"supplied {supplied:.2f} + shortfall {shortfall:.2f} is not {required:.2f}"
        self.readings.append(Reading(state, supplied, shortfall, required, problem))


# ------------------------------------------------------------------ helpers

def number(value) -> float | None:
    """'1,370.37' -> 1370.37. Blanks and dashes become None, not zero."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    try:
        return round(float(str(value).replace(",", "").strip()), 2)
    except ValueError:
        return None


def printed_date(text) -> dt.date | None:
    """Finds a date such as 18-Dec-2026."""
    match = re.search(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", str(text))
    if not match or match[2].lower() not in MONTHS:
        return None
    return dt.date(int(match[3]), MONTHS.index(match[2].lower()) + 1, int(match[1]))


def column_names(rows: list[list]) -> list[str]:
    """Joins the cells of a two-line heading, column by column."""
    return [name_key("".join(str(cell or "") for cell in column)) for column in zip(*rows)]


def find_columns(names: list[str], wanted: dict[str, str]) -> dict[str, int]:
    """wanted = {field: how its heading starts}. Each must match exactly one column."""
    found = {}
    for field_name, start in wanted.items():
        matches = [i for i, name in enumerate(names) if name.startswith(start)]
        if len(matches) != 1:
            raise BadReport(f"expected one '{start}' column, found {len(matches)}")
        found[field_name] = matches[0]
    return found


def first_page(path: Path) -> tuple[str, list[list[list]]]:
    """Text (without spaces) and tables of a PDF's first page."""
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        text = re.sub(r"\s", "", page.extract_text() or "")
        if not text:
            raise BadReport("the PDF has no readable text; it may be a scan")
        return text, page.extract_tables()


def pdf_supply_date(text: str) -> dt.date:
    match = re.search(r"PowerSupplyPosition.*?For(\d{1,2}-[A-Za-z]{3}-\d{4})", text)
    day = printed_date(match[1]) if match else None
    if day is None:
        raise BadReport("the report date was not found")
    return day


# ------------------------------------------------------------------ Grid-India, XLS

def parse_grid_india(path: Path, states: StateList) -> Report:
    workbook = CalamineWorkbook.from_path(str(path))
    if "MOP_E" not in workbook.sheet_names:
        raise BadReport("sheet MOP_E is missing")
    rows = workbook.get_sheet_by_name("MOP_E").to_python(skip_empty_area=False)

    def section(letter: str, start: int = 0) -> int:
        for i in range(start, len(rows)):
            if str(rows[i][0]).strip().startswith(f"{letter}."):
                return i
        raise BadReport(f"section {letter} is missing")

    reported = None
    for row in rows[:10]:
        for i, cell in enumerate(row):
            if name_key(cell) == "dateofreporting":
                later = [c for c in row[i + 1:] if c not in ("", None)]
                value = later[0] if later else None
                reported = value if isinstance(value, dt.date) else printed_date(value)
    if reported is None:
        raise BadReport("Date of Reporting was not found")
    if isinstance(reported, dt.datetime):
        reported = reported.date()
    report = Report(supply_date=reported - dt.timedelta(days=1))  # published the next day

    # Section A: the regional totals.
    a, b = section("A"), section("B")
    regions = {}
    for row in rows[a:b]:
        heads = {str(cell).strip(): i for i, cell in enumerate(row)}
        if {"NR", "WR", "SR", "ER", "NER"} <= heads.keys():
            regions = {name: heads[name] for name in ("NR", "WR", "SR", "ER", "NER")}
        elif regions and name_key(row[0]).startswith("energyshortage"):
            for name, i in regions.items():
                if number(row[i]) is not None:
                    report.printed_totals[name] = number(row[i])

    # Section C: one row per state.
    c = section("C")
    end = section("D", c)
    head = next((i for i in range(c, end) if "states" in [name_key(cell) for cell in rows[i]]), None)
    if head is None:
        raise BadReport("the States heading is missing")
    names = column_names(rows[c + 1:head + 1])
    column = find_columns(names, {"name": "states", "supplied": "energymet", "shortfall": "energyshortage"})
    region = None
    for row in rows[head + 1:end]:
        name = str(row[column["name"]]).strip()
        if not name:
            continue
        state = states.find(name)
        region = state.region if state else region  # DVC and bulk consumers follow their region's states
        if region is None:
            raise BadReport(f"the first row, {name}, is not a known state")
        report.add_row(states, name, region, number(row[column["supplied"]]), number(row[column["shortfall"]]))
    return report


# ------------------------------------------------------------------ NRLDC, PDF

def parse_nrldc(path: Path, states: StateList) -> Report:
    text, tables = first_page(path)
    report = Report(supply_date=pdf_supply_date(text))
    rows = next((t for t in tables if any(name_key(r[0]).startswith("2astatesload") for r in t)), None)
    if rows is None:
        raise BadReport("table 2(A), State's Load Details, is missing")
    start = next(i for i, r in enumerate(rows) if name_key(r[0]).startswith("2astatesload"))
    end = next((i for i, r in enumerate(rows) if name_key(r[0]).startswith("2b")), len(rows))
    body = next((i for i in range(start + 1, end) if states.find(rows[i][0])), None)
    if body is None:
        raise BadReport("table 2(A) has no state rows")
    column = find_columns(column_names(rows[start + 1:body]), {
        "supplied": "consumption", "shortfall": "shortage", "required": "requirement",
        "generation": "total", "imports": "actdrawal"})
    for row in rows[body:end]:
        value = {field_name: number(row[i]) for field_name, i in column.items()}
        if name_key(row[0]) == "region":
            report.printed_totals["NR"] = value["shortfall"]
        elif row[0]:
            report.add_row(states, row[0], "NR", **value)
    return report


# ------------------------------------------------------------------ SRLDC, PDF

def parse_srldc(path: Path, states: StateList) -> Report:
    text, tables = first_page(path)
    report = Report(supply_date=pdf_supply_date(text))
    for rows in tables:
        body = next((i for i, r in enumerate(rows) if states.find(r[0])), None)
        names = column_names(rows[:body]) if body else []
        if any(name.startswith("availability") for name in names):
            break
    else:
        raise BadReport("table 2(A), State's Load Details, is missing")
    # "Availability" is generation plus planned imports. It is neither supply nor requirement.
    column = find_columns(names, {"supplied": "demandmet", "shortfall": "shortage",
                                  "imports": "drawal", "planned": "netsch"})
    for row in rows[body:]:
        supplied, shortfall = number(row[column["supplied"]]), number(row[column["shortfall"]])
        if name_key(row[0]) in ("total", "region"):
            report.printed_totals["SR"] = shortfall
        elif row[0]:
            parts = [number(cell) for cell in row[1:column["planned"]]]
            generation = None if None in parts else round(sum(parts), 2)
            report.add_row(states, row[0], "SR", supplied, shortfall,
                           generation=generation, imports=number(row[column["imports"]]))
    return report


PARSERS = {"grid_india": parse_grid_india, "nrldc": parse_nrldc, "srldc": parse_srldc}


def parse(source: str, path: Path, expected_date: dt.date, states: StateList) -> Report:
    """Read a file and make sure it is the report its name says it is."""
    try:
        report = PARSERS[source](path, states)
    except BadReport:
        raise
    except Exception as error:  # a damaged file can fail in many ways
        raise BadReport(f"the file could not be read ({type(error).__name__}: {error})") from error
    if report.supply_date != expected_date:
        raise BadReport(f"the file name says {expected_date}, but the report is for {report.supply_date}")
    if not report.readings:
        raise BadReport("no state rows were found")
    return report
