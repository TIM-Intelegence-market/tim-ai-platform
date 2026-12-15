import json
import sys
import threading
import time

from src.operational import stack_sampler
from src.operational.stack_sampler import StackSampler, classify, start_from_env, thread_cpu_reader


def _busy(stop: threading.Event) -> None:
    x = 0
    while not stop.is_set():
        x += 1


def _waiting(stop: threading.Event) -> None:
    stop.wait()


def _frame_of(thread: threading.Thread):
    return sys._current_frames()[thread.ident]


def test_waiting_thread_is_idle():
    stop = threading.Event()
    busy = threading.Thread(target=_busy, args=(stop,), daemon=True)
    idle = threading.Thread(target=_waiting, args=(stop,), daemon=True)
    busy.start(), idle.start()
    try:
        time.sleep(0.05)
        assert classify(_frame_of(idle)) is None
    finally:
        stop.set()


def test_classify_names_main_loop_and_callee(monkeypatch, tmp_path):
    root = tmp_path
    (root / "src" / "dashboard").mkdir(parents=True)
    main_py = root / "main.py"
    mod = root / "src" / "dashboard" / "heavy.py"
    mod.write_text("def compute(cb):\n    return cb()\n")
    main_py.write_text("def _footprint_loop(fn, cb):\n    return fn(cb)\n")
    monkeypatch.setattr(stack_sampler, "_ROOT", root.resolve())
    ns_mod: dict = {}
    exec(compile(mod.read_text(), str(mod), "exec"), ns_mod)
    ns_main: dict = {}
    exec(compile(main_py.read_text(), str(main_py), "exec"), ns_main)
    got = ns_main["_footprint_loop"](ns_mod["compute"], lambda: classify(sys._getframe(1)))
    # the lambda's caller frame is compute() inside main's loop
    assert got == ("main:_footprint_loop > src.dashboard.heavy:compute", "src.dashboard.heavy:compute")


def test_non_tim_stack_is_ignored():
    assert classify(sys._getframe()) is None  # this test file lies under tests/, not src/


def test_summary_and_flush_write_json(tmp_path):
    s = StackSampler(tmp_path / "p.json", hz=10, interval=999, cpu_reader=None)
    s.samples, s.busy = 10, 7
    s.entries.update({"main:_orderflow_live_loop": 5, "x": 2})
    s.hot.update({"src.a:f": 7})
    report = s.flush()
    data = json.loads((tmp_path / "p.json").read_text())
    assert data == report
    assert data["attributed_core_share"] == 0.7
    assert data["by_entry"][0] == {"name": "main:_orderflow_live_loop", "core_share": 0.5}
    assert s.samples == 0 and not s.entries  # window starts fresh


def test_switch_off(monkeypatch, tmp_path):
    monkeypatch.setenv("TIM_STACK_SAMPLER", "0")
    assert start_from_env(tmp_path / "p.json") is None


def test_runs_in_background_and_stops(monkeypatch, tmp_path):
    monkeypatch.delenv("TIM_STACK_SAMPLER", raising=False)
    s = start_from_env(tmp_path / "p.json")
    assert s is not None
    time.sleep(0.5)
    s.stop()
    assert not s._thread.is_alive()


def _load_fake_module(monkeypatch, tmp_path, source: str) -> dict:
    """A module that lives under a fake TIM root ``src/``, so the sampler counts it as TIM code."""
    (tmp_path / "src").mkdir(exist_ok=True)
    mod = tmp_path / "src" / "fake_work.py"
    mod.write_text(source)
    monkeypatch.setattr(stack_sampler, "_ROOT", tmp_path.resolve())
    stack_sampler._MODULES.clear()
    ns: dict = {}
    exec(compile(source, str(mod), "exec"), ns)
    return ns


FAKE = """
import time

def pause(stop):
    while not stop.is_set():
        time.sleep(0.01)

def spin(stop):
    x = 0
    while not stop.is_set():
        x += 1
"""


def test_thread_cpu_reader_available_on_this_system():
    assert thread_cpu_reader() is not None  # Linux CI and macOS both offer per-thread CPU time


def test_sleeping_tim_thread_gets_no_cpu_but_spinning_one_does(monkeypatch, tmp_path):
    # Codex P-neu PR519 finding 2: time.sleep has no Python frame of its own; frames alone would count it as work.
    ns = _load_fake_module(monkeypatch, tmp_path, FAKE)
    stop = threading.Event()
    sleeper = threading.Thread(target=ns["pause"], args=(stop,), daemon=True)
    spinner = threading.Thread(target=ns["spin"], args=(stop,), daemon=True)
    sleeper.start(), spinner.start()
    s = StackSampler(tmp_path / "p.json")
    assert s.method == "thread_cpu"
    try:
        for _ in range(15):
            s.sample_once()
            time.sleep(0.05)
    finally:
        stop.set()
    assert s.hot["src.fake_work:spin"] > 0.2
    assert s.hot.get("src.fake_work:pause", 0.0) < 0.05


def test_start_failure_never_raises(monkeypatch, tmp_path):
    # Codex P-neu PR519 finding 1: a thread that cannot start must not abort the runtime start.
    monkeypatch.delenv("TIM_STACK_SAMPLER", raising=False)

    def broken(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", broken)
    assert start_from_env(tmp_path / "p.json") is None


def test_stop_writes_a_last_report(monkeypatch, tmp_path):
    monkeypatch.delenv("TIM_STACK_SAMPLER", raising=False)
    s = start_from_env(tmp_path / "p.json")
    assert s is not None
    time.sleep(0.5)
    s.stop()
    data = json.loads((tmp_path / "p.json").read_text())
    assert data["version"] == "stack-sampler/2" and data["samples"] >= 1


def test_stop_on_timeout_never_flushes_from_the_caller(monkeypatch, tmp_path):
    # Codex P-neu PR519 Nachprüfung: stop() must not touch counters or the file while the sampler thread still runs.
    monkeypatch.delenv("TIM_STACK_SAMPLER", raising=False)
    s = StackSampler(tmp_path / "p.json", hz=50, interval=999)
    gate = threading.Event()
    callers: list[str] = []
    real_flush = s.flush

    def slow_sample():
        s.samples += 1
        gate.wait(2)

    def tracking_flush():
        callers.append(threading.current_thread().name)
        return real_flush()

    monkeypatch.setattr(s, "sample_once", slow_sample)
    monkeypatch.setattr(s, "flush", tracking_flush)
    s.start()
    time.sleep(0.1)
    s.stop(timeout=0.01)   # the sampler is stuck in sample_once
    assert callers == []
    gate.set()
    s._thread.join(2)
    assert callers == ["tim-stack-sampler"]   # the last report came from the sampler thread itself
