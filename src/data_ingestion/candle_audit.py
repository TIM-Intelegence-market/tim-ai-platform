"""Compare stored Spot candles with the raw trades day by day and repair them.

A minute whose last trades arrive after its candle closed keeps a wrong candle, and a
5m..1d candle that was skipped once is never written later: the live path only moves
forward. This tool looks back over finished UTC days.

- A 1m candle is judged only when the trade IDs prove the minute complete: no hole
  inside it and none to either neighbour minute. Anything else counts as ``unproven``.
- 5m, 15m, 1h, 4h and 1d are built only from complete minutes, never approximated.
- A candle that already counts more trades than its source is reported, not replaced.
- Dry run by default. ``--apply`` writes one transaction per day and first stores every
  replaced row in a receipt, so the change can be taken back. A ``.json.pending`` receipt
  means the run broke off around the commit: compare it with the database, never delete it
  unread.
- A 5m..1d candle that contains an unproven or conflicting minute is not compared at all;
  the report does not list it.

The runtime keeps the last 500 candles per timeframe in memory and compares them with the
database. Restart it after ``--apply`` on days inside that window.

    python -m src.data_ingestion.candle_audit --from 2026-09-20 --to 2026-12-22 [--apply]

``--to`` is exclusive.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from math import fsum, isclose
from pathlib import Path
from typing import Any

from src.data_ingestion.aggregator import timeframe_seconds
from src.data_ingestion.parent_repair import PARENTS, lock_symbol, validate, write
from src.models.market_data import Candle

MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
RECEIPTS = Path("data/candle_audit")
_MINUTES_SQL = """
SELECT date_trunc('minute', trade_time) AS open_time,
       (array_agg(price ORDER BY trade_time, aggregate_trade_id))[1] AS open,
       max(price) AS high, min(price) AS low,
       (array_agg(price ORDER BY trade_time DESC, aggregate_trade_id DESC))[1] AS close,
       sum(quantity) AS volume, count(*)::int AS trade_count,
       min(aggregate_trade_id) AS first_id, max(aggregate_trade_id) AS last_id
FROM agg_trades WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3
GROUP BY 1 ORDER BY 1"""


def proven_minutes(symbol: str, rows: list[Any], start: datetime, end: datetime) -> dict[datetime, Candle]:
    """Minutes in [start, end) whose trade IDs leave no hole inside or towards a neighbour minute."""
    by_time = {row["open_time"]: row for row in rows}
    result = {}
    for at, row in by_time.items():
        before, after = by_time.get(at - MINUTE), by_time.get(at + MINUTE)
        if not start <= at < end or before is None or after is None:
            continue
        if (row["last_id"] - row["first_id"] + 1 != row["trade_count"]
                or before["last_id"] + 1 != row["first_id"] or row["last_id"] + 1 != after["first_id"]):
            continue
        candle = Candle(symbol, "1m", at, at + MINUTE, row["open"], row["high"], row["low"],
                        row["close"], row["volume"], row["trade_count"], True)
        validate(candle)
        result[at] = candle
    return result


def build_parents(minutes: dict[datetime, Candle], day: datetime) -> list[Candle]:
    result = []
    for timeframe in PARENTS:
        span = timedelta(seconds=timeframe_seconds(timeframe))
        for index in range(DAY // span):
            start = day + index * span
            bars = [minutes.get(start + step * MINUTE) for step in range(span // MINUTE)]
            if any(bar is None for bar in bars):
                continue
            result.append(Candle(bars[0].symbol, timeframe, start, start + span, bars[0].open,
                                 max(bar.high for bar in bars), min(bar.low for bar in bars), bars[-1].close,
                                 fsum(bar.volume for bar in bars), sum(bar.trade_count for bar in bars), True))
    return result


def same(old: Candle, new: Candle) -> bool:
    return (old.closed and old.close_time == new.close_time and old.trade_count == new.trade_count
            and (old.open, old.high, old.low, old.close) == (new.open, new.high, new.low, new.close)
            and isclose(old.volume, new.volume, rel_tol=1e-9, abs_tol=1e-9))


async def audit_day(connection: Any, symbol: str, day: datetime, *, apply: bool, receipts: Path = RECEIPTS) -> dict[str, Any]:
    if day + DAY > datetime.now(timezone.utc) - timedelta(minutes=10):
        raise ValueError("only finished UTC days can be audited")
    if day.utcoffset() != timedelta(0) or day != day.replace(hour=0, minute=0, second=0, microsecond=0):
        raise ValueError("a day starts at midnight UTC")
    rows: list[Any] = []
    edge, end = day - MINUTE, day + DAY + MINUTE
    while edge < end:  # hourly chunks keep each statement short next to the live writer
        rows += await connection.fetch(_MINUTES_SQL, symbol, edge, min(edge + timedelta(hours=1), end))
        edge += timedelta(hours=1)
    proven = proven_minutes(symbol, rows, day, day + DAY)
    receipt = None
    async with connection.transaction():
        if apply:
            await lock_symbol(connection, symbol)
        stored = {(row["timeframe"], row["open_time"]): Candle(**dict(row)) for row in await connection.fetch(
            "SELECT * FROM candles WHERE symbol=$1 AND open_time >= $2 AND open_time < $3" + (" FOR UPDATE" if apply else ""),
            symbol, day, day + DAY)}
        report: dict[str, Any] = {"day": day.date().isoformat(), "unproven_minutes": DAY // MINUTE - len(proven),
                                  "missing": {}, "wrong": {}, "conflicts": []}
        changes, replaced = [], []
        # Parents may use only minutes that are proven and will be stored like that, so a wrong minute never spreads
        # upwards and a kept (conflicting) minute never disagrees with a parent built here.
        usable = {at: candle for at, candle in proven.items()
                  if (old := stored.get(("1m", at))) is None or old.trade_count <= candle.trade_count}
        for candle in [*proven.values(), *build_parents(usable, day)]:
            old = stored.get((candle.timeframe, candle.open_time))
            if old is not None and same(old, candle):
                continue
            if old is not None and old.trade_count > candle.trade_count:
                report["conflicts"].append([candle.timeframe, candle.open_time.isoformat()])
                continue
            kind = report["missing" if old is None else "wrong"]
            kind[candle.timeframe] = kind.get(candle.timeframe, 0) + 1
            changes.append(candle)
            if old is not None:
                replaced.append(old)
        if apply and changes:
            receipts.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            receipt = receipts / f"{symbol}_{report['day']}_{stamp}.json.pending"
            receipt.write_text(json.dumps({
                "symbol": symbol, "replaced": [asdict(candle) for candle in replaced],
                "inserted": [[candle.timeframe, candle.open_time] for candle in changes
                             if (candle.timeframe, candle.open_time) not in stored],
            }, default=str))
            for candle in changes:
                await write(connection, candle)
    if receipt is not None:
        receipt.rename(receipt.with_suffix(""))  # only a committed day leaves a valid receipt
    report["applied"] = len(changes) if apply else 0
    return report


async def run(symbol: str, first: date, end: date, *, apply: bool) -> int:
    from config.settings import settings
    from src.database.connection import Database

    database = Database(settings.database_url, min_size=1, max_size=1)
    await database.connect()
    try:
        async with database.acquire() as connection:
            while first < end:
                day = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
                print(json.dumps(await audit_day(connection, symbol, day, apply=apply)), flush=True)
                first += DAY
    finally:
        await database.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--from", dest="first", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    return asyncio.run(run(args.symbol, args.first, args.end, apply=args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
