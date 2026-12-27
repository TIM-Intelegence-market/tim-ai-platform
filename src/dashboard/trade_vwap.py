"""Anchored VWAP from TIM's own trades (Binance Spot aggTrades) instead of candles.

A candle cannot say where inside its range the volume traded: 98 of 100 coins at 100 or at 110 give the same candle and
a VWAP of 100.10 or 109.80 (review of 26.12.2026). Per 5 minutes the database sums volume, price x volume and
price² x volume; from those the VWAP and its volume-weighted standard deviation follow for any anchor.

Exact or not at all: Binance numbers the aggTrades without gaps. ``since`` answers only when the trades from the anchor
on carry every number, and the first one follows the last one before the anchor. Otherwise it names the reason, and the
caller shows the candle estimate, marked as one.

Finished days are read once (one per pass, newest first, back to the oldest anchor the data reach) and kept in a
file; a day with missing numbers is read again later. The running day is read from its tail on.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
SCHEMA = "trade-vwap/1"
DEFAULT_PATH = Path("data/operational/trade_vwap.json")
BUCKET_SECONDS = 300
FINE_DAYS = 32  # days kept in 5-minute buckets (the running month for the chart line); older days as one row
TAIL_SECONDS = 600  # the running day is read again from this far before the last read on
FULL_SECONDS = 3600  # ...and in full this often while numbers are missing
RETRY_SECONDS = 12 * 3600  # a finished day with missing numbers; within the last two days every FULL_SECONDS
PART_HOURS = 4  # a finished day is read in parts of this length
MAX_LAG_SECONDS = 900  # older than this the sums do not describe "now"

SQL = """SELECT floor(extract(epoch FROM trade_time)/$4)*$4 AS bucket, sum(quantity) AS volume, sum(price*quantity) AS weighted,
sum(price*price*quantity) AS squares, count(*) AS trades, min(aggregate_trade_id) AS first, max(aggregate_trade_id) AS last,
extract(epoch FROM max(trade_time)) AS newest
FROM agg_trades WHERE symbol=$1 AND trade_time>=$2 AND trade_time<$3 GROUP BY 1 ORDER BY 1"""

Row = Sequence[float]  # [bucket epoch, volume, price x volume, price² x volume, trades, first id, last id, newest trade epoch]


def _start(day: date) -> datetime:
    return datetime.combine(day, time(), timezone.utc)


async def _read(repository: Any, symbol: str, start: datetime, end: datetime) -> list[list[float]]:
    async with repository.database.acquire() as connection:
        records = await connection.fetch(SQL, symbol, start, end, BUCKET_SECONDS)
    return [[int(r["bucket"]), float(r["volume"]), float(r["weighted"]), float(r["squares"]), int(r["trades"]), int(r["first"]), int(r["last"]),
             float(r["newest"])]
            for r in records]


def _sum(rows: Sequence[Row]) -> list[float]:
    """One row for all, dated at the last bucket (its sums are not known before): sums, lowest and highest trade number."""
    return [rows[-1][0], *(math.fsum(r[i] for r in rows) for i in (1, 2, 3)), sum(int(r[4]) for r in rows), min(int(r[5]) for r in rows),
            max(int(r[6]) for r in rows), max(r[7] for r in rows)]


def _whole(row: Row) -> bool:
    return row[4] == row[6] - row[5] + 1


def _oldest(today: date, begin: date) -> date:
    """One day before the oldest anchor the stored data (from ``begin`` on) reach: its last number proves the start.

    Days before that serve no anchor. On the Mac the data begin in July 2026: the year cannot be exact, so its days are
    not read (measured 26.12.2026: 1 s for a normal day, 12 s and the whole table for one of 4.7 million trades)."""
    anchors = [date(today.year, 1, 1), date(today.year, (today.month - 1) // 3 * 3 + 1, 1), today.replace(day=1), today - timedelta(days=today.weekday())]
    before = [anchor - timedelta(days=1) for anchor in anchors]
    return min((day for day in before if day >= begin), default=today)


def _broken(days: Mapping[str, Any], running: Mapping[str, Any] | None = None) -> set[str]:
    """Days with numbers missing inside or towards the next day, the running one included."""
    if running and running["rows"]:
        days = {**days, running["day"]: running}
    totals = {key: _sum(day["rows"]) if day["rows"] else None for key, day in days.items()}
    bad = {key for key, total in totals.items() if total is None or not _whole(total)}
    for key, total in totals.items():
        after = (date.fromisoformat(key) + timedelta(days=1)).isoformat()
        following = totals.get(after)
        if total is not None and following is not None and following[5] != total[6] + 1:
            bad |= {key, after}
    return bad


def _next_day(days: Mapping[str, Any], running: Mapping[str, Any], now: datetime, failed: Mapping[str, float], first: date) -> str | None:
    """The finished day to read in this pass: the newest one not read yet, else one with missing numbers when it is due."""
    today = now.date()
    day = today - timedelta(days=1)
    while day >= first:
        found = days.get(day.isoformat())
        if found is None and day.isoformat() not in failed:
            return day.isoformat()
        if found is not None and not found["rows"]:
            break  # the stored data begin after this day
        day -= timedelta(days=1)
    due = [key for key in _broken(days, running) if key in days and key not in failed and now.timestamp() - days[key]["read_at"]
           >= (FULL_SECONDS if (today - date.fromisoformat(key)).days <= 2 else RETRY_SECONDS)]
    return min(due, key=lambda key: days[key]["read_at"]) if due else None


def _tail(running: Mapping[str, Any], start: datetime) -> datetime:
    """Where the next read of the running day begins: whole buckets, a while before the last read ended."""
    cut = int(running["read_to"]) - TAIL_SECONDS
    return max(start, datetime.fromtimestamp(cut - cut % BUCKET_SECONDS, timezone.utc))


async def _extend(repository: Any, symbol: str, rows: Sequence[Row], since: datetime, end: datetime) -> list[Row]:
    return [r for r in rows if r[0] < since.timestamp()] + await _read(repository, symbol, since, end)


async def refresh(repository: Any, store: Mapping[str, Any] | None, symbol: str, now: datetime,
                  path: Path | None = None) -> dict[str, Any]:
    """The next store: the running day's tail and at most one finished day are read. ``store`` is not changed."""
    if not store or store.get("symbol") != symbol:
        store = _load(path, symbol)
    days, failed = dict(store.get("days") or {}), dict(store.get("failed") or {})
    today, start = now.date().isoformat(), _start(now.date())
    running, changed = dict(store.get("running") or {}), False
    if running and running["day"] != today:
        if _start(date.fromisoformat(running["day"])) + timedelta(days=1) == start and running["day"] not in days:  # midnight: only its end is new
            rows = await _extend(repository, symbol, running["rows"], _tail(running, start - timedelta(days=1)), start)
            days[running["day"]], changed = {"rows": rows, "read_at": now.timestamp()}, True
        running = {}
    since = start
    if running and (today not in _broken(days, running) or now.timestamp() - running["full_at"] < FULL_SECONDS):
        since = _tail(running, start)
    if since < now:
        running = {"day": today, "rows": await _extend(repository, symbol, running.get("rows") or [], since, now), "read_to": now.timestamp(),
                   "full_at": now.timestamp() if since == start else running["full_at"]}
    failed = {key: at for key, at in failed.items() if now.timestamp() - at < FULL_SECONDS}
    async with repository.database.acquire() as connection:
        begin = await connection.fetchval("SELECT min(trade_time) FROM agg_trades WHERE symbol=$1", symbol)
    first = _oldest(now.date(), begin.astimezone(timezone.utc).date() if begin else now.date())
    wanted = _next_day(days, running, now, failed, first)
    try:  # a day that cannot be read now must not cost the running day, nor be tried in every pass
        if wanted is not None:
            rows, opens = [], _start(date.fromisoformat(wanted))
            for part in range(0, 24, PART_HOURS):  # in parts, so a busy day still goes through the time index
                rows += await _read(repository, symbol, opens + timedelta(hours=part), opens + timedelta(hours=part + PART_HOURS))
            days[wanted], changed = {"rows": rows, "read_at": now.timestamp()}, True
        if changed:
            fine, oldest = (now.date() - timedelta(days=FINE_DAYS)).isoformat(), first.isoformat()
            days = {key: {**day, "rows": [_sum(day["rows"])]} if key < fine and len(day["rows"]) > 1 else day
                    for key, day in sorted(days.items()) if key >= oldest}
            _save(path, symbol, days)
    except Exception as error:  # noqa: BLE001 - display only, tried again after FULL_SECONDS
        log.warning("VWAP sums of %s not read or not saved: %s: %s", wanted, type(error).__name__, error)
        if wanted is not None and wanted not in days:
            failed[wanted] = now.timestamp()
    return {"schema": SCHEMA, "symbol": symbol, "days": days, "running": running, "failed": failed}


