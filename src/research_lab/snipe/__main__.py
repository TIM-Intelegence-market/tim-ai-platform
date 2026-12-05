"""SNIPE-1 command line (paper only; never places an order, the live trader does not read it).

    python -m src.research_lab.snipe run [--api URL] [--log PATH] [--dry-run]
    python -m src.research_lab.snipe report [--log PATH] [--days N] [--levels PATH]

``run`` reads the 15m perp chart model from the local dashboard, settles open paper setups, writes the day card once
per day and looks for a grab at a card zone. ``--dry-run`` prints what it would do and writes nothing.
``report`` prints counts and the newest setups (``--days 7`` for the weekly sheet), split by Gegenprüfung and by option
evidence; ``--levels data/journal/tim_level_watch.json`` adds the level shadow split by option evidence.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from src.research_lab.ki_filter.decide import read_log
from src.research_lab.snipe import engine

DEFAULT_API = "http://127.0.0.1:8765/api/chart/live?symbol=BTCUSDT&tf=15m&market=perp"
DEFAULT_LOG = Path.home() / "Library/Application Support/TIM/snipe/snipe_log.jsonl"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.research_lab.snipe")
    parser.add_argument("command", choices=("run", "report"))
    parser.add_argument("--api", default=DEFAULT_API)
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--days", type=float, default=None, help="report: only setups of the last N days")
    parser.add_argument("--levels", type=Path, default=None, help="report: level shadow file to split by option evidence")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "report":
        since = time.time() - args.days * 86400 if args.days else None
        out = engine.report(read_log(args.log), since)
        if args.levels is not None:
            out["level_schatten"] = engine.level_option_split(json.loads(args.levels.read_text()) if args.levels.exists() else None)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    if urlparse(args.api).hostname not in ("127.0.0.1", "localhost"):
        parser.error("--api must point to the local dashboard (127.0.0.1)")
    with urlopen(args.api, timeout=60) as response:  # local dashboard only
        model = json.load(response)
    if args.dry_run:
        candles = engine.closed_candles(model)
        out = {"found": engine.find(model, read_log(args.log), time.time()),
               "card": engine.day_card(model, candles) if len(candles) > engine.DAY_BARS + 1 else None}
        print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
        return 0
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with (args.log.parent / (args.log.name + ".lock")).open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print(json.dumps({"status": "busy"}))
            return 0
        summary = engine.run(model, args.log)
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
