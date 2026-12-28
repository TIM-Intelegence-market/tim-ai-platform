"""US stocks and gold next to crypto (Uzi 28.12.2026): one-minute candles of six Binance USD-M perps, and how closely
BTC, ETH and SOL moved with the Nasdaq 100, the S&P 500 and gold.

QQQUSDT, SPYUSDT and XAUUSDT trade around the clock and stand in for the US futures (free ES/NQ quotes are about ten
minutes late). The exchange keeps old candles, so nothing has to run all day: every run writes the current day, fills
missing days (newest first, at most ``MAX_CALLS`` requests, so TIM keeps its share of the request limit) and appends one
row per hour with the correlation of hourly returns. A description, not a signal. Public GETs, no key, no orders.

    <root>/maerkte/<SYMBOL>/YYYY-MM-DD.jsonl.gz    [open_ms, open, high, low, close, volume, quote, trades, taker_buy_quote]
    <root>/maerkte/<SYMBOL>/YYYY-MM-DD.offen.jsonl.gz    the same for a day that is not over
    <root>/maerkte/zusammenhang/YYYY-MM-DD.jsonl    one row per run

    python -m src.research_lab.kontext maerkte --root ~/Documents/TIM/marktdaten/kontext
"""
from __future__ import annotations

import gzip
import json
import logging
import math
import os
import time
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.research_lab.kontext.quellen import Fetch, fetch_json

log = logging.getLogger("kontext-maerkte")
VERSION = "1.0.0"
COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
MARKETS = {"nasdaq": "QQQUSDT", "sp500": "SPYUSDT", "gold": "XAUUSDT"}
SYMBOLS = (*COINS, *MARKETS.values())
START = date(2026, 4, 7)  # first full day on which all six trade
URL = "https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=1m&startTime={start}&endTime={end}&limit=1500"
MAX_CALLS = 90            # weight 10 each
PAUSE_S = 1.0             # so at most 600 of the 2400 weight a minute that all of TIM shares
MINUTE, HOUR, DAY = 60_000, 3_600_000, 86_400_000
SETTLE_MS = 5 * MINUTE    # a day is final this long after its end
WINDOWS = {"7t": 7, "30t": 30}
ENOUGH = 0.9              # share of a window's hours that must be there, otherwise there is no number


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _file(root: Path, symbol: str, day: date, final: bool) -> Path:
    return root / "maerkte" / symbol / f"{day}{'' if final else '.offen'}.jsonl.gz"


def fetch_day(symbol: str, day: date, now_ms: int, fetch: Fetch) -> list[list[Any]]:
    """The closed one-minute candles of one UTC day, checked; an odd answer raises instead of being stored."""
    start = _ms(day)
    rows = []
    for k in fetch(URL.format(symbol=symbol, start=start, end=start + DAY - 1)):
        if int(k[6]) >= now_ms:
            continue  # still running
        opened, (o, h, low, c) = int(k[0]), (float(x) for x in k[1:5])
        if not (start <= opened < start + DAY and 0 < low <= min(o, c) and max(o, c) <= h < math.inf) or (rows and opened <= rows[-1][0]):
            raise ValueError(f"{symbol} {day}: candle {opened} is not plausible")
        rows.append([opened, o, h, low, c, float(k[5]), float(k[7]), int(k[8]), float(k[10])])
    return rows


