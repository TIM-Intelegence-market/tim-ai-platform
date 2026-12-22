"""Per-trade ingestion latency, measured on the same events end to end (22.12.2026).

``ingest_timestamp - trade_time`` alone does not show where a trade waited. Each stored bundle reports the exchange
time and the receive time of every trade plus the bundle's own stages (start, connection, lock, commit). Once a minute
one line goes to ``data/operational/ingest_latency.jsonl``: percentiles over the trades themselves, never a sum of
independently computed percentiles. Wall clock for the comparison with the exchange, monotonic clock for durations.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path("data/operational/ingest_latency.jsonl")
STAGES = ("exchange_to_receive", "receive_to_start", "start_to_connection", "connection_to_lock", "lock_to_commit",
          "exchange_to_commit")


def _quantiles(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)
    at = lambda q: round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 4)  # noqa: E731
    return {"p50": at(0.5), "p95": at(0.95), "p99": at(0.99), "max": round(ordered[-1], 4)}


class LatencyLog:
    def __init__(self, path: Path | None = DEFAULT_PATH) -> None:
        self.path = path
        self._minute: int | None = None
        self._reset()

    def _reset(self) -> None:
        self._values: dict[str, list[float]] = {name: [] for name in STAGES}
        self._bundles = self._fallback = self._late = 0

    def add(self, event_times: list[float], received: list[float], timing: dict[str, float], *, single_path: bool = False) -> None:
        """One committed bundle. ``event_times``/``received`` are wall seconds per trade, ``timing`` monotonic stamps
        (``start``, ``connection``, ``locked``, ``committed``) plus ``committed_wall``."""
        minute = int(timing["committed_wall"] // 60)
        if self._minute is not None and minute != self._minute:
            self.flush()
        self._minute = minute
        self._bundles += 1
        self._fallback += int(single_path)
        done = timing["committed_wall"]
        took = timing["committed"] - timing["start"]
        for event, recv in zip(event_times, received):
            self._values["exchange_to_receive"].append(recv - event)
            self._values["receive_to_start"].append(max(0.0, done - took - recv))
            self._values["exchange_to_commit"].append(done - event)
            self._late += int(done - event > 2.0)
        for name, first, last in (("start_to_connection", "start", "connection"), ("connection_to_lock", "connection", "locked"),
                                  ("lock_to_commit", "locked", "committed")):
            if first in timing and last in timing:
                self._values[name].append(timing[last] - timing[first])

    def snapshot(self) -> dict[str, Any]:
        trades = len(self._values["exchange_to_commit"])
        return {"minute": self._minute * 60 if self._minute is not None else None, "trades": trades, "bundles": self._bundles,
                "single_path_bundles": self._fallback, "over_2s": self._late,
                **{name: _quantiles(values) for name, values in self._values.items()}}

    def flush(self) -> dict[str, Any] | None:
        if not self._bundles:
            return None
        line = self.snapshot()
        self._reset()
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(line, sort_keys=True) + "\n")
            except OSError:
                pass  # the measurement must never stop the ingestion
        return line


def stamp(timing: dict[str, float] | None, name: str) -> None:
    if timing is not None:
        timing[name] = time.monotonic()
