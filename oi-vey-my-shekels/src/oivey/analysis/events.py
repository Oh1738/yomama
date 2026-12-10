"""World events from data/events.yaml (curated, every line has a source link).

Hard rule 4: an event that lines up with a price move "happened at the same time". This
module never says an event caused anything.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from oivey.config import PROJECT_ROOT
from oivey.data.store import Store

DEFAULT_EVENTS_FILE = PROJECT_ROOT / "data" / "events.yaml"
Region = Literal["global", "US", "IL"]


class CrisisWindow(BaseModel):
    name: str = Field(min_length=2)
    start: dt.date = Field(description="last normal day before the fall")
    end: dt.date = Field(description="last day to look for the bottom")
    note: str | None = None

    @model_validator(mode="after")
    def _order(self) -> CrisisWindow:
        if self.end <= self.start:
            raise ValueError(f"crisis window end {self.end} must be after start {self.start}")
        return self


class WorldEvent(BaseModel):
    date: dt.date
    title: str
    category: str
    region: Region
    source: str = Field(min_length=8)
    crisis: CrisisWindow | None = None

    def applies_to(self, region: str) -> bool:
        return self.region == "global" or self.region == region


class EventsFileError(ValueError):
    pass


def events_file() -> Path:
    override = os.getenv("OIVEY_EVENTS_FILE", "").strip()
    return Path(override) if override else DEFAULT_EVENTS_FILE


_cache: dict[str, tuple[float, list[WorldEvent]]] = {}


def load_world_events(path: Path | None = None) -> list[WorldEvent]:
    """Parsed + validated, sorted by date. Re-read only when the file changes."""
    path = Path(path or events_file())
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        raise EventsFileError(f"Events file not found: {path}. It ships with the repo (data/events.yaml).") from exc
    hit = _cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        events = [WorldEvent.model_validate(e) for e in raw.get("events", [])]
    except (yaml.YAMLError, ValueError, TypeError, AttributeError) as exc:
        raise EventsFileError(f"{path} has a mistake: {exc}") from exc
    events.sort(key=lambda e: e.date)
    _cache[str(path)] = (mtime, events)
    return events


def region_of(ticker: str) -> str:
    """Which events matter: Israeli ones for TASE stocks, US ones for the rest (+ global)."""
    return "IL" if ticker.upper().endswith(".TA") else "US"


def world_events_for(ticker: str, path: Path | None = None) -> list[WorldEvent]:
    region = region_of(ticker)
    return [e for e in load_world_events(path) if e.applies_to(region)]


def crises_for(ticker: str, path: Path | None = None) -> list[WorldEvent]:
    return [e for e in world_events_for(ticker, path) if e.crisis is not None]


def sync_world_events(store: Store, path: Path | None = None, now: dt.datetime | None = None) -> bool:
    """Mirror the YAML into the events table (scope='world'). Only writes when the file changed."""
    events = load_world_events(path)
    digest = hashlib.sha1(
        "\n".join(f"{e.date}|{e.title}|{e.category}|{e.region}|{e.source}" for e in events).encode()
    ).hexdigest()[:16]
    key = f"world_events:{digest}"
    if store.has_mark(key):
        return False
    store.replace_world_events((e.date, e.title, e.category, f"{e.source} (region {e.region})") for e in events)
    store.conn.execute("DELETE FROM watcher_marks WHERE key LIKE 'world_events:%'")
    store.set_mark(key, now or dt.datetime.now(dt.timezone.utc))
    return True
