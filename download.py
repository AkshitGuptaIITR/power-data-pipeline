"""Download the daily power reports and save them, unchanged, in data/samples/.

    uv run download.py                       # dates and states from config.yaml
    uv run download.py --dry-run             # show what would be downloaded
    uv run download.py --start 2026-10-15 --end 2026-10-15 --states Kerala --out data/other

Sources
    grid_india  XLS, all states      file list from the website's own (undocumented) API
    nrldc       PDF, northern states file list from the report page's data endpoint
    srldc       PDF, southern states link built from the date

Every version of a report that a site lists is kept. Nothing is ever overwritten.
data/samples/manifest.csv records where each file came from.

Exit code: 0 = every expected report is saved, 1 = something is missing, 2 = bad input.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import re
import ssl
import sys
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import requests
import yaml
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib3.util.ssl_ import create_urllib3_context

try:  # trust the same certificates as the computer's browser
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MAX_DAYS = 31        # keeps requests to the public sites small
DELAY_SECONDS = 1.5  # pause between requests

GRID_API = "https://webapi.grid-india.in/api/v1/file"
GRID_FILES = "https://webcdn.grid-india.in/"
NRLDC_PAGE = "https://nrldc.in/daily/daily-psp-report"
NRLDC_LIST = "https://nrldc.in/get-documents-list/111"
SRLDC_FILES = "https://www.srldc.in/var/ftp/reports/psp/"
# These two sites use an older form of secure connection that Python refuses by default.
OLDER_SITES = ("https://nrldc.in/", "https://www.nrldc.in/",
               "https://www.srldc.in/", "https://srldc.in/")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

# How each source names its files, used to read the supply date from a name.
NAME_DATE = {
    "grid_india": re.compile(r"(\d{2})\.(\d{2})\.(\d{2})_NLDC_PSP", re.I),
    "nrldc": re.compile(r"daily(\d{2})(\d{2})(\d{2})", re.I),
    "srldc": re.compile(r"(\d{2})-(\d{2})-(\d{4})-psp", re.I),
}
EXTENSIONS = {"grid_india": (".xls", ".xlsx"), "nrldc": (".pdf",), "srldc": (".pdf",)}
# The first bytes of a real file. A web error page fails this check.
FIRST_BYTES = {
    ".xls": (b"\xd0\xcf\x11\xe0", b"PK\x03\x04"),
    ".xlsx": (b"PK\x03\x04",),
    ".pdf": (b"%PDF",),
}
MANIFEST_COLUMNS = ["source", "supply_date", "file", "url", "published_at",
                    "downloaded_at", "size_bytes", "sha256", "method"]


class InputError(Exception):
    """A setting or option the user needs to fix."""


# ------------------------------------------------------------------ settings

def read_date(value, name: str) -> dt.date:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise InputError(f"{name} must look like 2026-12-16, not '{value}'") from None


def load_settings(args) -> dict:
    path = Path(args.config)
    if not path.is_file():
        raise InputError(f"settings file not found: {path}")
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    start = read_date(args.start or config.get("start_date"), "start date")
    end = read_date(args.end or config.get("end_date"), "end date")
    if end < start:
        raise InputError(f"end date {end} is before start date {start}")
    days = (end - start).days + 1
    if days > MAX_DAYS:
        raise InputError(f"{days} days requested; the limit is {MAX_DAYS} per run")

    regional = config.get("regional_reports") or {}
    report_for = {state.lower(): source for source, states in regional.items() for state in states}
    known = {s.lower(): s for states in regional.values() for s in states}
    known.update({s.lower(): s for s in config.get("grid_india_only") or []})

    asked = args.states.split(",") if args.states else config.get("states") or []
    asked = [s.strip() for s in asked if s.strip()]
    unknown = [s for s in asked if s.lower() not in known]
    if unknown or not asked:
        problem = f"unknown state: {', '.join(unknown)}" if unknown else "no states given"
        raise InputError(f"{problem}\nValid states: {', '.join(sorted(known.values()))}")

    sources = ["grid_india"]
    for state in asked:
        source = report_for.get(state.lower())
        if source and source not in sources:
            sources.append(source)
    return {
        "dates": [start + dt.timedelta(days=i) for i in range(days)],
        "states": [known[s.lower()] for s in asked],
        "single_source": [known[s.lower()] for s in asked if s.lower() not in report_for],
        "sources": sources,
    }


# ------------------------------------------------------------------ web access

class OlderSiteAdapter(HTTPAdapter):
    """Allows the older connection style (TLS without secure renegotiation).

    The site's certificate and name are still checked. Only OLDER_SITES use this.
    """

    def init_poolmanager(self, *args, **options):
        context = create_urllib3_context()
        context.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        super().init_poolmanager(*args, ssl_context=context, **options)


class Web:
    """Sends requests slowly, and retries when a site is briefly unavailable."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0 (compatible; power-data-pipeline/1.0)"
        # other=0: a security error will not fix itself, so do not retry it.
        retry = Retry(total=3, other=0, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset({"GET", "POST"}))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        for site in OLDER_SITES:
            self.session.mount(site, OlderSiteAdapter(max_retries=retry))
        self.last_request = 0.0

    def request(self, method: str, url: str, **options) -> requests.Response:
        wait = DELAY_SECONDS - (time.monotonic() - self.last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            return self.session.request(method, url, timeout=60, **options)
        finally:
            self.last_request = time.monotonic()


# ------------------------------------------------------------------ finding files
# Each function returns {supply_date: [report, ...]}, where a report has
# "url", "name" and "published_at".

def date_in_name(source: str, name: str) -> dt.date | None:
    match = NAME_DATE[source].search(name)
    if not match:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return dt.date(year if year > 99 else 2000 + year, month, day)
    except ValueError:
        return None


def financial_year(day: dt.date) -> str:
    first = day.year if day.month >= 4 else day.year - 1
    return f"{first}-{(first + 1) % 100:02d}"


def find_grid_india(web: Web, dates: list[dt.date]) -> dict:
    found = {day: [] for day in dates}
    # Files are listed by publication date, so a 31 March report is in the next year's list.
    years = sorted({financial_year(day + dt.timedelta(days=n)) for day in dates for n in (0, 1)})
    for year in years:
        response = web.request("POST", GRID_API, json={
            "_source": "GRDW", "_type": "DAILY_PSP_REPORT", "_fileDate": year, "_month": "00"})
        response.raise_for_status()
        body = response.json()
        if body.get("flagType") != 0:
            raise RuntimeError(f"Grid-India API said: {body.get('retMessage')}")
        for record in body.get("retData") or []:
            path = unquote(record.get("FilePath") or "")
            name = path.rsplit("/", 1)[-1]
            if Path(name).suffix.lower() not in EXTENSIONS["grid_india"]:
                continue
            by_name = date_in_name("grid_india", name)
            by_title = date_in_name("grid_india", record.get("Title_") or "")
            day = by_name or by_title
            if by_name and by_title and by_name != by_title and {by_name, by_title} & set(dates):
                print(f"  WARNING {name}: listed under {by_title}, but its name says {by_name}")
            if day not in found:
                continue
            found[day].append({
                "url": GRID_FILES + quote(path.lstrip("/"), safe="/"),
                "name": name,
                "published_at": to_iso(record.get("ModifiedOn") or record.get("CreatedOn"),
                                       "%d-%m-%Y %H:%M"),
            })
    return found


def find_nrldc(web: Web, dates: list[dt.date]) -> dict:
    found = {day: [] for day in dates}
    headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json",
               "Referer": NRLDC_PAGE}
    offset, page_size = 0, 50
    while True:
        # The site filters on publication date. Allow two weeks for late reports.
        response = web.request("GET", NRLDC_LIST, headers=headers, params={
            "draw": 1, "start": offset, "length": page_size, "search": "",
            "start_date": dates[0].isoformat(),
            "end_date": (dates[-1] + dt.timedelta(days=14)).isoformat()})
        response.raise_for_status()
        body = response.json()
        rows = body.get("data") or []
        for row in rows:
            title = row.get("title") or ""
            day = date_in_name("nrldc", title)
            link = re.search(r"href=['\"]([^'\"]+)['\"]", row.get("download") or "")
            if day not in found or not link:
                continue
            if urlparse(link[1]).hostname not in ("nrldc.in", "www.nrldc.in"):
                raise RuntimeError(f"unexpected download link for {title}: {link[1]}")
            found[day].append({
                "url": link[1], "name": f"daily{day:%d%m%y}.pdf",
                "published_at": to_iso(row.get("file_date_sort"), "%Y-%m-%d %H:%M:%S"),
            })
        offset += page_size
        if not rows or offset >= int(body.get("recordsFiltered") or 0):
            return found