def _digest(days: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(days, separators=(",", ":")).encode()).hexdigest()


def _load(path: Path | None, symbol: str) -> dict[str, Any]:
    try:
        stored = json.loads(path.read_text(encoding="utf-8")) if path is not None and path.is_file() else {}
        if stored.get("schema") == SCHEMA and stored.get("symbol") == symbol and isinstance(stored.get("days"), dict):
            if stored.get("sha256") != _digest(stored["days"]):  # the trade numbers prove the count, not the sums
                raise ValueError("checksum")
            _broken(stored["days"])  # unreadable rows fail here, not later in every pass
            return {"days": stored["days"]}
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        log.warning("Stored VWAP sums unreadable, read again from the database")
    return {}


def _save(path: Path | None, symbol: str, days: Mapping[str, Any]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"schema": SCHEMA, "symbol": symbol, "sha256": _digest(days), "days": days}, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)


def _values(volume: float, weighted: float, squares: float) -> tuple[float, float]:
    value = weighted / volume
    return value, math.sqrt(max(squares / volume - value * value, 0.0))


def _proven(store: Mapping[str, Any] | None, anchor: datetime, now: datetime) -> tuple[list[Row], str | None]:
    """Every row from ``anchor`` (00:00 UTC of a day) on, or the reason why they are not the whole of it."""
    running = (store or {}).get("running") or {}
    if not running or running["day"] != now.date().isoformat() or now.timestamp() - running["read_to"] > MAX_LAG_SECONDS:
        return [], "Trades nicht aktuell eingelesen"
    days, rows, day = store["days"], [], anchor.date()
    before = days.get((day - timedelta(days=1)).isoformat())
    while day < now.date():
        found = days.get(day.isoformat())
        if found is None:
            return [], "Trades seit dem Anker noch nicht alle eingelesen"
        rows += found["rows"]
        day += timedelta(days=1)
    rows += running["rows"]
    if not running["rows"] or now.timestamp() - _sum(running["rows"])[7] > MAX_LAG_SECONDS:
        return [], "keine frischen Trades"
    if before is None or not before["rows"] or not rows:
        return [], "Trades reichen nicht bis vor den Anker"
    total = _sum(rows)
    if not _whole(total) or total[5] != _sum(before["rows"])[6] + 1:
        return [], "Trades seit dem Anker lückenhaft"
    return rows, None


