"""Ask a question about the power table in plain English. Optional: it needs a Gemini API key and internet.

    uv run ask.py "Which state had the worst shortfall?"
    uv run ask.py --examples        # answers five set questions and saves them in output/ask_examples.md

The key and model come from GEMINI_API_KEY and GEMINI_MODEL, in the environment or in a .env file.

How it keeps the answers honest:
  * The model has no access to the database. It can only ask for the four lookups below, which only read.
  * Every number in the answer is checked against what the lookups returned.
  * The data limitations are added by this code, from the rows that were used, not by the model.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import requests
import truststore

from pipeline.settings import ROOT, InputError, load_settings

API = "https://generativelanguage.googleapis.com/v1beta/interactions"
MAX_ROUNDS = 6

EXAMPLES = [
    "Which state had the worst shortfall?",
    "What happened in Rajasthan on 19 December?",
    "How reliable are the figures for Assam?",
    "Why did supply fall in Rajasthan?",
    "What was the shortfall in Gujarat?",
]

INSTRUCTIONS = """You answer questions about a small table of daily electricity figures for Indian states.
The table has: {states}. Dates: {first} to {last}. It has nothing else.

Meaning of the columns, all in MU (million units, the same as GWh):
- required: the energy the state needed. supplied: the energy it received. shortfall: required minus supplied.
- shortfall_pct: shortfall as a percentage of required.

Rules:
- Use the lookups for every figure. Never use a figure from memory, and never calculate a new one.
- If the table cannot answer the question, say so plainly. It has no causes, forecasts, prices, power cuts
  or other states and dates. Do not guess at a reason.
