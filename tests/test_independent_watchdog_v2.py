import os

import pytest

from src.operational.watchdog import WatchdogThresholds, evaluate_watchdog, restartable_failures


def healthy_observation() -> dict:
    return {
        "runtime_running": True,
        "runtime_pid": 123,
        "collector_process_count": 1,
        "collector_pids": [123],
        "dashboard_healthy": True,
        "dashboard_status": 200,
        "collector_age_seconds": 5,
        "postgres_loopback_only": True,
        "postgres_listen_addresses": "localhost",
        "data_age_seconds": 5,
        "queue_oldest_age_seconds": None,
        "cursor_age_seconds": 5,
        "open_gap_count": 0,
        "oldest_gap_age_seconds": None,
        "disk_used_percent": 20,
        "largest_log_bytes": 100,
        "largest_log_path": "events.jsonl",
        "observe_only": True,
        "trading_action_count": 0,
    }


def test_watchdog_is_green_only_for_independently_healthy_observe_state() -> None:
    result = evaluate_watchdog(healthy_observation(), WatchdogThresholds())
    assert result["status"] == "GREEN"
    assert result["mode"] == "OBSERVE" and result["trading_actions"] == 0
    assert set(result["checks"]) == {
        "runtime_process", "single_collector", "dashboard", "collector_freshness", "postgres_listener", "data_age",
        "queue_age", "cursor_age", "gap_incidents", "disk_space", "log_growth", "observe_only",
        "trading_action_count",
    }


def test_watchdog_fails_closed_on_wildcard_listener_stale_cursor_or_action() -> None:
    observed = healthy_observation()
    observed.update(
        {
            "postgres_loopback_only": False,
            "postgres_listen_addresses": "*",
            "cursor_age_seconds": 1_000,
            "trading_action_count": 1,
        }
    )
    result = evaluate_watchdog(observed, WatchdogThresholds())
    assert result["status"] == "RED"
    assert result["checks"]["postgres_listener"]["status"] == "RED"
    assert result["checks"]["cursor_age"]["status"] == "RED"
    assert result["checks"]["trading_action_count"]["status"] == "RED"


def test_watchdog_rejects_multiple_collectors() -> None:
    observed = healthy_observation()
    observed.update({"collector_process_count": 2, "collector_pids": [123, 456]})
    result = evaluate_watchdog(observed, WatchdogThresholds())
    assert result["status"] == "RED"
    assert result["checks"]["single_collector"]["status"] == "RED"


def test_new_gap_warns_then_ages_to_critical() -> None:
    observed = healthy_observation()
    observed.update({"open_gap_count": 1, "oldest_gap_age_seconds": 10})
    assert evaluate_watchdog(observed, WatchdogThresholds())["status"] == "YELLOW"
    observed["oldest_gap_age_seconds"] = 1_000
    assert evaluate_watchdog(observed, WatchdogThresholds())["status"] == "RED"


def test_only_runtime_failures_are_restart_eligible() -> None:
    observed = healthy_observation()
    observed.update({"open_gap_count": 1, "oldest_gap_age_seconds": 1_000, "largest_log_bytes": 99_000_000})
    report = evaluate_watchdog(observed, WatchdogThresholds())
    assert report["status"] == "RED"
    assert restartable_failures(report) == ()
    observed["cursor_age_seconds"] = 1_000
    assert restartable_failures(evaluate_watchdog(observed, WatchdogThresholds())) == ("cursor_age",)


# P33: queue.jsonl and the other managed logs rotate at RotationPolicy.max_bytes (10 MiB, in the writer and in
# tim_log_maintenance). The watchdog warned from 8 MiB on, so every healthy log was YELLOW for part of each cycle
# (9.0 MB queue.jsonl). log_growth must warn only when a log is past its rotation size, i.e. rotation is overdue.
def _log_growth(size: int) -> str:
    observed = healthy_observation()
    observed.update({"largest_log_bytes": size, "largest_log_path": "data/operational/queue.jsonl"})
    return evaluate_watchdog(observed, WatchdogThresholds())["checks"]["log_growth"]["status"]


