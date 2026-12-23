"""Turns a snapshot of the Rust core into the ``orderflow-lage`` state of TIM.

Rust delivers the sums; tempo, wave, level judgement, perp delta and text are the unchanged functions of
``src/orderflow/live_state.py``. Prototype: only the tests use it (docs/RUST_ENGINE.md).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any

from src.orderflow import live_state as ls

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class RustLage:
    def __init__(self, symbol: str, tick: float) -> None:
        self.symbol, self.tick = symbol, float(tick)
        self._python = ls.LiveOrderflowTracker(symbol, tick)  # never fed with trades: only its perp history is used

    def state(self, rust: Mapping[str, Any], levels: Sequence[Mapping[str, Any]] = (),
              perp_store: Mapping[str, Any] | None = None, day_profile: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if rust["schema"] != "engine-state/3":
            raise ValueError(f"unknown schema {rust['schema']!r}")
        now = EPOCH + timedelta(milliseconds=rust["as_of_ms"])
        moment, price = now.timestamp(), rust["price"]
        windows = {name: {
            **{k: w[k] for k in ("trades", "volume", "delta", "buy_share", "unknown_volume", "unknown_trades", "high", "low")},
            "side_evidence": {"schema": ls.SIDE_SCHEMA, "known": w["known_text"], "unknown": w["unknown_text"]},
            "range": 0.0 if w["high"] is None else ls._round(w["high"] - w["low"], 2)} for name, w in rust["windows"].items()}
        baseline = [m["volume"] for m in rust["minutes"][:ls.BASELINE_MINUTES] if m["volume"] > 0]
        last_three = rust["minutes"][-3:]
        tempo = last_three[-1]["volume"] / median(baseline) if baseline else None
        own = rust["day"]
        at = own and (0.0, own["start_ms"] / 1000, own["cvd"], own["unknown_volume"], own["high"], own["low"])
        day = ls._day_values(self._python, day_profile, at, moment)
        own_levels = list(levels)
        if day["high"] is not None:
            own_levels += [{"name": "Tages-Hoch", "price": day["high"]}, {"name": "Tages-Tief", "price": day["low"]}]
        # Three stand-in trades per price level carry its sums and both extremes, which is all ``_levels`` looks at.
        trades = [x for v in rust["levels"] for x in (
            (0.0, v["low"], v["sell"], ls.SELL), (0.0, v["high"], v["buy"], ls.BUY), (0.0, v["high"], v["unknown"], ls.UNKNOWN))]
        last = None if rust["last_trade_ms"] is None else EPOCH + timedelta(milliseconds=rust["last_trade_ms"])
        state = {
            "schema": ls.SCHEMA_VERSION, "symbol": self.symbol, "as_of": now.isoformat(), "price": price,
            "last_trade_at": last.isoformat() if last else None, "stale": last is None or moment - last.timestamp() > 120,
            "future_trades": rust["reader"]["not_yet_visible"], "late_dropped": rust["counts"]["late"], "unavailable_dropped": 0,
            "held_back": {"trades": rust["reader"]["held_back"], "max_seconds": ls._round(rust["reader"]["held_back_max_ms"] / 1000, 3)},
            "windows": windows, "tempo": ls._round(tempo, 2) if tempo is not None else None, "day": day,
            "wave": ls._wave(windows, last_three, tempo),
            "levels": ls._levels(trades, own_levels, price, self.tick) if price else [],
            "perp": self._python._perp(perp_store, now), "thresholds": ls.THRESHOLDS,
        }
        state["text"] = ls.describe(state)
        state["snapshot_hash"] = ls.snapshot_hash(state)
        # Python has no such field and its hash does not cover it: the same values can rest on an incomplete stream.
        state["quality"] = {
            "status": rust["status"], "windows": {name: w["complete"] for name, w in rust["windows"].items()},
            "minutes": [m["complete"] for m in rust["minutes"]], "day": None if own is None else own["complete"],
            "missing_ids": rust["counts"]["missing_ids"]}
        return state