- "Worst" can mean the most energy (MU) or the highest percentage. If they differ, give both.
- Answer in one to four short plain sentences, without headings, tables or bold text.
- Do not add warnings about data quality unless the question is about quality. They are added separately."""

PERIOD = {
    "states": {"type": "array", "items": {"type": "string"}, "description": "State names. Leave out for all."},
    "start": {"type": "string", "description": "First date, YYYY-MM-DD. Leave out for the first available."},
    "end": {"type": "string", "description": "Last date, YYYY-MM-DD. Leave out for the last available."},
}


def tool(name: str, description: str, properties: dict, required: tuple = ()) -> dict:
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required)}}


TOOLS = [
    tool("state_totals", "Totals for each state over a period: required, supplied, shortfall, percentage, share of the "
         "shortfall, the worst day and the day with the highest requirement. Use it to compare states.", PERIOD),
    tool("daily_figures", "Figures for each day, with the change from the day before. "
         "Use it for one day or a day-by-day pattern.", PERIOD),
    tool("data_quality", "How far the figures can be trusted: whether two sources agree, and the known problems.", PERIOD),
    tool("change_history", "Old and new values each time a figure was created or corrected.",
         {"state": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD"}}, ("state", "date")),
]


def day(value: str) -> str:
    date = dt.date.fromisoformat(value)
    return f"{date.day} {date:%B}"


def day_ranges(values: list[str]) -> str:
    """Dates in order, with neighbouring days joined: 16 to 18 December, 21 December."""
    groups: list[list[str]] = []
    for value in sorted(values):
        after_last = groups and dt.date.fromisoformat(value) - dt.date.fromisoformat(groups[-1][-1]) == dt.timedelta(1)
        if after_last:
            groups[-1].append(value)
        else:
            groups.append([value])
    return ", ".join(day(group[0]) if len(group) == 1 else f"{day(group[0])} to {day(group[-1])}" for group in groups)


# ------------------------------------------------------------------ the lookups

class Lookups:
    """The only way to the data. It opens the database read-only and remembers which rows were used."""

    def __init__(self, database: Path):
        self.connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        self.connection.row_factory = sqlite3.Row
        self.spellings = load_settings().state_list
        self.states = {row["state_code"]: row["state"] for row in self.connection.execute(
            "SELECT DISTINCT state_code, state FROM power ORDER BY state")}
        self.first, self.last = self.connection.execute(
            "SELECT MIN(supply_date), MAX(supply_date) FROM power").fetchone()
        if not self.states:
            raise InputError("the power table is empty; run run_pipeline.py first")
        self.used: dict[tuple, dict] = {}  # rows behind the answer
        self.results: list[dict] = []  # everything the model was shown

    def close(self) -> None:
        self.connection.close()

    def call(self, name: str, arguments: dict) -> dict:
        """Run one lookup. A bad request is explained to the model instead of stopping the program."""
        allowed = {item["name"]: getattr(self, item["name"]) for item in TOOLS}
        try:
            if name not in allowed:
                raise InputError(f"there is no lookup called {name}")
            result = allowed[name](**arguments)
        except (InputError, TypeError, ValueError) as error:
            result = {"error": str(error)}
        self.results.append({"asked": arguments, "result": result})
        return result

    def code(self, name: str) -> str:
        state = self.spellings.find(name)
        if state is None or state.code not in self.states:
            raise InputError(f"{name} is not in the table, which only has {', '.join(self.states.values())}")
        return state.code

    def rows(self, states=None, start=None, end=None) -> list[dict]:
        codes = [self.code(name) for name in states] if states else list(self.states)
        start, end = (dt.date.fromisoformat(value or default).isoformat()
                      for value, default in ((start, self.first), (end, self.last)))
        found = [dict(row) for row in self.connection.execute(
            f"""SELECT * FROM power WHERE state_code IN ({', '.join('?' * len(codes))})
                AND supply_date BETWEEN ? AND ? ORDER BY state, supply_date""", (*codes, start, end))]
        if not found:
            raise InputError(f"no data for these dates; the table covers {self.first} to {self.last}")
        self.used.update({(row["state_code"], row["supply_date"]): row for row in found})
        return found

    def state_totals(self, states=None, start=None, end=None) -> dict:
        rows = self.rows(states, start, end)
        known = [row for row in rows if row["energy_required_mu"] is not None]

        def add(some: list[dict], name: str) -> float:
            return round(sum(row[name] for row in some), 2)

        def point(row: dict) -> dict:
            return {"date": row["supply_date"], "required": row["energy_required_mu"],
                    "shortfall": row["energy_shortfall_mu"], "shortfall_pct": row["shortfall_pct"]}

        def summary(some: list[dict]) -> dict:
            required, shortfall = add(some, "energy_required_mu"), add(some, "energy_shortfall_mu")
            return {"required": required, "supplied": add(some, "energy_supplied_mu"), "shortfall": shortfall,
                    "shortfall_pct": round(100 * shortfall / required, 2) if required else None}

        together = summary(known)
        result = {}
        for state in sorted({row["state"] for row in rows}):
            mine = [row for row in known if row["state"] == state]
            result[state] = {"days_with_data": len(mine)}
            if mine:
                totals = summary(mine)
                worst = max(mine, key=lambda row: row["energy_shortfall_mu"])
                result[state] |= totals | {
                    "share_of_shortfall_pct": round(100 * totals["shortfall"] / together["shortfall"], 1)
                    if together["shortfall"] else 0,
                    "days_with_a_shortfall": sum(row["energy_shortfall_mu"] > 0 for row in mine),
                    "worst_day": point(worst) if worst["energy_shortfall_mu"] > 0 else None,
                    "highest_requirement_day": point(max(mine, key=lambda row: row["energy_required_mu"]))}
        return {"from": rows[0]["supply_date"], "to": max(row["supply_date"] for row in rows),
                "number_of_states": len(result), "states": result, "all_states_together": together}

    def daily_figures(self, states=None, start=None, end=None) -> dict:
        days = []
        for row in self.rows(states, start, end):
            before = self.connection.execute(
                "SELECT * FROM power WHERE state_code = ? AND supply_date = DATE(?, '-1 day')",
                (row["state_code"], row["supply_date"])).fetchone()
            short = {"required": "energy_required_mu", "supplied": "energy_supplied_mu",
                     "shortfall": "energy_shortfall_mu"}
            item = {"state": row["state"], "date": row["supply_date"],
                    **{name: row[column] for name, column in short.items()}, "shortfall_pct": row["shortfall_pct"]}
            if before and None not in (before["energy_required_mu"], row["energy_required_mu"]):
                item["change_from_day_before"] = {
                    name: round(row[column] - before[column], 2) for name, column in short.items()}
            days.append(item)
        return {"number_of_rows": len(days), "days": days}

    def data_quality(self, states=None, start=None, end=None) -> dict:
        rows = self.rows(states, start, end)
        result = {}
        for row in rows:
            entry = result.setdefault(row["state"], {"days_by_status": {}, "main_source": row["source_used"],
                                                     "second_source": None, "largest_difference_mu": None})
            status = row["comparison_status"]
            entry["days_by_status"][status] = entry["days_by_status"].get(status, 0) + 1
            if row["compared_with"]:
                gap = max(abs(row["supplied_diff_mu"]), abs(row["shortfall_diff_mu"]))
                entry["second_source"] = row["compared_with"]
                entry["largest_difference_mu"] = max(gap, entry["largest_difference_mu"] or 0)
        return {"states": result, "known_problems": self.limitations(rows),
                "status_meanings": {"agreed": "two sources match", "conflict": "two sources differ",
                                    "single_source": "only one source, so not cross-checked", "missing": "no data"}}

    def change_history(self, state: str, date: str) -> dict:
        row = self.rows([state], date, date)[0]
        entries = self.connection.execute(
            """SELECT revision_no, event, reason, old_required, new_required, old_supplied, new_supplied,
                      old_shortfall, new_shortfall, old_source, new_source, old_status, new_status
               FROM power_log WHERE state_code = ? AND supply_date = ? ORDER BY revision_no""",
            (row["state_code"], row["supply_date"])).fetchall()
        return {"state": row["state"], "date": row["supply_date"], "entries": [dict(entry) for entry in entries]}

    # -------------------------------------------------------------- limitations

    def limitations(self, rows: list[dict]) -> list[str]:
        """What a reader must know about these rows. Worked out from the table, never by the model."""
        notes = []

        def days_of(some: list[dict]) -> str:
            by_state: dict[str, list[str]] = {}
            for row in sorted(some, key=lambda row: (row["state"], row["supply_date"])):
                by_state.setdefault(row["state"], []).append(row["supply_date"])
            return "; ".join(f"{state}, {day_ranges(days)}" for state, days in by_state.items())

        def having(status: str) -> list[dict]:
            return [row for row in rows if row["comparison_status"] == status]

        if having("missing"):
            notes.append(f"No data: {days_of(having('missing'))}. Totals leave these days out; they are not zero.")
        for row in having("conflict"):
            notes.append(f"The sources disagree for {row['state']} on {day(row['supply_date'])}: "
                         f"{row['source_used']} minus {row['compared_with']} is {row['supplied_diff_mu']:+.2f} MU "
                         f"supplied and {row['shortfall_diff_mu']:+.2f} MU shortfall. "
                         f"The {row['source_used']} figure is shown.")
        if having("single_source"):
            notes.append(f"Only one source, so not cross-checked: {days_of(having('single_source'))}.")
        flagged = [row for row in rows if "regional_total_mismatch" in (row["quality_flags"] or "")]
        if flagged:
            notes.append(f"Warning for {days_of(flagged)}: in the source report, the state shortfalls in that region "
                         "do not add up to its printed total.")
        corrected = [row for row in rows if self.connection.execute(
            "SELECT 1 FROM power_log WHERE state_code = ? AND supply_date = ? AND event = 'CORRECTED'",
            (row["state_code"], row["supply_date"])).fetchone()]
        if corrected:
            notes.append(f"Corrected after it was first loaded: {days_of(corrected)}. The old value is in power_log.")
        if any(row["energy_shortfall_mu"] == 0 for row in rows):
            notes.append("A shortfall of zero means none was reported, not that nobody lost power.")
        return notes

    def notes(self) -> list[str]:
        """The limitations shown under an answer."""
        general = (f"The table covers only {', '.join(self.states.values())}, {day(self.first)} to {day(self.last)} "
                   f"{self.last[:4]}. Figures are as reported by states and utilities.")
        return [*self.limitations(list(self.used.values())), general]


# ------------------------------------------------------------------ checking the numbers

NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def numbers_in(value) -> set[float]:
    """Every number in the lookup results, including the parts of dates."""
    if isinstance(value, dict):
        return set().union(*(numbers_in(item) for item in [*value.keys(), *value.values()]))
    if isinstance(value, (list, tuple)):
        return set().union(*(numbers_in(item) for item in value))
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, (int, float)):
        return {abs(float(value))}
    return {float(part) for part in re.findall(r"\d+(?:\.\d+)?", str(value))}


def unsupported(answer: str, known: set[float]) -> list[str]:
    """Numbers in the answer that no lookup returned. A rounded figure counts as supported."""
    found = []
    for text in NUMBER.findall(answer):
        text = text.rstrip(",")
        decimals = len(text.partition(".")[2])
        value = float(text.replace(",", ""))
        if not any(abs(value - number) <= 0.5 * 10 ** -decimals + 1e-9 for number in known):
            found.append(text)
    return list(dict.fromkeys(found))


# ------------------------------------------------------------------ Gemini

class GeminiError(Exception):
    pass


class Gemini:
    def __init__(self, key: str, model: str):
        truststore.inject_into_ssl()  # use the computer's own trusted certificates
        self.key, self.model = key, model

    def send(self, instructions: str, steps: list[dict]) -> list[dict]:
        """Send the whole conversation and return the model's new steps. It asks Google not to store it."""
        body = {"model": self.model, "store": False, "system_instruction": instructions,
                "tools": TOOLS, "input": steps}
        for attempt in range(3):
            try:
                response = requests.post(API, json=body, headers={"x-goog-api-key": self.key}, timeout=90)
            except requests.RequestException as error:
                raise GeminiError(f"Gemini could not be reached ({type(error).__name__})") from None
            if response.status_code not in (500, 503) or attempt == 2:
                break
            time.sleep(2 * (attempt + 1))  # busy: wait a little and try again
        if response.status_code != 200:
            raise GeminiError(self.explain(response))
        reply = response.json()
        steps = [step for step in reply.get("steps", []) if step.get("type") not in ("user_input", "function_result")]
        if not steps:
            raise GeminiError(f"Gemini returned no answer (status: {reply.get('status', 'unknown')})")
        return steps

    def explain(self, response: requests.Response) -> str:
        hint = {401: "check GEMINI_API_KEY", 403: "check GEMINI_API_KEY", 404: "check GEMINI_MODEL",
                429: "the usage limit was reached; wait and try again"}.get(response.status_code, "")
        try:
            detail = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = response.reason or ""
        detail = str(detail).replace(self.key, "<key>")[:300]
        return f"Gemini refused the request ({response.status_code}{': ' + hint if hint else ''}). {detail}"


