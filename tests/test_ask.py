"""Tests for ask.py. Gemini is simulated, so no key or internet is needed."""

import json
import shutil

import pytest
import requests

import ask
from conftest import SAMPLES
from demo import Demo
from pipeline.build import run
from pipeline.settings import InputError, load_settings

WEEK = ("2026-12-16", "2026-12-22", "Assam,Kerala,Rajasthan")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    path = tmp_path_factory.mktemp("ask") / "power.db"
    run(load_settings(*WEEK), SAMPLES, path)
    return path


@pytest.fixture(scope="module")
def corrected(tmp_path_factory):
    demo = Demo(tmp_path_factory.mktemp("ask_demo") / "demo")
    demo.play()
    return demo.db


def lookup(name, call_id="c1", **arguments):
    return [{"type": "thought", "signature": f"sig-{call_id}"},
            {"type": "function_call", "id": call_id, "name": name, "arguments": arguments}]


def says(text):
    return [{"type": "model_output", "content": [{"type": "text", "text": text}]}]


class FakeGemini:
    """Replies from a script, and keeps what it was sent."""

    def __init__(self, *replies):
        self.replies, self.sent, self.instructions = list(replies), [], ""

    def send(self, instructions, steps):
        self.instructions = instructions
        self.sent.append(json.loads(json.dumps(steps)))
        return self.replies.pop(0)


def test_answer_uses_a_lookup_and_adds_the_limitations(database):
    gemini = FakeGemini(lookup("state_totals"), says("Rajasthan had the largest shortfall, 31.01 MU (1.28%)."))
    text = ask.ask("Which state had the worst shortfall?", gemini, database)
    assert text.startswith("Rajasthan had the largest shortfall, 31.01 MU (1.28%).")
    assert "not cross-checked: Assam, 16 December to 22 December" in text
    assert "Warning for Rajasthan, 18 December" in text
    assert "covers only Assam, Kerala, Rajasthan, 16 December to 22 December 2026" in text
    assert "CHECK THIS ANSWER" not in text
    assert "Assam, Kerala, Rajasthan" in gemini.instructions and "2026-12-16 to 2026-12-22" in gemini.instructions


def test_conversation_is_sent_back_exactly_as_received(database):
    """The API needs its own steps, with their signatures, and a result matched to the call by id."""
    gemini = FakeGemini(lookup("state_totals", "a7"), says("31.01 MU."))
    ask.ask("?", gemini, database)
    question, thought, call, result = gemini.sent[1]
    assert question == {"type": "user_input", "content": [{"type": "text", "text": "?"}]}
    assert [thought, call] == lookup("state_totals", "a7")
    assert (result["type"], result["call_id"], result["name"]) == ("function_result", "a7", "state_totals")
    assert json.loads(result["result"][0]["text"])["states"]["Assam"]["shortfall"] == 2.7


def test_only_limitations_of_the_rows_used_are_shown(database):
    text = ask.ask("?", FakeGemini(lookup("daily_figures", states=["Kerala"], start="2026-12-16", end="2026-12-16"),
                                   says("Kerala fell 0.71 MU short.")), database)
    assert "Assam," not in text.replace("covers only Assam,", "") and "Warning" not in text and "zero" not in text


def test_invented_number_is_sent_back_then_flagged(database):
    fixed = FakeGemini(lookup("state_totals"), says("It was 99.9 MU."), says("It was 31.01 MU."))
    text = ask.ask("?", fixed, database)
    assert "99.9" in fixed.sent[2][-1]["content"][0]["text"]
    assert text.startswith("It was 31.01 MU.") and "CHECK" not in text
    stubborn = FakeGemini(lookup("state_totals"), says("It was 99.9 MU."), says("It was 99.9 MU."))
    assert "CHECK THIS ANSWER: these numbers are not in the data: 99.9" in ask.ask("?", stubborn, database)


def test_answer_from_memory_is_flagged(database):
    assert "CHECK THIS ANSWER" in ask.ask("?", FakeGemini(says("About 31.01 MU."), says("About 31.01 MU.")), database)


@pytest.mark.parametrize(("text", "wrong"), [
    ("On 19 December 2026 the shortfall was 7.70 MU, or 2.2%.", []),
    ("Supply fell by 0.34 MU to 341.14 MU.", []),
    ("It needed 1,348.84 MU.", ["1,348.84"]),
    ("The shortfall was 7.71 MU.", ["7.71"]),
    ("No figures at all.", [])])
def test_number_check(database, text, wrong):
    lookups = ask.Lookups(database)
    lookups.call("daily_figures", {"states": ["Rajasthan"], "start": "2026-12-19", "end": "2026-12-19"})
    assert ask.unsupported(text, ask.numbers_in(lookups.results)) == wrong
    lookups.close()


