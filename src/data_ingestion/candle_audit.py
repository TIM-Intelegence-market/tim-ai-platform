"""Compare stored Spot candles with the raw trades day by day and repair them.

A minute whose last trades arrive after its candle closed keeps a wrong candle, and a
5m..1d candle that was skipped once is never written later: the live path only moves
forward. This tool looks back over finished UTC days.

- A 1m candle is judged only when the trade IDs prove the minute complete: no hole
  inside it and none to either neighbour minute. Anything else counts as ``unproven``.
- 5m, 15m, 1h, 4h and 1d are built only from complete minutes, never approximated.
- A candle that already counts more trades than its source is reported, not replaced.
- Dry run by default. ``--apply`` writes one transaction per day and first forces a receipt
  with every old and new row onto the disk; without it the day is not changed. A
  ``.json.failed`` receipt belongs to a day that was not changed. ``.json.pending`` means the
  process died around the commit: compare it with the database, never delete it unread, and
  rename it to ``.failed`` if the day was not written.
- ``--undo RECEIPT`` takes one day back: old rows return, rows that did not exist go away.
  It refuses if any of these candles changed since, and while a newer receipt of the day
  stands. A receipt taken back is renamed to ``.undone``.
- A 5m..1d candle that contains an unproven or conflicting minute is not compared at all;
  the report does not list it.

The runtime keeps the last 500 candles per timeframe in memory and compares them with the
database. Restart it after ``--apply`` on days inside that window.

    python -m src.data_ingestion.candle_audit --from 2026-09-20 --to 2026-12-22 [--apply]
    python -m src.data_ingestion.candle_audit --days 3 --apply --restart com.tim.runtime
    python -m src.data_ingestion.candle_audit --undo data/candle_audit/BTCUSDT_….json

``--to`` is exclusive. ``--days N`` means the last N finished UTC days (nightly job).
``--restart LABEL`` restarts that launchd service, only if a candle was written.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import time
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from math import fsum, isclose
from pathlib import Path
from typing import Any

try:
    from fcntl import F_FULLFSYNC, fcntl  # macOS: plain fsync may leave data in the drive cache
except ImportError:
    F_FULLFSYNC = None

from src.data_ingestion.aggregator import timeframe_seconds
from src.data_ingestion.parent_repair import PARENTS, WRITE, lock_symbol, validate, write
from src.models.market_data import Candle

MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
RECEIPTS = Path("data/candle_audit")
VOID = {".undone", ".failed"}
_ADD = WRITE.split("DO UPDATE")[0] + "DO NOTHING"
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


def _sync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        if F_FULLFSYNC is not None and path.is_file():
            fcntl(descriptor, F_FULLFSYNC)
        else:
            os.fsync(descriptor)
    finally:
        os.close(descriptor)


def store_receipt(path: Path, content: dict[str, Any]) -> None:
    """Return only when the receipt survives a power cut, so the caller may commit after it."""
    new = [folder for folder in (path.parent, *path.parent.parents) if not folder.exists()]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(content, file, default=str)
    for folder in (path.parent, *(folder.parent for folder in new)):
        _sync(folder)
    _sync(path)  # last: on macOS only F_FULLFSYNC empties the drive cache, and it takes the folder entries along


async def add(connection: Any, candle: Candle) -> None:
    """Write a candle that did not exist. One that a parallel writer added since is in no receipt: stop the day."""
    done = await connection.execute(_ADD, candle.symbol, candle.timeframe, candle.open_time, candle.close_time, candle.open,
                                    candle.high, candle.low, candle.close, candle.volume, candle.trade_count, candle.closed)
    if done != "INSERT 0 1":
        raise RuntimeError(f"{candle.timeframe} {candle.open_time} appeared meanwhile; the day is unchanged, run it again")


def _candle(row: dict[str, Any]) -> Candle:
    return Candle(**{**row, "open_time": datetime.fromisoformat(row["open_time"]),
                     "close_time": datetime.fromisoformat(row["close_time"])})


async def undo(connection: Any, receipt: Path) -> int:
    """Take one receipt back, all or nothing."""
    if receipt.suffix in VOID:
        raise ValueError(f"nothing to take back, this receipt is {receipt.suffix[1:]}")
    key, stamp = receipt.name.split(".")[0].rsplit("_", 1)
    async with connection.transaction():
        await lock_symbol(connection, key.split("_")[0])
        content = json.loads(receipt.read_text(encoding="utf-8"))  # under the lock: a running repair may still void it
        replaced = {(old.timeframe, old.open_time): old for old in map(_candle, content["replaced"])}
        written = [_candle(row) for row in content["written"]]
        newer = [path.name for path in receipt.parent.glob(f"{key}_*") if path.suffix not in VOID
                 and path.name.split(".")[0].rsplit("_", 1)[1] > stamp]
        if newer:
            raise ValueError(f"undo the newer receipt first: {max(newer)}")
        for new in written:
            row = await connection.fetchrow(
                "SELECT * FROM candles WHERE symbol=$1 AND timeframe=$2 AND open_time=$3 FOR UPDATE",
                new.symbol, new.timeframe, new.open_time)
            if row is None or Candle(**dict(row)) != new:
                raise ValueError(f"{new.timeframe} {new.open_time} changed since this receipt; nothing was undone")
            if (old := replaced.get((new.timeframe, new.open_time))) is not None:
                await write(connection, old)
            else:
                await connection.execute("DELETE FROM candles WHERE symbol=$1 AND timeframe=$2 AND open_time=$3",
                                         new.symbol, new.timeframe, new.open_time)
    receipt.rename(receipt.with_name(receipt.name + ".undone"))
    return len(written)


async def audit_day(connection: Any, symbol: str, day: datetime, *, apply: bool, receipts: Path = RECEIPTS) -> dict[str, Any]:
    if day.tzinfo is not timezone.utc:  # Europe/London has offset 0 at midnight and still a 23 hour day in March
        raise ValueError("a day must be given in UTC")
    if day + DAY > datetime.now(timezone.utc) - timedelta(minutes=10):
        raise ValueError("only finished UTC days can be audited")
    if day != day.replace(hour=0, minute=0, second=0, microsecond=0):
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
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            receipt = receipts / f"{symbol}_{report['day']}_{stamp}.json.pending"
            try:
                store_receipt(receipt, {"symbol": symbol, "replaced": [asdict(candle) for candle in replaced],
                                        "written": [asdict(candle) for candle in changes]})
                for candle in changes:
                    await (write if (candle.timeframe, candle.open_time) in stored else add)(connection, candle)
            except BaseException:  # before the commit: the day is certainly unchanged
                if receipt.exists():
                    receipt.rename(receipt.with_suffix(".failed"))
                raise
    if receipt is not None:
        receipt.rename(receipt.with_suffix(""))  # only a committed day leaves a valid receipt
        _sync(receipts)
    report["applied"] = len(changes) if apply else 0
    return report


def service_pid(service: str) -> int | None:
    """PID of a launchd service, or None if launchctl answered that it has no process; errors go to the caller."""
    result = subprocess.run(["launchctl", "list", service], capture_output=True, text=True, check=True, timeout=5)
    match = re.search(r'"PID" = (\d+);', result.stdout)
    return int(match.group(1)) if match else None


def restart_service(service: str) -> None:
    """Kickstart a launchd service; code 37 counts as done once a new process is there."""
    try:
        before = service_pid(service)
    except (subprocess.SubprocessError, OSError):
        before = None
        unknown = True
    else:
        unknown = False
    try:
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{service}"], check=True, timeout=120)
    except subprocess.CalledProcessError as error:
        if error.returncode != 37 or unknown:
            raise
        for attempt in range(120):
            if attempt:
                time.sleep(1)
            try:
                after = service_pid(service)
            except (subprocess.SubprocessError, OSError):
                continue
            if after is not None and after != before:
                return
        raise error


def last_finished_days(count: int, now: datetime) -> tuple[date, date]:
    end = (now.astimezone(timezone.utc) - 10 * MINUTE).date()  # audit_day waits ten minutes for late trades
    return end - count * DAY, end


async def run(symbol: str, first: date | None, end: date | None, *, apply: bool, receipt: Path | None = None,
              restart: str | None = None) -> int:
    from config.settings import settings
    from src.database.connection import Database

    database = Database(settings.database_url, min_size=1, max_size=1)
    await database.connect()
    written = 0
    try:
        async with database.acquire() as connection:
            if receipt is not None:
                print(json.dumps({"undone": await undo(connection, receipt)}))
                return 0
            while first < end:
                day = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
                report = await audit_day(connection, symbol, day, apply=apply)
                written += report["applied"]
                print(json.dumps(report), flush=True)
                first += DAY
    finally:
        try:
            await database.close()
        finally:  # also when a later day failed: the earlier days are committed
            if restart and written:
                restart_service(restart)
                print(json.dumps({"restarted": restart}), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--from", dest="first", type=date.fromisoformat)
    parser.add_argument("--to", dest="end", type=date.fromisoformat)
    parser.add_argument("--days", type=int, metavar="N", help="the last N finished UTC days instead of --from/--to")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--restart", metavar="LABEL", help="launchd service to restart if a candle was written")
    parser.add_argument("--undo", type=Path, metavar="RECEIPT")
    args = parser.parse_args()
    if args.undo is not None:
        if args.first or args.end or args.apply or args.days is not None or args.restart:
            parser.error("--undo stands alone")
    elif args.days is not None:
        if args.first or args.end or args.days < 1:
            parser.error("--days needs a positive number and no --from/--to")
        args.first, args.end = last_finished_days(args.days, datetime.now(timezone.utc))
    elif args.first is None or args.end is None:
        parser.error("--from and --to are required")
    return asyncio.run(run(args.symbol, args.first, args.end, apply=args.apply, receipt=args.undo,
                           restart=args.restart))


if __name__ == "__main__":
    raise SystemExit(main())