def said(text: str) -> dict:
    return {"type": "user_input", "content": [{"type": "text", "text": text}]}


def answer(question: str, gemini, lookups: Lookups) -> str:
    """Let the model use the lookups until it answers, then check its numbers and add the limitations."""
    instructions = INSTRUCTIONS.format(states=", ".join(lookups.states.values()), first=lookups.first, last=lookups.last)
    steps, corrected = [said(question)], False
    for _ in range(MAX_ROUNDS):
        new = gemini.send(instructions, steps)
        steps += new  # returned exactly as received: they carry signatures the API needs back
        calls = [step for step in new if step["type"] == "function_call"]
        for call in calls:
            result = lookups.call(call["name"], call.get("arguments") or {})
            steps.append({"type": "function_result", "name": call["name"], "call_id": call["id"],
                          "result": [{"type": "text", "text": json.dumps(result)}]})
        if calls:
            continue
        text = " ".join(part["text"].strip() for step in new if step["type"] == "model_output"
                        for part in step.get("content", []) if part.get("type") == "text").strip()
        if not text:
            raise GeminiError("Gemini returned an empty answer")
        wrong = unsupported(text, numbers_in(lookups.results) | numbers_in([lookups.first, lookups.last]))
        if wrong and not corrected:
            corrected = True
            steps.append(said(f"These numbers are not in the lookup results: {', '.join(wrong)}. Look them up, "
                              "or answer again without them. Reply only with the answer."))
            continue
        notes = lookups.notes()
        if wrong:
            notes.insert(0, f"CHECK THIS ANSWER: these numbers are not in the data: {', '.join(wrong)}.")
        return f"{text}\n\nData limitations:\n" + "\n".join(f"- {note}" for note in notes)
    raise GeminiError("Gemini did not finish its answer")


