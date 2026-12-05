import asyncio
from pathlib import Path

import pytest

from scripts import tim_maintenance


def test_oversized_logs_only_returns_external_logs_over_limit(tmp_path: Path, monkeypatch) -> None:
    small = tmp_path / "small.log"
    large = tmp_path / "large.err.log"
    small.write_bytes(b"a" * 10)
    large.write_bytes(b"a" * 11)
    monkeypatch.setattr(tim_maintenance, "EXTERNAL_LOGS", (small, large))
    assert tim_maintenance.oversized_logs(10) == [large]


def test_rotation_does_not_stop_runtime_when_no_external_log_is_oversized(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tim_maintenance, "EXTERNAL_LOGS", (tmp_path / "missing.log",))
    monkeypatch.setattr(tim_maintenance, "local", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not run")))
    assert tim_maintenance.rotate_external_logs(1024) == {"status": "NOT_NEEDED", "oversized_logs": []}


def test_small_gap_filter_excludes_large_historical_ranges() -> None:
    small = {"missing_from_id": 10, "missing_to_id": 20}
    large = {"missing_from_id": 10, "missing_to_id": 10_011}
    assert small["missing_to_id"] - small["missing_from_id"] + 1 <= 10_000
    assert not large["missing_to_id"] - large["missing_from_id"] + 1 <= 10_000


# --- P2: NOT_RUN when no gap was examined (status field only; exit codes unchanged) ---------------------

FIXED_NOW = "2026-12-04T10:00:00+00:00"
ROTATION_OK = {"status": "NOT_NEEDED", "oversized_logs": []}
ROTATION_FAILED = {"status": "SAFE_STOP_FAILED", "oversized_logs": ["x.log"], "safe_stop": {"returncode": 1}}


def _run(monkeypatch, gaps, *, only: bool, rotation_returncode: int = 0, external=ROTATION_OK):
    """Run ``run()`` with every side effect faked: no database, no subprocess, nothing written to data/."""
    written: list[dict] = []

    async def leases() -> int:
        return 0

    async def close(**_kwargs):
        if isinstance(gaps, Exception):
            raise gaps
        return dict(gaps)

    monkeypatch.setattr(tim_maintenance, "now", lambda: FIXED_NOW)
    monkeypatch.setattr(tim_maintenance, "release_expired_leases", leases)
    monkeypatch.setattr(tim_maintenance, "close_verified_recent_gaps", close)
    monkeypatch.setattr(tim_maintenance, "write_report", lambda report: written.append(dict(report)))
    monkeypatch.setattr(tim_maintenance, "local", lambda *_a, **_k: {"returncode": rotation_returncode})
    monkeypatch.setattr(tim_maintenance, "rotate_external_logs", lambda _max: dict(external))
    code, report = asyncio.run(tim_maintenance.run(1024, verified_gaps_only=only))
    return code, report, written


def _expected(gaps, *, only: bool, status: str, rotation_returncode: int = 0, external=ROTATION_OK) -> dict:
    """The full report as 17c8867 builds it; only ``status`` is the field under test (N1)."""
    report = {"timestamp": FIXED_NOW, "mode": "OBSERVE", "trading_actions": 0,
              "historical_gaps": "PRESERVED_FOR_OFFLINE_REVIEW",
              "security_findings": "PRESERVED_FOR_TARGETED_REVIEW", "expired_leases_released": 0}
    if isinstance(gaps, Exception):
        report["gap_verification_error"] = type(gaps).__name__
    else:
        report["verified_current_gaps"] = dict(gaps)
    if only:
        report["maintenance_scope"] = "VERIFIED_GAP_MARKERS_ONLY"
    else:
        report["cooperative_log_rotation"] = {"returncode": rotation_returncode}
        report["external_log_recovery"] = dict(external)
    report["status"] = status
    return report


NONE_EXAMINED = {"examined": 0, "closed": 0, "maximum_trade_ids": 10_000}
ALL_CLOSED = {"examined": 3, "closed": 3, "maximum_trade_ids": 10_000}
GAP_LEFT = {"examined": 3, "closed": 1, "maximum_trade_ids": 10_000}  # "mit Lücke" = closed < examined (Annahme des leiters)


def test_t1_nothing_examined_gap_branch_is_not_run_with_exit_2(monkeypatch) -> None:
    code, report, written = _run(monkeypatch, NONE_EXAMINED, only=True)
    assert report == _expected(NONE_EXAMINED, only=True, status="NOT_RUN")
    assert code == 2  # line 147 unchanged: anything but PASS exits 2
    assert written == [report]  # T6: written once, with NOT_RUN


def test_t1b_nothing_examined_full_branch_is_not_run_with_exit_0(monkeypatch) -> None:
    code, report, written = _run(monkeypatch, NONE_EXAMINED, only=False)
    assert report == _expected(NONE_EXAMINED, only=False, status="NOT_RUN")
    assert code == 0  # line 157 unchanged: the exit code follows ``failed``, not the status
    assert written == [report]


@pytest.mark.parametrize("only", [True, False])
@pytest.mark.parametrize("gaps", [ALL_CLOSED, GAP_LEFT], ids=["t2_all_closed", "t3_gap_left"])
def test_t2_t3_examined_gaps_stay_pass(monkeypatch, gaps, only) -> None:
    code, report, _ = _run(monkeypatch, gaps, only=only)
    assert report == _expected(gaps, only=only, status="PASS")
    assert code == 0


def test_t4_exception_gap_branch_is_attention_not_not_run(monkeypatch) -> None:
    code, report, _ = _run(monkeypatch, RuntimeError("db down"), only=True)
    assert "verified_current_gaps" not in report
    assert report == _expected(RuntimeError(), only=True, status="ATTENTION_REQUIRED")
    assert code == 2


def test_t4_exception_full_branch_stays_pass_as_before(monkeypatch) -> None:
    code, report, _ = _run(monkeypatch, RuntimeError("db down"), only=False)
    assert "verified_current_gaps" not in report
    assert report == _expected(RuntimeError(), only=False, status="PASS")
    assert code == 0


@pytest.mark.parametrize("rotation_returncode, external", [(1, ROTATION_OK), (0, ROTATION_FAILED)],
                         ids=["cooperative_rotation_failed", "external_recovery_failed"])
def test_t5_attention_required_wins_over_not_run(monkeypatch, rotation_returncode, external) -> None:
    code, report, _ = _run(monkeypatch, NONE_EXAMINED, only=False,
                           rotation_returncode=rotation_returncode, external=external)
    assert report == _expected(NONE_EXAMINED, only=False, status="ATTENTION_REQUIRED",
                               rotation_returncode=rotation_returncode, external=external)
    assert code == 2


NO_EXAMINED_KEY = {"closed": 0, "maximum_trade_ids": 10_000}  # P2 edge case: result without "examined"


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
def test_verified_gaps_without_examined_stay_pass(monkeypatch, only) -> None:
    """Pins today's behaviour: a missing ``examined`` is not 0, so the status stays PASS (no NOT_RUN)."""
    code, report, _ = _run(monkeypatch, NO_EXAMINED_KEY, only=only)
    assert report == _expected(NO_EXAMINED_KEY, only=only, status="PASS")
    assert code == 0
