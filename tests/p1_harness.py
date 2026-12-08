"""Test helpers for P1 (log lines with ISO time) that close the three gaps of the third P1 review:

1. CLI fake injection: ``inject_record`` wraps ``<module>.record`` so ``__main__.main([...])`` runs with fake
   clock/connect/fetch/sleep/disk_free, without any change to the CLI or the recorder.
2. Fixed gzip and heartbeat data: ``fixed_gzip_mtime`` pins the gzip header time (the only non-deterministic
   byte in the data files), ``inline_to_thread`` removes the thread in the depth snapshot fetch, so the
   asyncio task order (and with it the heartbeat list) is the same in every run.
3. A reachable final storage error: ``LowDiskAfter`` reports too little free space from the n-th heartbeat on,
   and the bitunix runs last long enough (``BITUNIX_SECONDS``) for the first "running" heartbeat (ping every 20 s).

Golden files (``tests/fixtures/p1_golden/``) were written with ``P1_GOLDEN_WRITE=1`` on 17c8867 *without* the log
patch; the tests compare raw bytes against them.
"""
from __future__ import annotations

import asyncio
import functools
import gzip
import hashlib
import json
import os
import types
from datetime import datetime, timezone
from pathlib import Path

GOLDEN_DIR = Path(__file__).parent / "fixtures" / "p1_golden"
LOG_NOW = datetime(2026, 12, 4, 10, 37, 0, 123456, tzinfo=timezone.utc)
LOG_PREFIX = b"2026-12-04T10:37:00.123Z "
START = 1_764_844_620.0
MULTILINE = "zeile eins\nzeile zwei\nzeile drei"
BITUNIX_SECONDS = 45.0  # two pings (PING_SECONDS = 20) inside the run


class TickClock:
    """Recorder clock that moves ``step`` seconds per call and counts its calls."""

    def __init__(self, start: float = START, step: float = 0.25) -> None:
        self.t, self.step, self.calls = start, step, 0

    def __call__(self) -> float:
        self.calls += 1
        self.t += self.step
        return self.t


class LowDiskAfter:
    """``disk_free`` fake: plenty of space, then 1 byte from call ``n`` on (counts its calls)."""

    def __init__(self, n: int | None = None) -> None:
        self.n, self.calls = n, 0

    def __call__(self, _root) -> int:
        self.calls += 1
        return 1 if self.n is not None and self.calls >= self.n else 10**12


class Once:
    """Raise ``exc`` on the first call (or on call ``at``), else return ``then(*args)``."""

    def __init__(self, exc: BaseException, then, at: int = 1) -> None:
        self.exc, self.then, self.at, self.calls = exc, then, at, 0

    def __call__(self, *a, **k):
        self.calls += 1
        if self.calls == self.at:
            raise self.exc
        return self.then(*a, **k)


def fix_environment(monkeypatch, *modules) -> None:
    """Fixed log time per recorder module, fixed pid, fixed gzip header time."""
    for module in modules:
        monkeypatch.setattr(module, "_log_now", lambda: LOG_NOW, raising=False)
    monkeypatch.setattr(os, "getpid", lambda: 4242)
    fixed_gzip_mtime(monkeypatch)


def fixed_gzip_mtime(monkeypatch) -> None:
    """gzip writes ``time.time()`` into each header when no mtime is given; pin it to 0 (gap 2)."""
    monkeypatch.setattr(gzip, "time", types.SimpleNamespace(time=lambda: 0.0))


def inline_to_thread(monkeypatch, module) -> None:
    """Run ``asyncio.to_thread`` work inline in ``module`` (depth snapshot): no thread, fixed task order (gap 2)."""
    async def inline(func, *a, **k):
        await asyncio.sleep(0)
        return func(*a, **k)

    monkeypatch.setattr(module.asyncio, "to_thread", inline)


def spy_status(monkeypatch, status_cls) -> list[bytes]:
    """Raw bytes of status.json after every successful ``Status.write``, in order."""
    writes: list[bytes] = []
    original = status_cls.write

    def write(self, *a, **k):
        result = original(self, *a, **k)
        writes.append(self.path.read_bytes())
        return result

    monkeypatch.setattr(status_cls, "write", write)
    return writes


def inject_record(monkeypatch, module, **fakes) -> None:
    """Gap 1: ``__main__`` calls ``recorder.record(...)``; bind the fakes to that attribute for this test only."""
    monkeypatch.setattr(module, "record", functools.partial(module.record, **fakes))


def data_files(root: Path) -> dict[str, str]:
    """SHA-256 of the raw bytes of every file under ``root`` except the status file (gzip not unpacked)."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and not p.name.startswith("status.json")}


def split_log(stdout: bytes) -> tuple[list[bytes], bytes]:
    """(log lines with the prefix removed, the JSON result lines as raw bytes).

    The CLI prints its results as one JSON line each (``{...}``); every other line is a log line. Without the
    P1 patch a log line has no prefix; with it every log line must carry ``LOG_PREFIX`` (checked here).
    """
    logs, other = [], b""
    for line in stdout.splitlines(keepends=True):
        if line.startswith(b"{"):
            other += line
        elif os.environ.get("P1_GOLDEN_WRITE") == "1":
            logs.append(line)
        else:
            assert line.startswith(LOG_PREFIX), line
            logs.append(line[len(LOG_PREFIX):])
    return logs, other


def golden(name: str, observed: dict) -> dict:
    """With P1_GOLDEN_WRITE=1 store ``observed``; otherwise return the stored golden record."""
    path = GOLDEN_DIR / f"{name}.json"
    if os.environ.get("P1_GOLDEN_WRITE") == "1":
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(observed, indent=1, sort_keys=True) + "\n")
    return json.loads(path.read_text())


def record_view(status_writes: list[bytes], root: Path, clock: TickClock, counts, stdout: bytes) -> dict:
    """Everything that must stay byte-identical: status writes, data files, clock calls, counts, JSON stdout,
    and the log text after the prefix."""
    logs, other = split_log(stdout)
    return {"status_writes": [w.hex() for w in status_writes], "data_files": data_files(root), "clock_calls": clock.calls,
            "counts": counts, "stdout_json_hex": other.hex(), "log_text_hex": [l.hex() for l in logs]}