def _write(path: Path, rows: list[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(gzip.compress("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows).encode()))
    os.replace(part, path)


def read_day(root: Path, symbol: str, day: date) -> list[list[Any]]:
    for final in (True, False):
        path = _file(root, symbol, day, final)
        if path.exists():
            return [json.loads(line) for line in gzip.decompress(path.read_bytes()).splitlines()]
    return []


def update(root: Path, now_ms: int, fetch: Fetch = fetch_json, sleep: Callable[[float], None] = time.sleep,
           max_calls: int = MAX_CALLS) -> dict[str, int]:
    """Write the current day and fill missing ones, newest first. One failing symbol or day never stops the others."""
    today = datetime.fromtimestamp(now_ms / 1000, timezone.utc).date()
    counts = {"calls": 0, "failed": 0, "short_days": 0, "missing_days": 0}
    day = today
    while day >= START:
        final = now_ms >= _ms(day) + DAY + SETTLE_MS
        for symbol in SYMBOLS:
            if _file(root, symbol, day, True).exists():
                continue
            if counts["calls"] >= max_calls:
                counts["missing_days"] += 1
                continue
            if counts["calls"]:
                sleep(PAUSE_S)
            counts["calls"] += 1
            try:
                rows = fetch_day(symbol, day, now_ms, fetch)
                if not rows and final:
                    raise ValueError("empty answer for a finished day")
            except Exception as exc:  # noqa: BLE001 - the next run asks again
                counts["failed"] += 1
                log.warning("%s %s: %s: %s", symbol, day, type(exc).__name__, exc)
                continue
            if final and len(rows) < DAY // MINUTE:
                counts["short_days"] += 1
                log.warning("%s %s: only %d of 1440 minutes at the exchange", symbol, day, len(rows))
            if rows:
                _write(_file(root, symbol, day, final), rows)
            if final:
                _file(root, symbol, day, False).unlink(missing_ok=True)
        day -= timedelta(days=1)
    return counts


def hourly(root: Path, symbol: str, last_hour_ms: int, days: int) -> dict[int, float]:
    """Price at every full hour (close of the minute before it), for the ``days`` up to ``last_hour_ms``."""
    first = last_hour_ms - days * DAY
    out: dict[int, float] = {}
    day = datetime.fromtimestamp((first - MINUTE) / 1000, timezone.utc).date()
    while _ms(day) < last_hour_ms:
        for row in read_day(root, symbol, day):
            at = row[0] + MINUTE
            if at % HOUR == 0 and first <= at <= last_hour_ms:
                out[at] = row[4]
        day += timedelta(days=1)
    return out


def correlation(a: Mapping[int, float], b: Mapping[int, float], last_hour_ms: int, days: int) -> float | None:
    """Pearson correlation of hourly log returns; None when more than a tenth of the hours is missing."""
    pairs = [(math.log(a[t] / a[t - HOUR]), math.log(b[t] / b[t - HOUR]))
             for t in range(last_hour_ms - days * DAY + HOUR, last_hour_ms + 1, HOUR)
             if t in a and t - HOUR in a and t in b and t - HOUR in b]
    if len(pairs) < ENOUGH * days * 24:
        return None
    ma, mb = (sum(p[i] for p in pairs) / len(pairs) for i in (0, 1))
    va, vb = sum((x - ma) ** 2 for x, _ in pairs), sum((y - mb) ** 2 for _, y in pairs)
    if va <= 0 or vb <= 0:
        return None
    return round(sum((x - ma) * (y - mb) for x, y in pairs) / math.sqrt(va * vb), 3)


def build_row(root: Path, now_ms: int) -> dict[str, Any]:
    """Everything as of the last full hour: price and 24h change of all six, and each coin against each market."""
    hour = now_ms // HOUR * HOUR
    prices = {s: hourly(root, s, hour, max(WINDOWS.values())) for s in SYMBOLS}

    def change(p: Mapping[int, float]) -> float | None:
        return round((p[hour] / p[hour - DAY] - 1) * 100, 3) if hour in p and hour - DAY in p else None

    return {"version": VERSION, "stunde": datetime.fromtimestamp(hour / 1000, timezone.utc).isoformat(),
            "gerechnet": datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat(),
            "kurse": {s: {"preis": prices[s].get(hour), "aenderung_24h": change(prices[s])} for s in SYMBOLS},
            "zusammenhang": {c: {m: {w: correlation(prices[c], prices[s], hour, days) for w, days in WINDOWS.items()}
                                 for m, s in MARKETS.items()} for c in COINS}}


def run_once(root: Path, now_ms: int | None = None, fetch: Fetch = fetch_json,
             sleep: Callable[[float], None] = time.sleep, max_calls: int = MAX_CALLS) -> dict[str, int]:
    """One hourly run: update the candles, then append the row (computed for the time the run started)."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    counts = update(root, now_ms, fetch, sleep, max_calls)
    row = build_row(root, now_ms)
    path = root / "maerkte" / "zusammenhang" / f"{row['stunde'][:10]}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
    return counts
