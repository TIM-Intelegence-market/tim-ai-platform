"""Transactional reconciliation for the Spot writer and the live gap filler."""
from datetime import timedelta
from math import fsum, isfinite
import logging

from src.data_ingestion.aggregator import bucket_start, timeframe_seconds
from src.models.market_data import Candle

log = logging.getLogger(__name__)
STEP = timedelta(minutes=1)
PARENTS = ("5m", "15m", "1h", "4h", "1d")
WRITE = """INSERT INTO candles(symbol,timeframe,open_time,close_time,open,high,low,close,volume,trade_count,closed)
VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
ON CONFLICT(symbol,timeframe,open_time) DO UPDATE SET close_time=EXCLUDED.close_time,open=EXCLUDED.open,
high=EXCLUDED.high,low=EXCLUDED.low,close=EXCLUDED.close,volume=EXCLUDED.volume,
trade_count=EXCLUDED.trade_count,closed=EXCLUDED.closed"""


async def lock_symbol(con, symbol):
    # The gap filler always takes the queue lock first. Normal writers never take it.
    await con.execute("SELECT pg_advisory_xact_lock(61006,hashtext($1::text))", symbol)


def validate(c):
    if (not c.closed or c.open_time.year == 2025 or c.open_time != bucket_start(c.open_time, c.timeframe)
            or c.close_time != c.open_time + timedelta(seconds=timeframe_seconds(c.timeframe))
            or not all(isfinite(x) and x > 0 for x in (c.open,c.high,c.low,c.close))
            or not isfinite(c.volume) or c.volume < 0 or type(c.trade_count) is not int
            or c.trade_count < 0):
        raise ValueError("invalid closed candle")


async def write(con, c):
    await con.execute(WRITE, c.symbol, c.timeframe, c.open_time, c.close_time, c.open,
                      c.high, c.low, c.close, c.volume, c.trade_count, c.closed)


async def from_minutes(con, parent):
    validate(parent)
    rows = await con.fetch(
        """SELECT * FROM candles WHERE symbol=$1 AND timeframe='1m'
           AND open_time >= $2 AND open_time < $3 ORDER BY open_time""",
        parent.symbol, parent.open_time, parent.close_time)
    if len(rows) != timeframe_seconds(parent.timeframe) // 60:
        return None
    bars = [Candle(**dict(row)) for row in rows]
    for i, m in enumerate(bars):
        if (m.symbol != parent.symbol or m.timeframe != "1m" or not m.closed
                or m.open_time != parent.open_time + i*STEP):
            return None
        validate(m)
    result = Candle(parent.symbol, parent.timeframe, parent.open_time, parent.close_time,
                    bars[0].open, max(m.high for m in bars), min(m.low for m in bars),
                    bars[-1].close, fsum(m.volume for m in bars),
                    sum(m.trade_count for m in bars), True)
    validate(result)
    return result


async def repair_existing(con, minute, now):
    """Caller owns symbol lock and transaction. Only touch existing closed parents."""
    validate(minute)
    if minute.timeframe != "1m" or minute.close_time > now:
        raise ValueError("expected closed minute")
    starts = [bucket_start(minute.open_time, tf) for tf in PARENTS]
    rows = await con.fetch(
        """SELECT * FROM candles WHERE symbol=$1 AND timeframe=ANY($2::text[])
           AND open_time=ANY($3::timestamptz[]) AND closed AND close_time <= $4
           ORDER BY timeframe,open_time FOR UPDATE""", minute.symbol, list(PARENTS), starts, now)
    changed = []
    for row in rows:
        old = Candle(**dict(row))
        if old.open_time != bucket_start(minute.open_time, old.timeframe):
            continue
        new = await from_minutes(con, old)
        if new is None or new.trade_count < old.trade_count:
            log.warning("Incomplete or regressing minute coverage %s %s %s",
                        old.symbol, old.timeframe, old.open_time)
            continue
        if new != old:
            await write(con, new)
            changed.append(new.timeframe)
    return tuple(changed)


async def persist(con, incoming, now):
    """Use complete minutes on parent close, including after a restart or replay."""
    validate(incoming)
    if incoming.close_time > now:
        raise ValueError("candle has not closed yet")
    await lock_symbol(con, incoming.symbol)
    row = await con.fetchrow(
        "SELECT * FROM candles WHERE symbol=$1 AND timeframe=$2 AND open_time=$3 FOR UPDATE",
        incoming.symbol, incoming.timeframe, incoming.open_time)
    old = Candle(**dict(row)) if row else None
    chosen = incoming
    if incoming.timeframe in PARENTS:
        canonical = await from_minutes(con, incoming)
        if canonical is not None and canonical.trade_count >= incoming.trade_count:
            chosen = canonical
        else:
            log.warning("Unverified minute coverage %s %s %s",
                        incoming.symbol, incoming.timeframe, incoming.open_time)
            raise ValueError("incomplete or conflicting parent input")
    elif old and old.closed and old.trade_count == incoming.trade_count and old != incoming:
        # Only the raw-trade rebuild may replace a closed minute at equal count.
        log.warning("Conflicting minute kept for raw review %s %s", old.symbol, old.open_time)
        return old
    if old and old.closed and old.trade_count > chosen.trade_count:
        return old
    if old != chosen:
        await write(con, chosen)
        if chosen.timeframe == "1m":
            await repair_existing(con, chosen, now)
    return chosen
