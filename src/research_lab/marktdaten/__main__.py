"""Ein Startbefehl für die Orderbuch-/Marktdaten-Aufzeichnung, Börse wählbar (public feeds, no key, no orders).

    python -m src.research_lab.marktdaten record --venue binance|hyperliquid --root ~/Documents/TIM/marktdaten [--symbols ...] [--seconds N]

Jede Börse schreibt getrennt nach ``<root>/<venue>/``. Standard-Symbol: BTCUSDT (binance), BTC (hyperliquid).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import signal
from pathlib import Path

from src.research_lab.bitunix.recorder import StorageError

DEFAULT_SYMBOLS = {"binance": "BTCUSDT", "hyperliquid": "BTC"}


def _run(venue: str, root: Path, symbols: list[str], seconds: float | None):
    if venue == "binance":
        from src.research_lab.orderbook import binance
        return binance.record(root, symbols, stop_after=seconds)
    from src.research_lab.hyperliquid import recorder
    return recorder.record(root, symbols, stop_after=seconds)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.research_lab.marktdaten")
    sub = p.add_subparsers(dest="cmd", required=True)
    rc = sub.add_parser("record")
    rc.add_argument("--venue", required=True, choices=sorted(DEFAULT_SYMBOLS))
    rc.add_argument("--root", type=Path, required=True)
    rc.add_argument("--symbols")
    rc.add_argument("--seconds", type=float)
    a = p.parse_args(argv)
    symbols = (a.symbols or DEFAULT_SYMBOLS[a.venue]).split(",")

    def _term(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _term)
    try:
        counts = asyncio.run(_run(a.venue, a.root.expanduser() / a.venue, symbols, a.seconds))
    except StorageError as exc:
        print(json.dumps({"state": "failed", "error": str(exc)}), flush=True)
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"state": "stopped by signal"}), flush=True)
        return 0
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
