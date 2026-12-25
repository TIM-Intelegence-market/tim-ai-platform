"""Hourly market context row ("Marktlage") written next to the raw data, from files only (no new exchange traffic).

One row per UTC hour in ``<root>/lage/YYYY-MM-DD.jsonl``: time, session, day range and position in it, funding, open
interest, Coinbase premium, DVOL, and gamma (flip, walls, regime) from the latest options snapshot of the day.
Day range and position come from the spot rows recorded today, so they cover only the time since the context recorder
started (``range_rows`` says how many rows); nothing is filled in for earlier hours. A missing input is ``null`` with a
reason in ``gaps``, never a guess.

    python -m src.research_lab.kontext lage --root ~/Documents/TIM/marktdaten/kontext [--options-dir DIR]
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.options_gamma import recorder as options_recorder
from src.options_gamma.snapshot import build_gamma_snapshot
from src.research_lab.kontext import quellen

VERSION = "1.0.1"
MAX_GAMMA_AGE = timedelta(hours=2)


def session(hour_utc: int) -> str:
    if hour_utc < 8:
        return "ASIA"
    if hour_utc < 13:
        return "EUROPE"
    if hour_utc < 21:
        return "US"
    return "LATE"


def _num(value: Any, positive: bool = False) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or abs(number) == float("inf") or (positive and number <= 0):
        return None
    return number


def _latest(rows: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    ok = [r for r in rows if r.get("source") == name and r.get("ok")]
    return ok[-1]["data"] if ok else None


def _bybit(data: Any) -> dict[str, Any]:
    try:
        item = data["result"]["list"][0]
    except (TypeError, KeyError, IndexError):
        return {}
    if not isinstance(item, dict):
        return {}
    return {"funding": _num(item.get("fundingRate")), "oi_usd": _num(item.get("openInterestValue"), True),
            "index": _num(item.get("indexPrice"), True)}


def _okx_oi(data: Any) -> float | None:
    try:
        return _num(data["data"][0]["oiUsd"], True)
    except (TypeError, KeyError, IndexError):
        return None


def _dvol(data: Any) -> float | None:
    try:
        return _num(data["result"]["data"][-1][4], True)
    except (TypeError, KeyError, IndexError):
        return None


def _gamma(snapshot: dict[str, Any] | None, now: datetime) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    taken = datetime.fromisoformat(str(snapshot["as_of"]))
    if taken > now:
        raise ValueError("options snapshot from after the evaluation time")  # it could not be known yet
    built = build_gamma_snapshot(snapshot["rows"], float(snapshot["index_price"]), taken)  # computed for its own moment
    overall = built["all_expiries"]
    stamps = [row.get("creation_timestamp") for row in snapshot["rows"] if isinstance(row, dict)]
    numbers = [s for s in stamps if isinstance(s, (int, float)) and not isinstance(s, bool) and s > 0]
    if numbers and max(numbers) / 1000 > taken.timestamp():
        raise ValueError("options rows with a source time after their receipt")  # times that cannot be trusted
    # the age of the data, not of its receipt (as the dashboard judges it); rows without a source time leave the receipt
    data_as_of = datetime.fromtimestamp(min(numbers) / 1000, timezone.utc).isoformat() if numbers and len(numbers) == len(stamps) else snapshot["as_of"]
    return {"as_of": snapshot["as_of"], "data_as_of": data_as_of, "flip": overall["gamma_flip"], "price_vs_flip": overall["price_vs_flip"],
            "regime": overall["regime"], "call_wall": overall["call_wall"], "put_wall": overall["put_wall"],
            "main_expiry": built["main_expiry"]["expiry"]}


def _known(rows: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Rows received up to ``now``; a later (or untimed) row could not be known at the evaluated time."""
    limit = now.timestamp() * 1000
    return [r for r in rows if isinstance(r.get("recv_ms"), (int, float)) and not isinstance(r.get("recv_ms"), bool)
            and r["recv_ms"] <= limit]


def build_row(now: datetime, rows_today: list[dict[str, Any]], options_snapshot: dict[str, Any] | None) -> dict[str, Any]:
    gaps: list[str] = []
    rows_today = _known(rows_today, now)
    coinbase = _latest(rows_today, "coinbase_ticker")
    price = _num((coinbase or {}).get("price") if isinstance(coinbase, dict) else None, True)
    prices = [p for p in (_num((r.get("data") or {}).get("price") if isinstance(r.get("data"), dict) else None, True)
                          for r in rows_today
                          if r.get("source") == "coinbase_ticker" and r.get("ok")) if p]
    bybit = _bybit(_latest(rows_today, "bybit_ticker"))
    okx_funding = None
    try:
        okx_funding = _num(_latest(rows_today, "okx_funding")["data"][0]["fundingRate"])
    except (TypeError, KeyError, IndexError):
        pass
    premium = None
    if price and bybit.get("index"):
        premium = round((price / bybit["index"] - 1) * 100, 4)
    gamma = None
    try:
        gamma = _gamma(options_snapshot, now)
    except (ValueError, KeyError, TypeError) as exc:
        gaps.append(f"gamma: {type(exc).__name__} {exc}")
    if gamma is not None:
        age = now - datetime.fromisoformat(gamma["data_as_of"])
        if age > MAX_GAMMA_AGE:
            gaps.append(f"gamma: stale ({int(age.total_seconds() // 60)} min old), dropped")
            gamma = None
    row = {
        "version": VERSION, "hour_utc": now.replace(minute=0, second=0, microsecond=0).isoformat(),
        "session": session(now.hour), "price": price,
        "day_high": max(prices) if prices else None, "day_low": min(prices) if prices else None,
        "range_pos": None, "range_rows": len(prices),
        "funding_bybit": bybit.get("funding"), "funding_okx": okx_funding,
        "oi_usd_bybit": bybit.get("oi_usd"), "oi_usd_okx": _okx_oi(_latest(rows_today, "okx_oi")),
        "coinbase_premium_pct": premium, "dvol": _dvol(_latest(rows_today, "deribit_dvol")), "gamma": gamma,
    }
    if prices and max(prices) > min(prices) and price:
        row["range_pos"] = round((price - min(prices)) / (max(prices) - min(prices)), 3)
    for key in ("price", "funding_bybit", "funding_okx", "oi_usd_bybit", "oi_usd_okx", "dvol", "gamma"):
        if row[key] is None:
            gaps.append(f"{key}: no input")
    row["gaps"] = gaps
    return row


def run_once(root: Path, options_dir: Path | None = None, now: datetime | None = None) -> Path:
    now = now or datetime.now(timezone.utc)
    rows_today = quellen.read_day(root, int(now.timestamp() * 1000))
    snapshot = None
    path = (options_dir or options_recorder.default_dir()) / f"btc_options_{now.strftime('%Y-%m-%d')}.jsonl.gz"
    if path.exists():
        snaps = options_recorder.read(path)
        snapshot = snaps[-1] if snaps else None
    row = build_row(now, rows_today, snapshot)
    out = root / "lage" / f"{now.strftime('%Y-%m-%d')}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
    return out