def test_correction_and_conflict_are_explained(corrected):
    gemini = FakeGemini(lookup("change_history", state="Rajasthan", date="2026-12-18"),
                        says("It was corrected from 5.15 to 5.65 MU."))
    text = ask.ask("Was Rajasthan corrected?", gemini, corrected)
    assert "CHECK" not in text
    assert "The sources disagree for Rajasthan on 18 December" in text and "+0.50 MU shortfall" in text
    assert "Corrected after it was first loaded: Rajasthan, 18 December" in text


def test_missing_day_is_reported_not_counted_as_zero(tmp_path, capsys):
    demo = Demo(tmp_path / "demo")
    shutil.copytree(SAMPLES, demo.reports)
    demo.first_run()  # Assam has no figures for 22 December
    lookups = ask.Lookups(demo.db)
    totals = lookups.call("state_totals", {"states": ["Assam"]})
    assert totals["states"]["Assam"]["days_with_data"] == 6 and totals["states"]["Assam"]["shortfall"] == 2.31
    assert lookups.notes()[0].startswith("No data: Assam, 22 December.")
    lookups.close()


@pytest.mark.parametrize(("name", "arguments", "message"), [
    ("state_totals", {"states": ["Gujarat"]}, "Gujarat is not in the table"),
    ("state_totals", {"states": ["Atlantis"]}, "Atlantis is not in the table"),
    ("daily_figures", {"start": "2027-01-01", "end": "2027-01-02"}, "no data for these dates"),
    ("daily_figures", {"start": "19 December"}, "Invalid isoformat"),
    ("delete_everything", {}, "no lookup called"),
    ("rows", {}, "no lookup called"),
    ("state_totals", {"sql": "DROP TABLE power"}, "unexpected keyword")])
def test_bad_request_is_explained_to_the_model(database, name, arguments, message):
    lookups = ask.Lookups(database)
    assert message in lookups.call(name, arguments)["error"]
    assert lookups.used == {}
    lookups.close()


def test_the_model_cannot_change_the_data(database):
    lookups = ask.Lookups(database)
    with pytest.raises(Exception, match="readonly"):
        lookups.connection.execute("DELETE FROM power")
    lookups.close()


def test_every_tool_exists_and_an_endless_loop_stops(database):
    assert all(callable(getattr(ask.Lookups, item["name"])) for item in ask.TOOLS)
    with pytest.raises(ask.GeminiError, match="did not finish"):
        ask.ask("?", FakeGemini(*[lookup("state_totals")] * ask.MAX_ROUNDS), database)


# ------------------------------------------------------------------ the web request

class FakeReply:
    def __init__(self, status, body):
        self.status_code, self.body, self.reason = status, body, "Bad"

    def json(self):
        return self.body


@pytest.fixture
def web(monkeypatch):
    calls, replies = [], []

    def post(url, json, headers, timeout):
        calls.append((url, json, headers))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(ask.requests, "post", post)
    monkeypatch.setattr(ask.time, "sleep", lambda seconds: None)
    return calls, replies


def test_request_format_and_where_the_key_goes(web):
    calls, replies = web
    replies.append(FakeReply(200, {"status": "completed", "steps": [ask.said("echo"), *says("Hi")]}))
    assert ask.Gemini("SECRET", "some-model").send("rules", [ask.said("Hello")]) == says("Hi")
    url, body, headers = calls[0]
    assert (body["model"], body["store"], body["system_instruction"]) == ("some-model", False, "rules")
    assert headers == {"x-goog-api-key": "SECRET"} and "SECRET" not in url + json.dumps(body)


def test_errors_are_clear_and_never_show_the_key(web):
    calls, replies = web
    gemini = ask.Gemini("SECRET", "m")
    for reply, message in [
            (FakeReply(403, {"error": {"message": "bad key SECRET"}}), "check GEMINI_API_KEY"),
            (FakeReply(404, {}), "check GEMINI_MODEL"), (FakeReply(429, {}), "usage limit"),
            (FakeReply(200, {"status": "failed", "steps": []}), "status: failed"),
            (requests.ConnectionError("SECRET"), "could not be reached")]:
        replies.append(reply)
        with pytest.raises(ask.GeminiError, match=message) as error:
            gemini.send("", [])
        assert "SECRET" not in str(error.value)


def test_busy_server_is_tried_again(web):
    calls, replies = web
    replies += [FakeReply(503, {}), FakeReply(503, {}), FakeReply(200, {"steps": says("Hi")})]
    assert ask.Gemini("k", "m").send("", []) == says("Hi") and len(calls) == 3


def test_env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("\ufeff# note\nGEMINI_API_KEY = 'a=b'\r\nGEMINI_MODEL=m\n#X=1", encoding="utf-8")
    assert ask.read_env(path) == {"GEMINI_API_KEY": "a=b", "GEMINI_MODEL": "m"}
    monkeypatch.setattr(ask, "ROOT", tmp_path / "none")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(InputError, match="GEMINI_API_KEY"):
        ask.connect_to_gemini()
