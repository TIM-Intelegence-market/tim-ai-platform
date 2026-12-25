"""Checks a run of the receiver (docs/RUST_ENGINE.md): python tools/rust/receiver/pruefen.py <out> [every=1]

Only reads. `every` = compare only each n-th written state, because Python computes each of them from scratch.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.models.market_data import Trade
from src.orderflow.live_state import LiveOrderflowTracker
from src.research_lab.depth.book import to_units
from tools.rust.engine.lage import RustLage

HTTP = "https://api.binance.com"


def _time(ms: int) -> datetime:
    return datetime.fromtimestamp(ms // 1000, timezone.utc) + timedelta(milliseconds=ms % 1000)


def _trade(number: int, ms: int, price: float, qty: float, maker: bool) -> Trade:
    return Trade("BTCUSDT", price, qty, _time(ms), number, maker)


def states_of_stream(out: Path, every: int = 1) -> int:
    """States up to the first rebuild: same hash as the Python tracker fed with the same stream."""
    tracker, lage, shown, compared = LiveOrderflowTracker("BTCUSDT", 5.0), RustLage("BTCUSDT", 5), 0, 0
    with (out / "stream.txt").open() as stream, (out / "states.jsonl").open() as states:
        for line in stream:
            if line[0] == "#":
                break
            if line[0] == "T":
                _, available, text = line.split(" ", 2)
                t = json.loads(text)
                tracker.ingest([_trade(t["a"], t["T"], float(t["p"]), float(t["q"]), t["m"])], available_at=_time(int(available)))
                continue
            state = json.loads(next(states))
            assert state["live"]["as_of_ms"] == int(line[2:])
            mine = lage.state(state["live"])  # each one, it follows what the engine reports as new
            if shown % every == 0:
                assert mine["snapshot_hash"] == tracker.snapshot(_time(state["live"]["as_of_ms"]))["snapshot_hash"], line
                compared += 1
            shown += 1
    return compared


def states_of_store(out: Path, every: int = 1) -> tuple[int, int]:
    """Any state, also after a rebuild: price, windows and levels are those of the stored trades available by then.

    Python gets the last 31 minutes. The high and low of the day are often older, so they are taken from the whole day.

    Second number: states that said themselves that they lack a trade; those are not compared.
    """
    stored = [json.loads(line) for line in (out / "trades.jsonl").open()]
    times, compared, incomplete = [t[1] for t in stored], 0, 0
    lines = (out / "states.jsonl").read_text().splitlines()
    for index, line in enumerate(lines):
        if index % every and index != len(lines) - 1:
            continue
        state = json.loads(line)
        as_of = state["live"]["as_of_ms"]
        if state["repair_pending"] or state["overloaded"]:
            incomplete += 1
            continue
        tracker = LiveOrderflowTracker("BTCUSDT", 5.0)
        for i, ms, available, price, qty, maker in stored[bisect_right(times, as_of - 1_860_000) : bisect_right(times, as_of + 60_000)]:
            if available <= as_of:
                tracker.ingest([_trade(i, ms, price / 1e8, qty / 1e8, maker)], available_at=_time(available))
        today = [t[3] for t in stored[bisect_left(times, as_of - as_of % 86_400_000) : bisect_right(times, as_of)] if t[2] <= as_of]
        day = [{"name": f"day {name}", "price": price / 1e8} for name, price in (("Tages-Hoch", max(today)), ("Tages-Tief", min(today)))] if today else []
        mine, want = RustLage("BTCUSDT", 5).state(state["live"]), tracker.snapshot(_time(as_of), day)
        want["levels"] = [{**row, "name": row["name"][4:]} for row in want["levels"] if row["name"].startswith("day ")]
        for key in ("price", "windows", "levels"):
            left, right = ({n: {k: v for k, v in w.items() if k != "complete"} for n, w in x[key].items()} if key == "windows" else x[key] for x in (mine, want))
            assert left == right, (as_of, key)
        compared += 1
    return compared, incomplete


def exchange(out: Path, symbol: str = "BTCUSDT", base: str = HTTP) -> int:
    """Every trade from the first to the last one asked again from the exchange: stored once and with the same content."""
    asked = 0
    with (out / "trades.jsonl").open() as stored:
        rows = (json.loads(line) for line in stored)
        row = next(rows, None)
        while row is not None:
            url = f"{base}/api/v3/aggTrades?symbol={symbol}&fromId={row[0]}&limit=1000"
            with urllib.request.urlopen(url, timeout=20) as answer:
                page = json.load(answer)
            assert page, f"nothing from {row[0]} on"
            for t in page:
                if row is None:
                    break
                i, ms, _, price, qty, maker = row
                assert [i, ms, price, qty, maker] == [t["a"], t["T"], to_units(t["p"]), to_units(t["q"]), t["m"]], (row, t)
                asked, row = asked + 1, next(rows, None)
            time.sleep(0.25)
    return asked


def main() -> None:
    out = Path(sys.argv[1])
    every = int(sys.argv[2].removeprefix("every=")) if len(sys.argv) > 2 else 1
    print((out / "summary.json").read_text())
    failed = False
    for name, check in (("same trades as the exchange", lambda: exchange(out)), ("states like Python, same stream", lambda: states_of_stream(out, every)),
                        ("states like Python, from the store (compared, incomplete)", lambda: states_of_store(out, every))):
        try:
            result = check()
            print(f"OK      {name}: {result}" if result else f"NOTHING {name}: nothing compared (a stream that begins with a rebuild has no states to check this way)", flush=True)
        except AssertionError as error:
            failed = True
            print(f"FAILED  {name}: {error}", flush=True)
    sys.exit(failed)


if __name__ == "__main__":
    main()
