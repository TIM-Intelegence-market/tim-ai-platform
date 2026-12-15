import json
import sys
import threading
import time

from src.operational import stack_sampler
from src.operational.stack_sampler import StackSampler, classify, start_from_env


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
    s = StackSampler(tmp_path / "p.json", hz=10, interval=999)
    s.samples, s.busy = 10, 7
    s.entries.update({"main:_orderflow_live_loop": 5, "x": 2})
    s.hot.update({"src.a:f": 7})
    report = s.flush()
    data = json.loads((tmp_path / "p.json").read_text())
    assert data == report
    assert data["tim_busy_core_share"] == 0.7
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
    assert s.samples >= 1
