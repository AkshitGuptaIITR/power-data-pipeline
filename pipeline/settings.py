"""Reads config.yaml and states.yaml, and checks what the user asked for."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAX_DAYS = 31  # keeps requests to the public sites small


class InputError(Exception):
    """A setting or option the user needs to fix."""


@dataclass(frozen=True)
class State:
    name: str
    code: str
    region: str


@dataclass(frozen=True)
class Source:
    name: str
    priority: int
    regions: tuple[str, ...]  # empty means every region

    def covers(self, state: State) -> bool:
        return not self.regions or state.region in self.regions


def name_key(text) -> str:
    """'J&K(UT) & Ladakh(UT)' and 'J&K(UT)&\\nLadakh(UT)' give the same key."""
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


class StateList:
    """Finds a state from any spelling used in the reports."""

    def __init__(self, path: Path):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.states, self._by_key = [], {}
        for name, info in data["states"].items():
            state = State(name, info["code"], info["region"])
            self.states.append(state)
            for spelling in [name, *info.get("also", [])]:
                self._by_key[name_key(spelling)] = state
        self._not_states = [name_key(name) for name in data["not_states"]]

    def find(self, text) -> State | None:
        return self._by_key.get(name_key(text))

    def is_not_a_state(self, text) -> bool:
        return any(part in name_key(text) for part in self._not_states)


@dataclass(frozen=True)
class Settings:
    dates: list[dt.date]
    states: list[State]
    sources: list[Source]
    tolerance_supplied: float
    tolerance_shortfall: float
    state_list: StateList

    def sources_for(self, state: State) -> list[Source]:
        """Sources that cover this state, best first."""
        return sorted((s for s in self.sources if s.covers(state)), key=lambda s: (s.priority, s.name))

    def sources_needed(self) -> list[Source]:
        """Sources that cover at least one of the chosen states."""
        needed = {source for state in self.states for source in self.sources_for(state)}
        return sorted(needed, key=lambda s: (s.priority, s.name))


def read_date(value, name: str) -> dt.date:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise InputError(f"{name} must look like 2026-12-16, not '{value}'") from None


def load_settings(start=None, end=None, states=None, config_path: Path | None = None) -> Settings:
    """Options given on the command line replace the values in config.yaml for one run."""
    path = Path(config_path or ROOT / "config.yaml")
    if not path.is_file():
        raise InputError(f"settings file not found: {path}")
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    first = read_date(start or config.get("start_date"), "start date")
    last = read_date(end or config.get("end_date"), "end date")
    if last < first:
        raise InputError(f"end date {last} is before start date {first}")
    days = (last - first).days + 1
    if days > MAX_DAYS:
        raise InputError(f"{days} days requested; the limit is {MAX_DAYS} per run")

    state_list = StateList(ROOT / "states.yaml")
    regions = {state.region for state in state_list.states}
    sources = []
    for name, info in (config.get("sources") or {}).items():
        covered = info["regions"]
        covered = () if covered == "all" else tuple(covered)
        if set(covered) - regions:
            raise InputError(f"{name}: unknown region {', '.join(sorted(set(covered) - regions))}")
        sources.append(Source(name, int(info["priority"]), covered))

    asked = states.split(",") if isinstance(states, str) else states or config.get("states") or []
    asked = [text.strip() for text in asked if text.strip()]
    unknown = [text for text in asked if not state_list.find(text)]
    if unknown or not asked:
        problem = f"unknown state: {', '.join(unknown)}" if unknown else "no states given"
        names = ", ".join(sorted(state.name for state in state_list.states))
        raise InputError(f"{problem}\nValid states: {names}")

    settings = Settings(
        dates=[first + dt.timedelta(days=i) for i in range(days)],
        states=list(dict.fromkeys(state_list.find(text) for text in asked)),
        sources=sources,
        tolerance_supplied=float(config["tolerance"]["supplied"]),
        tolerance_shortfall=float(config["tolerance"]["shortfall"]),
        state_list=state_list,
    )
    for state in settings.states:
        if not settings.sources_for(state):
            raise InputError(f"no source in config.yaml covers {state.name}")
    return settings