def since(store: Mapping[str, Any] | None, anchor: datetime, now: datetime) -> tuple[dict[str, Any] | None, str | None]:
    """VWAP, sigma, number of trades and time of the newest one from ``anchor`` on, or None and the reason."""
    rows, reason = _proven(store, anchor, now)
    if reason:
        return None, reason
    total = _sum(rows)
    value, sigma = _values(*total[1:4])
    return {"value": round(value, 8), "sigma": round(sigma, 8), "trades": int(total[4]),
            "through": datetime.fromtimestamp(total[7], timezone.utc).isoformat()}, None


def curve(store: Mapping[str, Any] | None, anchor: datetime, now: datetime, step: int) -> list[tuple[int, float, float]]:
    """Running VWAP and sigma as (open time of the candle, value, sigma) for candles of ``step`` seconds.

    Below 5 minutes one point per 5 minutes, on the candle in which they end. Days kept as one row give one point."""
    rows, _reason = _proven(store, anchor, now)
    points: dict[int, tuple[float, float]] = {}
    volume = weighted = squares = 0.0
    for row in rows:
        volume, weighted, squares = volume + row[1], weighted + row[2], squares + row[3]
        last = int(row[0]) + BUCKET_SECONDS - 1
        points[last - last % step] = _values(volume, weighted, squares)
    return [(moment, value, sigma) for moment, (value, sigma) in sorted(points.items())]