def find_srldc(web: Web, dates: list[dt.date]) -> dict:
    # There is no list to read: the link follows the date.
    found = {}
    for day in dates:
        name = f"{day:%d-%m-%Y}-psp.pdf"
        folder = f"{day.year}/{MONTHS[day.month - 1]}{day:%y}"
        found[day] = [{"url": f"{SRLDC_FILES}{folder}/{name}", "name": name, "published_at": ""}]
    return found


FINDERS = {"grid_india": find_grid_india, "nrldc": find_nrldc, "srldc": find_srldc}


def to_iso(text: str | None, pattern: str) -> str:
    """The sites show Indian time without saying so. Add it explicitly."""
    try:
        return dt.datetime.strptime(text or "", pattern).replace(tzinfo=IST).isoformat()
    except ValueError:
        return ""


# ------------------------------------------------------------------ saving files

def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_manifest(folder: Path) -> list[dict]:
    path = folder / "manifest.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_manifest(folder: Path, rows: list[dict]) -> None:
    rows.sort(key=lambda r: (r["source"], r["supply_date"], r["published_at"], r["file"]))
    temporary = folder / "manifest.csv.part"
    with open(temporary, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, MANIFEST_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(folder / "manifest.csv")


def manifest_row(folder: Path, source: str, day: dt.date, path: Path, content: bytes, **extra) -> dict:
    row = {"source": source, "supply_date": day.isoformat(),
           "file": path.relative_to(folder).as_posix(), "url": "", "published_at": "",
           "downloaded_at": "", "size_bytes": len(content), "sha256": sha256(content),
           "method": "script"}
    row.update(extra)
    return row


def already_saved(folder: Path, rows: list[dict], report: dict) -> bool:
    """True if this exact version was downloaded before and is still intact."""
    if not report["published_at"]:
        return False  # the link never changes, so only a fresh download shows a correction
    for row in rows:
        if (row["url"], row["published_at"]) == (report["url"], report["published_at"]):
            path = folder / row["file"]
            if path.is_file() and sha256(path.read_bytes()) == row["sha256"]:
                return True
    return False


def download(web: Web, folder: Path, rows: list[dict], source: str, day: dt.date, report: dict) -> str:
    """Fetch one report. Returns 'new', 'corrected', 'unchanged' or 'not published'."""
    if already_saved(folder, rows, report):
        return "unchanged"
    response = web.request("GET", report["url"])
    if response.status_code == 404:
        return "not published"
    response.raise_for_status()
    content = response.content
    extension = Path(report["name"]).suffix.lower()
    if not content.startswith(FIRST_BYTES[extension]):
        raise RuntimeError(f"the site did not return a real {extension} file")

    published = report["published_at"]
    if not published and response.headers.get("Last-Modified"):
        try:
            published = parsedate_to_datetime(response.headers["Last-Modified"]).astimezone(IST).isoformat()
        except (TypeError, ValueError):
            published = ""

    digest = sha256(content)
    earlier = [r for r in rows if (r["source"], r["supply_date"]) == (source, day.isoformat())]
    for row in earlier:
        saved = folder / row["file"]
        if row["sha256"] == digest and saved.is_file() and sha256(saved.read_bytes()) == digest:
            if not row["url"]:  # saved by hand earlier: now we know where it came from
                row.update(url=report["url"], published_at=published)
                write_manifest(folder, rows)
            return "unchanged"

    target = folder / source / re.sub(r"[^\w.\- &()]", "_", report["name"])
    if target.exists() and sha256(target.read_bytes()) != digest:
        # Same name, different content: keep both versions.
        target = target.with_name(f"{target.stem}__{digest[:8]}{target.suffix}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    temporary.write_bytes(content)
    temporary.replace(target)  # a half-finished download never looks complete

    rows[:] = [r for r in rows if r["file"] != target.relative_to(folder).as_posix()]
    rows.append(manifest_row(folder, source, day, target, content, url=report["url"],
                             published_at=published,
                             downloaded_at=dt.datetime.now(IST).isoformat(timespec="seconds")))
    write_manifest(folder, rows)
    return "corrected" if any(r["sha256"] != digest for r in earlier) else "new"


def register_manual_files(folder: Path, rows: list[dict]) -> int:
    """Add files that were saved by hand to the manifest."""
    listed, added = {row["file"] for row in rows}, 0
    for source, extensions in EXTENSIONS.items():
        for path in sorted((folder / source).glob("*")):
            day = date_in_name(source, path.name)
            if path.suffix.lower() not in extensions or path.relative_to(folder).as_posix() in listed:
                continue
            content = path.read_bytes()
            if day is None or not content.startswith(FIRST_BYTES[path.suffix.lower()]):
                print(f"  WARNING {path.name}: skipped (no date in its name, or not a real report)")
                continue
            rows.append(manifest_row(folder, source, day, path, content, method="manual"))
            added += 1
    if added:
        write_manifest(folder, rows)
    return added


# ------------------------------------------------------------------ main program

def run(settings: dict, folder: Path, dry_run: bool = False) -> int:
    dates, web = settings["dates"], Web()
    print(f"Dates:   {dates[0]} to {dates[-1]} ({len(dates)} days)")
    print(f"States:  {', '.join(settings['states'])}")
    print(f"Sources: {', '.join(settings['sources'])}")
    for state in settings["single_source"]:
        print(f"Note:    {state} has no regional report set up, so it uses Grid-India only")

    rows = read_manifest(folder)
    if not dry_run:
        added = register_manual_files(folder, rows)
        if added:
            print(f"Added {added} file(s) saved by hand to the manifest")

    problems = []
    for source in settings["sources"]:
        print(f"\n{source}")
        try:
            found = FINDERS[source](web, dates)
        except (requests.RequestException, RuntimeError, ValueError) as error:
            print(f"  FAILED to read the file list: {error}")
            problems.append(f"{source}: file list could not be read, so updates were not checked")
            continue
        for day in dates:
            # Oldest version first, so a correction is always saved after the original.
            reports = sorted(found[day], key=lambda r: r["published_at"])
            if not reports:
                print(f"  {day}  not listed")
            for report in reports:
                if dry_run:
                    published = report["published_at"] or "time not listed"
                    print(f"  {day}  {report['name']}  ({published})")
                    continue
                try:
                    result = download(web, folder, rows, source, day, report)
                except (requests.RequestException, RuntimeError, OSError) as error:
                    result = f"FAILED: {error}"
                    problems.append(f"{source} {day}: {report['name']} could not be downloaded")
                print(f"  {day}  {report['name']}  {result}")

    if dry_run:
        print("\nDry run: nothing was downloaded.")
        return 1 if problems else 0

    print(f"\nSaved in {folder}")
    for source in settings["sources"]:
        have = {r["supply_date"] for r in rows if r["source"] == source and (folder / r["file"]).is_file()}
        missing = [day.isoformat() for day in dates if day.isoformat() not in have]
        print(f"  {source:<11} {len(dates) - len(missing)} of {len(dates)} days")
        problems += [f"{source} {day}: no file saved" for day in missing]
    if problems:
        print("\nNeeds attention:")
        for problem in problems:
            print(f"  - {problem}")
        print(f"\nYou can save a missing file by hand in {folder / '<source>'} and run this again.")
        return 1
    print("\nEvery expected report is saved.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Download the daily power reports.")
    parser.add_argument("--start", help="first supply date, such as 2026-12-16")
    parser.add_argument("--end", help="last supply date, such as 2026-12-22")
    parser.add_argument("--states", help="state names separated by commas")
    parser.add_argument("--out", default=str(ROOT / "data" / "samples"), help="folder to save in")
    parser.add_argument("--config", default=str(ROOT / "config.yaml"), help="settings file")
    parser.add_argument("--dry-run", action="store_true", help="list the files without saving them")
    args = parser.parse_args()
    try:
        return run(load_settings(args), Path(args.out).resolve(), args.dry_run)
    except InputError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
