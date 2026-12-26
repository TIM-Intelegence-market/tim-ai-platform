"""Per-trade ingestion latency, measured on the same events end to end (22.12.2026).

``ingest_timestamp - trade_time`` alone does not show where a trade waited. Each stored bundle reports the exchange
time and the receive time of every trade plus the bundle's own stages (start, connection, lock, commit). Once a minute
one line goes to ``data/operational/ingest_latency.jsonl``: percentiles over the trades themselves, never a sum of
independently computed percentiles. Wall clock for the comparison with the exchange, monotonic clock for durations.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)
DEFAULT_PATH = Path("data/operational/ingest_latency.jsonl")
MAX_NO_DATA_SECONDS = 86_400  # a clock that jumped further would write lines without end
STAGES = ("exchange_to_receive", "receive_to_start", "start_to_connection", "connection_to_lock", "lock_to_commit",
          "exchange_to_commit")


def _quantiles(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)
    at = lambda q: round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 4)  # noqa: E731
    return {"p50": at(0.5), "p95": at(0.95), "p99": at(0.99), "max": round(ordered[-1], 4)}


class LatencyLog:
    def __init__(self, path: Path | None = DEFAULT_PATH, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock  # wall seconds, for trades that reach no commit
        self._minute: int | None = None
        self._written: int | None = None  # minute of the newest line, epoch seconds
        self._reset()

    def _reset(self) -> None:
        self._values: dict[str, list[float]] = {name: [] for name in STAGES}
        self._bundles = self._fallback = self._late = self._failed = self._duplicates = 0

    def add(self, event_times: list[float], received: list[tuple[float, float]], timing: dict[str, float], *,
            single_path: bool = False) -> None:
        """One committed bundle. ``event_times`` are wall seconds per trade, ``received`` (wall, monotonic) per trade,
        ``timing`` monotonic stamps (``start``, ``connection``, ``locked``, ``committed``) plus ``committed_wall``.

        Every value is per trade, so a bundle of 200 weighs 200 times a bundle of one. Durations inside the Mac use
        the monotonic clock; only the two comparisons with the exchange time need the wall clock."""
        self._at(timing["committed_wall"])
        self._bundles += 1
        self._fallback += int(single_path)
        done = timing["committed_wall"]
        for event, (wall, mono) in zip(event_times, received):
            self._values["exchange_to_receive"].append(wall - event)
            self._values["receive_to_start"].append(timing["start"] - mono)
            self._values["exchange_to_commit"].append(done - event)
            self._late += int(done - event > 2.0)
        for name, first, last in (("start_to_connection", "start", "connection"), ("connection_to_lock", "connection", "locked"),
                                  ("lock_to_commit", "locked", "committed")):
            if first in timing and last in timing:
                self._values[name].extend([timing[last] - timing[first]] * len(event_times))

    def _at(self, wall: float) -> None:
        minute = int(wall // 60)
        if self._minute is not None and minute != self._minute:
            self.flush()
        self._minute = minute

    def failed(self, trades: int) -> None:
        """Trades whose storage raised: they are missing from the percentiles and must not vanish from the count."""
        self._at(self.clock())
        self._failed += trades

    def duplicate(self, trades: int) -> None:
        """Trades that were stored before (redelivery): no new latency, but counted."""
        self._at(self.clock())
        self._duplicates += trades

    def snapshot(self) -> dict[str, Any]:
        trades = len(self._values["exchange_to_commit"])
        return {"minute": self._minute * 60 if self._minute is not None else None, "trades": trades, "bundles": self._bundles,
                "single_path_bundles": self._fallback, "over_2s": self._late, "failed_trades": self._failed,
                "duplicate_trades": self._duplicates,
                **{name: _quantiles(values) for name, values in self._values.items()}}

    def flush(self) -> dict[str, Any] | None:
        if not self._bundles and not self._failed and not self._duplicates:
            return None
        line = self.snapshot()
        self._reset()
        self.write(line)
        return line

    def write(self, line: dict[str, Any]) -> None:
        """One line of a minute into the file: this log's own, or the one the Rust receiver measured (rust_receiver.py).

        A minute in which nothing was stored gets a line of its own (``no_data``) once the next one is written: an outage
        must not vanish from the record. A restart of TIM starts anew, so the minutes it was down are not in the file."""
        if self._written is not None and line["minute"] - self._written <= MAX_NO_DATA_SECONDS:
            for minute in range(self._written + 60, line["minute"], 60):
                self._append({"minute": minute, "trades": 0, "no_data": True, **({"writer": line["writer"]} if "writer" in line else {})})
        self._written = line["minute"] if self._written is None else max(self._written, line["minute"])
        self._append(line)

    def _append(self, line: dict[str, Any]) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(line, sort_keys=True) + "\n")
            except OSError as error:  # the measurement must never stop the ingestion, but a lost minute is said
                log.warning("ingest latency line for minute %s not written: %s", line["minute"], error)


def stamp(timing: dict[str, float] | None, name: str) -> None:
    if timing is not None:
        timing[name] = time.monotonic()
