"""``python -m src.research_lab.kontext quellen|lage|basis|maerkte --root DIR`` (public feeds, no key, no orders)."""
from __future__ import annotations

import argparse
import logging
import resource
import signal
import threading
import time
from pathlib import Path

from src.research_lab.kontext import basis, lage, maerkte, quellen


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
    b = sub.add_parser("basis")
    b.add_argument("--root", type=Path, required=True)
    b.add_argument("--tim-data", type=Path, required=True)
    b.add_argument("--options-flow", type=Path, nargs="+", default=list(basis.OPTIONS_DIRS))
    b.add_argument("--book-root", type=Path, default=basis.BOOK_ROOT)
    b.add_argument("--limit", type=float, default=basis.LIMIT_S, help="seconds after which the run stops reading")
    m = sub.add_parser("maerkte")
    m.add_argument("--root", type=Path, required=True)
    m.add_argument("--max-calls", type=int, default=maerkte.MAX_CALLS)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = a.root.expanduser()
    if a.cmd == "lage":
        print(lage.run_once(root, a.options_dir.expanduser() if a.options_dir else None))
        return 0
    if a.cmd == "basis":
        started = time.monotonic()
        out = basis.run_once(basis.Sources(root, a.tim_data, tuple(a.options_flow), a.book_root), limit=a.limit)
        used = resource.getrusage(resource.RUSAGE_SELF)
        logging.getLogger("kontext").info("%s, %.0f s, %.1f s CPU", out or "ein anderer Lauf rechnet noch", time.monotonic() - started, used.ru_utime + used.ru_stime)
        return 0
    if a.cmd == "maerkte":
        counts = maerkte.run_once(root, max_calls=a.max_calls)
        logging.getLogger("kontext").info("maerkte %s", counts)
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
