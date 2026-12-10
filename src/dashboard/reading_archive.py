"""Log of TIM's chart readings per timeframe (Uzi 07.12.2026).

Uzi 07.12.2026: "ab sofort möchte ich, dass diese TIM-Analysen auf 30m, 1h, 4h, 1d und 1w festgehalten werden;
die Domain soll auf einer extra Seite diese Protokolle verwahren, immer mit dem aktuellsten Zeitrahmen der Zeit".

After every closed candle of ``TIMEFRAMES`` (BTC) the recorder writes TIM's rule-based reading
(``chart_reading.build_reading``, the same rules as /reading) once, in English and German, built only from
closed candles, so an entry never changes afterwards. One JSON line per entry, one file per timeframe, outside
the repo. The page /analyses (login) shows the newest entry per timeframe on top and the log below.

Describes what already happened; no signal, no orders, no LLM call. A candle the server was not running for is
not filled in later: the log says when it was written (``recorded_at``) next to the candle it read.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.dashboard import chart_reading

LOG = logging.getLogger(__name__)
SCHEMA = "reading_archive/1"
SYMBOL = "BTCUSDT"
TIMEFRAMES = ("30m", "1h", "4h", "1d", "1w")
INTERVAL = {"30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}
MAX_ENTRIES = 3000     # kept per timeframe (30m: about two months; 1w: decades)
CHECK_SECONDS = 60.0   # how often the recorder looks for a newly closed candle
# Candle opens are multiples of INTERVAL counted from here; Binance weeks start on Monday (1970-01-05).
OPEN_OFFSET = {"1w": 4 * 86400}
DIR_ENV = "TIM_READING_ARCHIVE_DIR"
DEFAULT_DIR = Path.home() / "Library/Application Support/TIM/reading-archive"


def archive_dir() -> Path:
    return Path(os.environ.get(DIR_ENV) or DEFAULT_DIR)


def _path(directory: Path, tf: str) -> Path:
    if tf not in TIMEFRAMES:
        raise ValueError(f"unknown timeframe {tf!r}")
    return directory / f"btc_{tf}.jsonl"


def closed_candles(model: Mapping[str, Any], tf: str, now: datetime) -> list[dict[str, Any]]:
    """The model's candles without the one still forming (open time + interval later than ``now``)."""
    limit = now.timestamp()
    return [c for c in model.get("candles") or [] if c.get("time") is not None and c["time"] + INTERVAL[tf] <= limit]


def load(directory: Path, tf: str, limit: int | None = None) -> list[dict[str, Any]]:
    """Entries of one timeframe, newest first; broken lines are skipped."""
    try:
        lines = _path(directory, tf).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("schema") == SCHEMA:
            out.append(item)
            if limit is not None and len(out) >= limit:
                break
    return out


def make_entry(model: Mapping[str, Any], tf: str, now: datetime) -> dict[str, Any] | None:
    """One log entry from the closed candles of ``model``, or None when there are too few."""
    candles = closed_candles(model, tf, now)
    if len(candles) < 6:
        return None
    last = candles[-1]["time"]
    closed_at = datetime.fromtimestamp(last + INTERVAL[tf], timezone.utc)
    frozen = {**model, "candles": candles}
    texts = {lang: chart_reading.build_reading(frozen, closed_at, lang) for lang in chart_reading.LANGS}
    en = texts["en"]
    if not en.get("ok"):
        return None

    def price(level: Any) -> float | None:
        return round(float(level["price"]), 2) if isinstance(level, Mapping) and level.get("price") is not None else None

    return {
        "schema": SCHEMA, "symbol": model.get("symbol") or SYMBOL, "timeframe": tf, "rules": chart_reading.SCHEMA,
        "candle_time": last, "closed_at": closed_at.isoformat(), "recorded_at": now.isoformat(),
        "price": en["price"], "change_pct": en["change_pct"], "has_delta": en.get("has_delta", False), "bars": len(en["candles"]),
        "support": price(en.get("support")), "resistance": price(en.get("resistance")),
        "text": {lang: {"sentences": [{"title": s["title"], "text": s["text"], "tone": s["tone"]} for s in r["sentences"]],
                        "now": r.get("now_text", "")} for lang, r in texts.items()},
    }


class ReadingArchive:
    """Appends one entry per closed candle and timeframe; thread-safe, survives restarts (reads the last entry back)."""

    def __init__(self, directory: Path | None = None, max_entries: int = MAX_ENTRIES) -> None:
        self.directory = directory or archive_dir()
        self.max_entries = max_entries
        self.lock = threading.Lock()
        self.last: dict[str, int] = {}

    def last_time(self, tf: str) -> int | None:
        if tf not in self.last:
            newest = load(self.directory, tf, limit=1)
            if newest:
                self.last[tf] = int(newest[0]["candle_time"])
        return self.last.get(tf)

    def record(self, model: Mapping[str, Any], tf: str, now: datetime | None = None) -> dict[str, Any] | None:
        """Write the reading of the newest closed candle unless it is already in the log; returns the new entry."""
        now = now or datetime.now(timezone.utc)
        with self.lock:
            candles = closed_candles(model, tf, now)
            known = self.last_time(tf)
            if not candles or (known is not None and candles[-1]["time"] <= known):
                return None
            entry = make_entry(model, tf, now)
            if entry is None:
                return None
            path = _path(self.directory, tf)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.last[tf] = entry["candle_time"]
            self._trim(path)
            return entry

    def _trim(self, path: Path) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) <= self.max_entries + self.max_entries // 10:
            return
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines[-self.max_entries:]) + "\n", encoding="utf-8")
        tmp.replace(path)


class ReadingRecorder:
    """Daemon thread: every ``CHECK_SECONDS`` builds each timeframe's chart and records a newly closed candle."""

    def __init__(self, build_model: Callable[[str], Mapping[str, Any]], archive: ReadingArchive | None = None,
                 every: float = CHECK_SECONDS) -> None:
        self.build_model, self.archive, self.every = build_model, archive or ReadingArchive(), every
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="tim-reading-archive", daemon=True)

    def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        written = []
        for tf in TIMEFRAMES:
            if self.up_to_date(tf, now or datetime.now(timezone.utc)):
                continue  # Uzi's Mac 10.12.2026: rebuilding five charts every minute was the service's biggest CPU cost
            try:
                entry = self.archive.record(self.build_model(tf), tf, now)
            except Exception:  # noqa: BLE001 - one bad timeframe must not stop the others or the thread
                LOG.exception("reading archive %s failed", tf)
                continue
            if entry:
                written.append(entry)
        return written

    def up_to_date(self, tf: str, now: datetime) -> bool:
        """True when the log already holds the newest candle of ``tf`` that can have closed by ``now``: no chart build."""
        known = self.archive.last_time(tf)
        if known is None:
            return False
        step, offset = INTERVAL[tf], OPEN_OFFSET.get(tf, 0)
        last_closed_open = (int(now.timestamp()) - offset) // step * step + offset - step
        return known >= last_closed_open

    def run(self) -> None:
        while not self.stop_event.is_set():
            self.tick()
            self.stop_event.wait(self.every)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
