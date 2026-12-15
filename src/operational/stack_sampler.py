"""Light stack sampler for the runtime: which TIM code burns the CPU (Uzi 15.12.2026 "go rust").

The runtime keeps one CPU core at 80-99 % on the Mac, and no log says which part. py-spy would need root on macOS, so
this samples the Python stacks of every thread from inside the process, a few times a second, and counts where TIM code
was running. Every ``interval`` seconds it writes a small JSON summary (and one log line): the busiest loops or entry
functions, the busiest innermost TIM functions, and the process CPU over the same window.

It only reads stacks; it changes nothing in the runtime. A sample whose innermost frame waits (select, lock, queue,
socket, sleep) is counted as idle.

Weighting (Codex P-neu PR519: frames alone count ``time.sleep`` and other blocking C calls as work): where the system
tells the CPU time of each thread (Linux ``/proc/self/task``, macOS ``proc_pidinfo``), every tick adds the CPU a thread
used since the last tick to the TIM function it is in now. A sleeping thread adds nothing, whatever its stack shows.
Without per-thread CPU time it falls back to counting stacks (``method: frames``). ``TIM_STACK_SAMPLER=0`` switches it
off.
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

VERSION = "stack-sampler/2"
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
DEFAULT_PATH = _ROOT / "data" / "ops" / "runtime_profile.json"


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


def classify(frame: FrameType, *, check_wait: bool = True) -> tuple[str, str] | None:
    """(entry, hot) for one thread stack, or ``None`` when the thread waits or runs no TIM code.

    ``hot`` is the innermost TIM function. ``entry`` is the innermost ``main.py`` function (the runtime loop) joined
    with the TIM function it called, or else the outermost TIM function of the stack (a worker or handler thread).
    """
    if check_wait and _waiting(frame):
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


def _linux_cpu() -> Any:
    tick = os.sysconf("SC_CLK_TCK")

    def cpu(native_id: int) -> float | None:
        try:
            with open(f"/proc/self/task/{native_id}/stat", "rb") as fh:
                fields = fh.read().rsplit(b")", 1)[1].split()
            return (int(fields[11]) + int(fields[12])) / tick   # utime, stime (fields 14 and 15 of stat)
        except (OSError, IndexError, ValueError):
            return None

    return cpu


def _macos_cpu() -> Any:
    import ctypes

    class ThreadInfo(ctypes.Structure):   # struct proc_threadinfo, <sys/proc_info.h>
        _fields_ = [("user", ctypes.c_uint64), ("system", ctypes.c_uint64), ("cpu_usage", ctypes.c_int32),
                    ("policy", ctypes.c_int32), ("run_state", ctypes.c_int32), ("flags", ctypes.c_int32),
                    ("sleep_time", ctypes.c_int32), ("curpri", ctypes.c_int32), ("priority", ctypes.c_int32),
                    ("maxpriority", ctypes.c_int32), ("name", ctypes.c_char * 64)]

    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    libproc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    libproc.proc_pidinfo.restype = ctypes.c_int
    pid, flavor = os.getpid(), 15   # PROC_PIDTHREADID64INFO: arg is the 64-bit thread id (Thread.native_id)
    info = ThreadInfo()

    def cpu(native_id: int) -> float | None:
        got = libproc.proc_pidinfo(pid, flavor, native_id, ctypes.byref(info), ctypes.sizeof(info))
        return (info.user + info.system) / 1e9 if got == ctypes.sizeof(info) else None

    return cpu


def thread_cpu_reader() -> Any:
    """``native_id -> CPU seconds`` for threads of this process, or ``None`` if the system offers none."""
    try:
        reader = _linux_cpu() if sys.platform.startswith("linux") else _macos_cpu() if sys.platform == "darwin" else None
        if reader is None or reader(threading.get_native_id()) is None:
            return None
        return reader
    except Exception:  # noqa: BLE001 - no per-thread CPU: fall back to frames
        return None


class StackSampler:
    def __init__(self, path: Path = DEFAULT_PATH, hz: float = DEFAULT_HZ, interval: float = DEFAULT_INTERVAL,
                 cpu_reader: Any = "auto") -> None:
        self.path = Path(path)
        self.period = 1.0 / max(hz, 0.1)
        self.interval = interval
        self.cpu = thread_cpu_reader() if cpu_reader == "auto" else cpu_reader
        self.method = "thread_cpu" if self.cpu is not None else "frames"
        self._last_cpu: dict[int, float] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reset(time.monotonic(), time.process_time())

    def _reset(self, wall: float, cpu: float) -> None:
        # thread_cpu: CPU seconds per name; frames: busy ticks per name
        self.entries: Counter[str] = Counter()
        self.hot: Counter[str] = Counter()
        self.samples = 0
        self.busy = 0.0
        self.started_wall, self.started_cpu = wall, cpu

    def sample_once(self) -> None:
        me = threading.get_ident()
        self.samples += 1
        threads = {t.ident: t for t in threading.enumerate()} if self.cpu is not None else {}
        seen: set[int] = set()
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            if self.cpu is None:
                got = classify(frame)
                if got is not None:
                    self.busy += 1
                    self.entries[got[0]] += 1
                    self.hot[got[1]] += 1
                continue
            thread = threads.get(ident)
            nid = thread.native_id if thread is not None else None
            now = self.cpu(nid) if nid is not None else None
            if now is None:
                continue
            seen.add(nid)
            before = self._last_cpu.get(nid)
            self._last_cpu[nid] = now
            used = now - before if before is not None else 0.0
            if used <= 0:
                continue
            other = f"(Thread {thread.name}, kein TIM-Code)"
            got = classify(frame, check_wait=False) or (other, other)
            self.busy += used
            self.entries[got[0]] += used
            self.hot[got[1]] += used
        for gone in set(self._last_cpu) - seen:
            del self._last_cpu[gone]

    def summary(self, wall: float, cpu: float) -> dict[str, Any]:
        span = max(wall - self.started_wall, 1e-9)
        scale = span if self.method == "thread_cpu" else max(self.samples, 1)

        def table(counter: Counter[str]) -> list[dict[str, Any]]:
            return [{"name": k, "core_share": round(v / scale, 3)} for k, v in counter.most_common(TOP)]

        note = ("CPU je Thread seit dem letzten Tick, der Funktion zugeschlagen, in der er gerade steht (Stichprobe)."
                if self.method == "thread_cpu" else
                "Nur Stacks gezählt: ein Thread in time.sleep oder blockierendem C-Code zählt wie rechnend.")
        return {"version": VERSION, "method": self.method,
                "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "window_s": round(span, 1), "samples": self.samples,
                "process_cpu_core_share": round((cpu - self.started_cpu) / span, 3),
                "attributed_core_share": round(self.busy / scale, 3),
                "by_entry": table(self.entries), "by_hot_function": table(self.hot), "note": note}

    def flush(self) -> dict[str, Any]:
        wall, cpu = time.monotonic(), time.process_time()
        report = self.summary(wall, cpu)
        self._reset(wall, cpu)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
            tmp.replace(self.path)
        except OSError as error:
            log.warning("stack sampler write failed: %s", type(error).__name__)
        top = ", ".join(f"{e['name']} {e['core_share']:.2f}" for e in report["by_entry"][:5])
        log.info("stack sampler (%s): process %.2f cores, attributed %.2f; top: %s", report["method"],
                 report["process_cpu_core_share"], report["attributed_core_share"], top)
        return report

    def _run(self) -> None:
        next_flush = time.monotonic() + self.interval
        while not self._stop.wait(self.period):
            try:
                self.sample_once()
                if time.monotonic() >= next_flush:
                    next_flush = time.monotonic() + self.interval
                    self.flush()
            except Exception as error:  # noqa: BLE001 - a measurement must never stop the runtime
                _quiet_warning("stack sampler failed: %s", type(error).__name__)
        # The last report is written here, by the sampler thread itself: counters are only ever touched by this
        # thread, and the runtime's shutdown never waits on this file (Codex PR519 Nachprüfung).
        if self.samples:
            try:
                self.flush()
            except Exception as error:  # noqa: BLE001
                _quiet_warning("stack sampler last report failed: %s", type(error).__name__)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="tim-stack-sampler", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 0.5) -> None:
        """Ask the sampler to end; it writes its last report itself. Waits at most ``timeout`` and never writes here."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)


def _quiet_warning(message: str, *args: Any) -> None:
    try:
        log.warning(message, *args)
    except Exception:  # noqa: BLE001 - logging must not end the sampler
        pass


def start_from_env(path: Path = DEFAULT_PATH) -> StackSampler | None:
    """Start the sampler unless ``TIM_STACK_SAMPLER`` is ``0``, ``false``, ``off``, ``no`` or empty.

    Never raises: a sampler that cannot start (no thread left, broken library) only logs and returns ``None``.
    """
    if os.environ.get("TIM_STACK_SAMPLER", "1").strip().lower() in ("0", "false", "off", "no", ""):
        return None
    try:
        sampler = StackSampler(path)
        sampler.start()
        return sampler
    except Exception as error:  # noqa: BLE001 - a measurement must never stop the runtime start
        _quiet_warning("stack sampler not started: %s", type(error).__name__)
        return None
