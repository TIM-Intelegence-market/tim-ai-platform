"""``python -m src.research_lab.kontext quellen|lage --root DIR`` (public feeds, no key, no orders)."""
from __future__ import annotations

import argparse
import logging
import signal
import threading
from pathlib import Path

from src.research_lab.kontext import lage, quellen


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.research_lab.kontext")
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("quellen")
    q.add_argument("--root", type=Path, required=True)
    q.add_argument("--seconds", type=float)
    q.add_argument("--interval", type=float, default=quellen.INTERVAL)
    h = sub.add_parser("lage")
    h.add_argument("--root", type=Path, required=True)
    h.add_argument("--options-dir", type=Path)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = a.root.expanduser()
    if a.cmd == "lage":
        print(lage.run_once(root, a.options_dir.expanduser() if a.options_dir else None))
        return 0
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        quellen.run(root, stop, interval=a.interval, seconds=a.seconds)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
