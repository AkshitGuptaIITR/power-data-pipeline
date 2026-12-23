"""Tests for download.py. The websites are simulated, so no internet is used."""

import json

import pytest
import requests

import download
from conftest import WEEK
from pipeline.files import read_manifest, sha256
from pipeline.settings import load_settings

XLS, PDF = b"\xd0\xcf\x11\xe0", b"%PDF"


def reply(code=200, body=b""):
    response = requests.Response()
    response.status_code = code
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


class FakeWeb:
    """Answers like the three sites did when their lists were checked on 23 December 2026."""

    def __init__(self):
        self.grid, self.nrldc, self.files, self.calls, self.blocked = [], [], {}, [], ""
        for number, day in enumerate(WEEK, start=100):
            published = f"{day.day + 1}-12-2026 10:00"
            self.add_grid(f"{day:%d.%m.%y}_NLDC_PSP_{number}.xls", published, XLS + str(day).encode())
            self.add_grid(f"{day:%d.%m.%y}_NLDC_PSP_{number}.pdf", published, PDF)
            self.add_nrldc(day, "first", f"2026-12-{day.day + 1} 07:25:20", PDF + b"n" + str(day).encode())
            self.files[srldc_url(day)] = PDF + b"s" + str(day).encode()

    def add_grid(self, name, published, content):
        path = f"files/grdw/2026/12/{name}"
        self.grid.append({"FilePath": path, "Title_": name[:17], "ModifiedOn": published})
        self.files[download.GRID_FILES + path] = content

    def add_nrldc(self, day, key, published, content):
        url = f"https://nrldc.in/download-file?any={key}-daily{day:%d%m%y}.pdf"
        self.nrldc.append({"title": f"daily{day:%d%m%y}", "file_date_sort": published,
                           "download": f"<a href='{url}'></a>"})
        self.files[url] = content

    def request(self, method, url, **options):
        self.calls.append(url)
        if self.blocked and self.blocked in url:
            raise requests.ConnectionError("blocked")
        if url == download.GRID_API:
            assert method == "POST"
            return reply(body={"flagType": 0, "retData": self.grid})
        if url == download.NRLDC_LIST:
            assert options["headers"]["X-Requested-With"] == "XMLHttpRequest"  # the site returns nothing without it
            start = options["params"]["start"]
            return reply(body={"recordsFiltered": len(self.nrldc), "data": self.nrldc[start:start + 50]})
        return reply(body=self.files[url]) if url in self.files else reply(404, b"<html>")


def srldc_url(day):
    return f"{download.SRLDC_FILES}2026/Dec26/{day:%d-%m-%Y}-psp.pdf"


@pytest.fixture
def web(monkeypatch):
    fake = FakeWeb()
    monkeypatch.setattr(download, "Web", lambda: fake)
    return fake


@pytest.fixture
def settings():
    return load_settings("2026-12-16", "2026-12-22", "Assam,Kerala,Rajasthan")


def contents(folder):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_downloads_every_report_and_a_rerun_changes_nothing(web, settings, tmp_path):
    assert download.run(settings, tmp_path) == 0
    rows = read_manifest(tmp_path)
    assert len(rows) == 21 and rows[0]["published_at"] == "2026-12-17T10:00:00+05:30"
    before = contents(tmp_path)
    web.calls.clear()
    assert download.run(settings, tmp_path) == 0
    assert contents(tmp_path) == before
    assert not any("webcdn" in url or "download-file" in url for url in web.calls)  # nothing fetched again


def test_corrected_reports_are_kept_beside_the_originals(web, settings, tmp_path):
    download.run(settings, tmp_path)
    day = WEEK[2]
    web.add_grid("18.12.26_NLDC_PSP_999.xls", "20-12-2026 16:38", XLS + b"new")
    web.add_nrldc(day, "second", "2026-12-20 09:00:00", PDF + b"new n")
    web.files[srldc_url(day)] = PDF + b"new s"  # same link, new content
    assert download.run(settings, tmp_path) == 0
    rows = [row for row in read_manifest(tmp_path) if row["supply_date"] == str(day)]
    assert len({row["file"] for row in rows}) == 6
    assert all(sha256((tmp_path / row["file"]).read_bytes()) == row["sha256"] for row in rows)


def test_problems_are_reported_and_the_rest_still_downloads(web, settings, tmp_path, capsys):
    web.blocked = "nrldc.in"
    web.files[srldc_url(WEEK[0])] = b"<html>error page"
    del web.files[srldc_url(WEEK[1])]
    assert download.run(settings, tmp_path) == 1
    printed = capsys.readouterr().out
    assert "did not return a real .pdf file" in printed and "not published" in printed
    assert "nrldc: file list could not be read" in printed
    assert len(read_manifest(tmp_path)) == 12 and not list(tmp_path.rglob("*.part"))


def test_file_saved_by_hand_is_added_to_the_manifest(web, settings, tmp_path):
    (tmp_path / "srldc").mkdir()
    (tmp_path / "srldc" / "16-12-2026-psp.pdf").write_bytes(web.files[srldc_url(WEEK[0])])
    web.blocked = "srldc.in"
    download.run(settings, tmp_path)
    assert [row["file"] for row in read_manifest(tmp_path) if row["method"] == "manual"] == ["srldc/16-12-2026-psp.pdf"]


def test_dry_run_saves_nothing(web, settings, tmp_path):
    assert download.run(settings, tmp_path / "new", dry_run=True) == 0
    assert not (tmp_path / "new").exists()


def test_only_the_two_older_sites_use_the_older_connection_style():
    session = download.Web().session
    older = [url for url in (download.NRLDC_LIST, download.SRLDC_FILES, download.GRID_API,
                             download.GRID_FILES, "https://nrldc.in.example.com/")
             if isinstance(session.get_adapter(url), download.OlderSiteAdapter)]
    assert older == [download.NRLDC_LIST, download.SRLDC_FILES]