def test_log_below_its_rotation_size_is_not_a_warning() -> None:
    from src.operational.logging import RotationPolicy
    assert _log_growth(9_000_000) == "GREEN"                         # the 9.0 MB queue.jsonl of the finding
    assert _log_growth(RotationPolicy().max_bytes) == "GREEN"        # at the rotation size itself


def test_log_well_past_its_rotation_size_is_a_warning() -> None:
    from src.operational.logging import RotationPolicy
    assert WatchdogThresholds().log_warning_bytes > RotationPolicy().max_bytes
    assert _log_growth(WatchdogThresholds().log_warning_bytes + 1) == "YELLOW"
    assert _log_growth(99_000_000) == "YELLOW"


# P32-F "Wächter blind": under load the database probe timed out and every database check showed value null with
# its normal reason; the error type was collected but never reached a check (and so never watchdog.jsonl), and an
# empty queue_age even stayed GREEN. A failed probe must name itself in the database checks and fail closed.
DATABASE_CHECKS = ("collector_freshness", "postgres_listener", "data_age", "queue_age", "cursor_age",
                   "gap_incidents", "trading_action_count")


def blind_observation() -> dict:
    observed = healthy_observation()
    for key in ("collector_age_seconds", "postgres_listen_addresses", "data_age_seconds", "queue_oldest_age_seconds",
                "cursor_age_seconds", "open_gap_count", "oldest_gap_age_seconds"):
        observed.pop(key)
    observed.update(database_healthy=False, database_error_type="TimeoutError", database_seconds=30.04,
                    postgres_loopback_only=False, trading_action_count=None)
    return observed


def test_a_failed_database_probe_names_itself_in_every_database_check() -> None:
    checks = evaluate_watchdog(blind_observation(), WatchdogThresholds())["checks"]
    for name in DATABASE_CHECKS:
        assert checks[name]["status"] == "RED", name
        assert "database probe failed (TimeoutError after 30.0 s)" in checks[name]["reason"], name
    assert "database probe" not in checks["disk_space"]["reason"]


def test_an_unknown_queue_is_not_an_empty_queue() -> None:
    assert evaluate_watchdog(blind_observation(), WatchdogThresholds())["checks"]["queue_age"]["status"] == "RED"
    assert evaluate_watchdog(healthy_observation(), WatchdogThresholds())["checks"]["queue_age"]["status"] == "GREEN"


def test_healthy_database_checks_keep_their_reason() -> None:
    checks = evaluate_watchdog(healthy_observation(), WatchdogThresholds())["checks"]
    assert all("database probe failed" not in checks[name]["reason"] for name in DATABASE_CHECKS)


def test_the_database_probe_reports_its_error_and_duration(monkeypatch, tmp_path) -> None:
    import asyncio

    from src.operational import watchdog as module

    class Hanging:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def connect(self) -> None:
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            pass

    monkeypatch.setattr(module, "Database", Hanging)
    observed = asyncio.run(module.IndependentWatchdog(tmp_path, "postgresql:///x")._database())
    assert observed["database_healthy"] is False and observed["database_error_type"] == "TimeoutError"
    assert isinstance(observed["database_seconds"], float) and observed["database_seconds"] >= 0


def test_old_market_data_are_never_called_live() -> None:
    """Review of 26.12.2026: a cursor 45 s old and trades that reached TIM 61 s late looked like live data.

    The checks themselves keep their bounds: they restart the runtime and hold the diagnosis (180 s)."""
    def seen(stored, traded, cursor):
        report = evaluate_watchdog({**healthy_observation(), "data_age_seconds": stored, "market_age_seconds": traded,
                                    "cursor_age_seconds": cursor}, WatchdogThresholds())
        assert report["checks"]["data_age"]["value"] == stored
        return report["realtime"]["status"], report["status"]

    assert seen(1.0, 1.2, 1.0) == ("LIVE", "GREEN")
    assert seen(45.0, 45.2, 45.0) == ("DELAYED", "GREEN")
    assert seen(0.5, 61.0, 0.5) == ("DELAYED", "GREEN")
    assert seen(181.0, 181.0, 181.0) == ("DELAYED", "RED")
    assert seen(None, None, None) == ("UNKNOWN", "RED")