# ------------------------------------------------------------------ command line

def read_env(path: Path) -> dict[str, str]:
    """KEY=value lines from a .env file."""
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sign, value = line.partition("=")
            if sign and not name.lstrip().startswith("#"):
                values[name.strip()] = value.strip().strip("'\"")
    return values


def connect_to_gemini() -> Gemini:
    saved = read_env(ROOT / ".env")
    key, model = (os.environ.get(name) or saved.get(name) for name in ("GEMINI_API_KEY", "GEMINI_MODEL"))
    if not key or not model:
        raise InputError("set GEMINI_API_KEY and GEMINI_MODEL in a .env file; .env.example shows how")
    return Gemini(key, model)


def ask(question: str, gemini, database: Path) -> str:
    lookups = Lookups(database)
    try:
        return answer(question, gemini, lookups)
    finally:
        lookups.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask a question about the power table.")
    parser.add_argument("question", nargs="?", help="the question, in quotes")
    parser.add_argument("--examples", action="store_true", help="answer the set questions and save them")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "power.db")
    args = parser.parse_args()
    if bool(args.question) == args.examples:
        parser.error('give one question in quotes, or --examples')
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # some Windows terminals cannot print every character
    try:
        if not args.db.exists():
            raise InputError(f"no database at {args.db}; run this first: uv run run_pipeline.py")
        gemini = connect_to_gemini()
        if args.question:
            print(f"\n{ask(args.question, gemini, args.db)}")
            return 0
        parts = ["# Example questions and answers",
                 f"Written by `uv run ask.py --examples` on {dt.date.today()} with `{gemini.model}`. "
                 "The wording changes from run to run. The limitations come from the pipeline, not the model."]
        for question in EXAMPLES:
            print(f"\n> {question}")
            reply = ask(question, gemini, args.db)
            print(reply)
            parts += [f"## {question}", reply]
        path = ROOT / "output" / "ask_examples.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text("\n\n".join(parts) + "\n", encoding="utf-8", newline="\n")
        print(f"\nSaved: {path}")
        return 0
    except InputError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except GeminiError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
