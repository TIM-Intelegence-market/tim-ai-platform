"""Light stack sampler for the runtime: which TIM code burns the CPU (Uzi 15.12.2026 "go rust").

The runtime keeps one CPU core at 80-99 % on the Mac, and no log says which part. py-spy would need root on macOS, so
this samples the Python stacks of every thread from inside the process, a few times a second, and counts where TIM code
was running. Every ``interval`` seconds it writes a small JSON summary (and one log line): the busiest loops or entry
functions, the busiest innermost TIM functions, and the process CPU over the same window.

It only reads stacks; it changes nothing in the runtime. A sample whose innermost frame waits (select, lock, queue,
socket, sleep) is counted as idle. The numbers are a sample estimate, not an exact profile: a thread that is running
inside C code without the GIL counts like one that holds it. ``TIM_STACK_SAMPLER=0`` switches it off.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from types import FrameType
from typing import Any

log = logging.getLogger("tim.stack_sampler")

VERSION = "stack-sampler/1"
DEFAULT_PATH = Path("data/ops/runtime_profile.json")
DEFAULT_HZ = 5.0
DEFAULT_INTERVAL = 600.0
TOP = 15

# Innermost frames that mean "waiting", not computing (stdlib file name, function name or None for any function).
_WAIT = {
    ("selectors.py", None), ("threading.py", "wait"), ("threading.py", "_wait_for_tstate_lock"),
    ("threading.py", "join"), ("queue.py", "get"), ("socket.py", None), ("ssl.py", None), ("socketserver.py", None),
    ("thread.py", "_worker"), ("base_events.py", "_run_once"), ("connection.py", "wait"), ("subprocess.py", None),
}
_ROOT = Path(__file__).resolve().parents[2]


_MODULES: dict[tuple[Path, str], str | None] = {}


def _module(path: str) -> str | None:
    """Dotted module for a file in TIM code (``src/`` or ``main.py``), else ``None``; cached per file."""
    key = (_ROOT, path)
    if key not in _MODULES:
        try:
            rel = Path(path).resolve().relative_to(_ROOT)
        except (ValueError, OSError):
            rel = None
        ok = rel is not None and (rel.parts[:1] == ("src",) or rel.as_posix() == "main.py")
        _MODULES[key] = rel.with_suffix("").as_posix().replace("/", ".") if ok else None
    return _MODULES[key]


def _tim_name(frame: FrameType) -> str | None:
    """``module:function`` for a frame in TIM code, else ``None``."""
    module = _module(frame.f_code.co_filename)
    return None if module is None else f"{module}:{frame.f_code.co_name}"


def _waiting(frame: FrameType) -> bool:
    name = os.path.basename(frame.f_code.co_filename)
    return (name, None) in _WAIT or (name, frame.f_code.co_name) in _WAIT or frame.f_code.co_name in ("sleep",)


def classify(frame: FrameType) -> tuple[str, str] | None:
    """(entry, hot) for one thread stack, or ``None`` when the thread waits or runs no TIM code.

    ``hot`` is the innermost TIM function. ``entry`` is the innermost ``main.py`` function (the runtime loop) joined
    with the TIM function it called, or else the outermost TIM function of the stack (a worker or handler thread).
    """
    if _waiting(frame):
        return None
    tim: list[str] = []   # innermost first
    f: FrameType | None = frame
    while f is not None:
        name = _tim_name(f)
        if name is not None:
            tim.append(name)
        f = f.f_back
    if not tim:
        return None
    hot = tim[0]
    loops = [i for i, n in enumerate(tim) if n.startswith("main:")]
    if loops:
        i = loops[0]
        entry = tim[i] if i == 0 else f"{tim[i]} > {tim[i - 1]}"
    else:
        entry = tim[-1]
    return entry, hot


class StackSampler:
    def __init__(self, path: Path = DEFAULT_PATH, hz: float = DEFAULT_HZ, interval: float = DEFAULT_INTERVAL) -> None:
        self.path = Path(path)
        self.period = 1.0 / max(hz, 0.1)
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reset(time.monotonic(), time.process_time())

    def _reset(self, wall: float, cpu: float) -> None:
        self.entries: Counter[str] = Counter()
        self.hot: Counter[str] = Counter()
        self.samples = 0
        self.busy = 0
        self.started_wall, self.started_cpu = wall, cpu

    def sample_once(self) -> None:
        me = threading.get_ident()
        self.samples += 1
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            got = classify(frame)
            if got is None:
                continue
            self.busy += 1
            self.entries[got[0]] += 1
            self.hot[got[1]] += 1

    def summary(self, wall: float, cpu: float) -> dict[str, Any]:
        span = max(wall - self.started_wall, 1e-9)
        n = max(self.samples, 1)

        def table(counter: Counter[str]) -> list[dict[str, Any]]:
            # share of one core: busy samples of that name per sampling tick
            return [{"name": k, "core_share": round(v / n, 3)} for k, v in counter.most_common(TOP)]

        return {"version": VERSION, "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "window_s": round(span, 1), "samples": self.samples,
                "process_cpu_core_share": round((cpu - self.started_cpu) / span, 3),
                "tim_busy_core_share": round(self.busy / n, 3),
                "by_entry": table(self.entries), "by_hot_function": table(self.hot),
                "note": "Stichprobe, keine exakte Messung; ein Thread in C-Code ohne GIL zählt wie einer mit GIL."}

    def flush(self) -> dict[str, Any]:
        wall, cpu = time.monotonic(), time.process_time()
        report = self.summary(wall, cpu)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
            tmp.replace(self.path)
        except OSError as error:
            log.warning("stack sampler write failed: %s", type(error).__name__)
        top = ", ".join(f"{e['name']} {e['core_share']:.2f}" for e in report["by_entry"][:5])
        log.info("stack sampler: process %.2f cores, TIM busy %.2f; top: %s",
                 report["process_cpu_core_share"], report["tim_busy_core_share"], top)
        self._reset(wall, cpu)
        return report

    def _run(self) -> None:
        next_flush = time.monotonic() + self.interval
        while not self._stop.wait(self.period):
            try:
                self.sample_once()
                if time.monotonic() >= next_flush:
                    self.flush()
                    next_flush = time.monotonic() + self.interval
            except Exception as error:  # noqa: BLE001 - a measurement must never stop the runtime
                log.warning("stack sampler failed: %s", type(error).__name__)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="tim-stack-sampler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def start_from_env(path: Path = DEFAULT_PATH) -> StackSampler | None:
    """Start the sampler unless ``TIM_STACK_SAMPLER`` is ``0``, ``false``, ``off``, ``no`` or empty."""
    if os.environ.get("TIM_STACK_SAMPLER", "1").strip().lower() in ("0", "false", "off", "no", ""):
        return None
    sampler = StackSampler(path)
    sampler.start()
    return sampler
