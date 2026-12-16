"""scripts/tim_server_health.py: thresholds of task package P6, worst check wins."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import tim_server_health as health
from tests.test_tim_db_backup import make_dump

UTC = timezone.utc
NOW = datetime(2026, 10, 5, 12, 30, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("output", "status"),
    [
        ("ActiveState=active\nSubState=running\n", "GREEN"),
        ("ActiveState=activating\nSubState=auto-restart\n", "AMBER"),
        ("ActiveState=failed\nSubState=failed\n", "RED"),
        (None, "RED"),
    ],
)
def test_runtime_check(output, status) -> None:
    assert health.runtime_check(output)["status"] == status


def test_candle_freshness_counts_from_candle_close() -> None:
    assert health.candle_freshness_check(NOW - timedelta(seconds=200), NOW)["status"] == "GREEN"
    assert health.candle_freshness_check(NOW - timedelta(seconds=241), NOW)["status"] == "RED"
    assert health.candle_freshness_check(None, NOW)["status"] == "RED"


def test_gap_check_ignores_the_settling_minutes_and_reports_missing_ones() -> None:
    start, end = health.gap_window(NOW)
    assert end == datetime(2026, 10, 5, 12, 28, tzinfo=UTC) and end - start == timedelta(minutes=60)
    every = {start + timedelta(minutes=offset) for offset in range(60)}
    assert health.gap_check(every, start, end)["status"] == "GREEN"
    missing = every - {start + timedelta(minutes=7)}
    result = health.gap_check(missing, start, end)
    assert result["status"] == "RED" and result["missing"] == 1
    assert result["first_missing"] == [(start + timedelta(minutes=7)).isoformat()]


def test_disk_thresholds(monkeypatch) -> None:
    class Usage:
        def __init__(self, used):
            self.total, self.used, self.free = 100, used, 100 - used

    for used, status in ((50, "GREEN"), (85, "AMBER"), (95, "RED")):
        monkeypatch.setattr(health.shutil, "disk_usage", lambda path, used=used: Usage(used))
        assert health.disk_check(Path("/")) ["status"] == status


def test_time_sync_check() -> None:
    assert health.time_sync_check("yes\n")["status"] == "GREEN"
    assert health.time_sync_check("no\n")["status"] == "RED"
    assert health.time_sync_check(None)["status"] == "RED"


def test_backup_check_age(tmp_path: Path) -> None:
    assert health.backup_check(tmp_path, NOW)["status"] == "RED"
    make_dump(tmp_path, NOW - timedelta(hours=30))
    assert health.backup_check(tmp_path, NOW)["status"] == "RED"
    make_dump(tmp_path, NOW - timedelta(hours=2))
    assert health.backup_check(tmp_path, NOW)["status"] == "GREEN"


def test_overall_is_the_worst_check() -> None:
    assert health.overall({"a": {"status": "GREEN"}, "b": {"status": "AMBER"}}) == "AMBER"
    assert health.overall({"a": {"status": "RED"}, "b": {"status": "AMBER"}}) == "RED"
    assert health.overall({}) == "RED"


def test_not_applicable_checks_do_not_count_towards_overall() -> None:
    na = {"status": health.NOT_APPLICABLE}
    assert health.overall({"a": {"status": "GREEN"}, "time_sync": na}) == "GREEN"
    assert health.overall({"a": {"status": "RED"}, "time_sync": na}) == "RED"
    assert health.overall({"time_sync": na}) == "RED"  # nothing measured is never healthy


def test_time_sync_is_not_applicable_on_macos(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(health.sys, "platform", "darwin")
    monkeypatch.setattr(health, "command_output", lambda command: None)
    monkeypatch.setenv("TIM_DATABASE_SECRET_PROVIDER", "file")
    monkeypatch.setenv("TIM_DATABASE_SECRET_FILE", str(tmp_path / "missing"))
    report = health.collect(tmp_path, tmp_path)
    assert report["checks"]["time_sync"]["status"] == health.NOT_APPLICABLE


def test_unreachable_database_is_red_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TIM_DATABASE_SECRET_PROVIDER", "file")
    monkeypatch.setenv("TIM_DATABASE_SECRET_FILE", str(tmp_path / "missing"))
    monkeypatch.setattr(health, "command_output", lambda command: None)
    report = health.collect(tmp_path, tmp_path)
    assert report["status"] == "RED"
    assert report["checks"]["candle_freshness"]["reason"].startswith("database unavailable")
    assert report["trading_actions"] == 0


def test_backup_check_reports_unreadable_directory(monkeypatch, tmp_path) -> None:
    from scripts import tim_db_backup

    def denied(directory):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tim_db_backup, "dumps", denied)
    result = health.backup_check(tmp_path, health.datetime.now(health.UTC))
    assert result["status"] == "RED" and "unreadable" in result["reason"]


def test_offsite_check_reds_after_36_hours_without_a_pass(tmp_path: Path) -> None:
    import json

    report = tmp_path / "backup_offsite.json"
    assert health.offsite_check(report, NOW)["status"] == "RED"            # no report at all
    report.write_text("{broken", encoding="utf-8")
    assert "unreadable" in health.offsite_check(report, NOW)["reason"]
    passed = (NOW - timedelta(hours=10)).isoformat()
    report.write_text(json.dumps({"status": "PASS", "completed_at": passed}), encoding="utf-8")
    assert health.offsite_check(report, NOW)["status"] == "GREEN"
    # one failed night after a pass 10 h ago is still GREEN, but the failure is shown
    report.write_text(json.dumps({"status": "FAIL", "reason": "OffsiteError: login", "last_pass_at": passed}),
                      encoding="utf-8")
    result = health.offsite_check(report, NOW)
    assert result["status"] == "GREEN" and result["last_status"] == "FAIL" and "login" in result["last_reason"]
    old = (NOW - timedelta(hours=37)).isoformat()
    report.write_text(json.dumps({"status": "FAIL", "reason": "x", "last_pass_at": old}), encoding="utf-8")
    assert health.offsite_check(report, NOW)["status"] == "RED"
    report.write_text(json.dumps({"status": "FAIL", "reason": "x"}), encoding="utf-8")   # never passed
    assert health.offsite_check(report, NOW)["reason"] == "no successful offsite upload recorded"


def test_offsite_check_only_counts_on_the_mac(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(health, "command_output", lambda command: None)
    monkeypatch.setattr(health, "OFFSITE_REPORT_PATH", tmp_path / "missing.json")
    monkeypatch.setenv("TIM_DATABASE_SECRET_PROVIDER", "file")
    monkeypatch.setenv("TIM_DATABASE_SECRET_FILE", str(tmp_path / "missing"))
    monkeypatch.setattr(health.sys, "platform", "linux")
    assert health.collect(tmp_path, tmp_path)["checks"]["offsite"]["status"] == health.NOT_APPLICABLE
    monkeypatch.setattr(health.sys, "platform", "darwin")
    assert health.collect(tmp_path, tmp_path)["checks"]["offsite"]["status"] == "RED"