# 26. and 27.12.2026: under overload `timctl status` needed more than its 10 s. That counted as "TIM is not running", and
# the watchdog restarted a TIM whose dashboard answered and whose trades were seconds old (once 8 minutes without data).
def _runtime_probe(monkeypatch, tmp_path, script: str, hang_until=None, ps: str | None = "") -> dict:
    import asyncio

    from src.operational import watchdog as module

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/timctl").write_text(script, encoding="utf-8")
    original, spawn = asyncio.wait_for, asyncio.create_subprocess_exec

    async def time_out_once_it_runs(task, timeout):
        if timeout != 10:  # only the status probe has 10 s
            return await original(task, timeout)
        while not (hang_until.exists() and hang_until.read_text()):
            await asyncio.sleep(0.05)
        return await original(task, 0.1)

    async def listed(program, *arguments, **options):
        if program == "/bin/ps":
            program, arguments = ("/bin/false", ()) if ps is None else ("/bin/echo", (ps,))
        return await spawn(program, *arguments, **options)

    if hang_until is not None:
        monkeypatch.setattr(module.asyncio, "wait_for", time_out_once_it_runs)
    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", listed)
    return asyncio.run(module.IndependentWatchdog(tmp_path, "postgresql:///x")._runtime())


def _with(**facts) -> dict:
    return evaluate_watchdog({**healthy_observation(), **facts}, WatchdogThresholds())


def test_a_status_probe_without_an_answer_is_shown_but_restarts_nothing(monkeypatch, tmp_path) -> None:
    pid_file = tmp_path / "pid"
    script = f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n"
    probe = _runtime_probe(monkeypatch, tmp_path, script, hang_until=pid_file)
    assert probe["runtime_running"] is None and probe["runtime_probe_error"] == "TimeoutError"
    with pytest.raises(ProcessLookupError):  # the probe is not left behind
        os.kill(int(pid_file.read_text()), 0)
    report = _with(runtime_running=None, runtime_probe_error="TimeoutError")
    check = report["checks"]["runtime_process"]
    assert report["status"] == check["status"] == "RED" and check["value"] == "UNKNOWN" and "TimeoutError" in check["reason"]
    assert restartable_failures(report) == ()


@pytest.mark.parametrize("script", ["print('{\"status\": \"BLOCKED\"}'); raise SystemExit(2)", "print('no json')", "print('[]')",
                                    "print('{\"service\": {}}')", "print('{\"service\": {\"loaded\": true}}')"])
def test_a_blocked_or_unreadable_answer_is_unknown_too(monkeypatch, tmp_path, script: str) -> None:
    probe = _runtime_probe(monkeypatch, tmp_path, script)
    assert probe["runtime_running"] is None and probe["runtime_probe_error"]


STOPPED = "print('{\"service\": {\"loaded\": false, \"state\": \"STOPPED\", \"pid\": null}}')"


def test_stopped_is_not_believed_while_the_process_runs(monkeypatch, tmp_path) -> None:
    probe = _runtime_probe(monkeypatch, tmp_path, STOPPED, ps=f"123 python {tmp_path / 'main.py'}")
    assert probe["collector_pids"] == [123] and probe["runtime_running"] is None and probe["runtime_probe_error"]


def test_stopped_is_not_believed_without_a_process_list(monkeypatch, tmp_path) -> None:
    probe = _runtime_probe(monkeypatch, tmp_path, STOPPED, ps=None)
    assert probe["collector_pids"] == [] and probe["runtime_running"] is None and probe["runtime_probe_error"]


def test_a_stopped_service_is_still_restarted(monkeypatch, tmp_path) -> None:
    probe = _runtime_probe(monkeypatch, tmp_path, STOPPED)
    assert probe["runtime_running"] is False and probe["runtime_probe_error"] is None
    assert restartable_failures(_with(runtime_running=False)) == ("runtime_process",)


def test_a_dead_runtime_is_restarted_even_when_the_status_probe_hangs() -> None:
    dead = {"runtime_running": None, "runtime_probe_error": "TimeoutError", "dashboard_healthy": False, "dashboard_status": "UNAVAILABLE"}
    assert restartable_failures(_with(**dead)) == ("dashboard",)
    assert restartable_failures(_with(**dead, data_age_seconds=200)) == ("dashboard", "data_age")
