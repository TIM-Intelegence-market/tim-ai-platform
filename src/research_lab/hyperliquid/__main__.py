"""``python -m src.research_lab.hyperliquid record --root DIR [--coins BTC] [--seconds N]`` (public feed, no key)."""
from __future__ import annotations

import argparse
import asyncio
import json
import signal
from pathlib import Path

from src.research_lab.bitunix.recorder import StorageError
from src.research_lab.hyperliquid import recorder


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.research_lab.hyperliquid")
    sub = p.add_subparsers(dest="cmd", required=True)
    rc = sub.add_parser("record")
    rc.add_argument("--root", type=Path, required=True)
    rc.add_argument("--coins", default="BTC")
    rc.add_argument("--seconds", type=float)
    a = p.parse_args(argv)

    def _term(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _term)
    try:
        counts = asyncio.run(recorder.record(a.root.expanduser(), a.coins.split(","), stop_after=a.seconds))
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
