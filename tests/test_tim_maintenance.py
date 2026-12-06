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


# --- P22/B5-01/B5-02: only a complete, contradiction-free verification is PASS -------------------------

FIXED_NOW = "2026-12-04T10:00:00+00:00"
ROTATION_OK = {"status": "NOT_NEEDED", "oversized_logs": []}
ROTATION_FAILED = {"status": "SAFE_STOP_FAILED", "oversized_logs": ["x.log"], "safe_stop": {"returncode": 1}}

NO_OPEN_GAPS = {
    "examined": 0, "closed": 0, "open_gap_count": 0,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "NO_OPEN_GAPS",
}
ONE_OPEN_GAP = {
    "examined": 1, "closed": 1, "open_gap_count": 1,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "VERIFIED",
}
ALL_CLOSED = {
    "examined": 3, "closed": 3, "open_gap_count": 3,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "VERIFIED",
}
GAP_LEFT = {
    "examined": 3, "closed": 1, "open_gap_count": 3,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "INCOMPLETE",
}
OVER_LIMIT = {
    "examined": 25, "closed": 25, "open_gap_count": 26,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "INCOMPLETE",
}
NOT_RUN = {
    "examined": 0, "closed": 0, "open_gap_count": 0,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "NOT_RUN",
}
NO_EXAMINED_KEY = {
    "closed": 0, "open_gap_count": 0,
    "maximum_gaps": 25, "maximum_trade_ids": 10_000, "verification_state": "NO_OPEN_GAPS",
}


def _run(monkeypatch, gaps, *, only: bool, rotation_returncode: int = 0, external=ROTATION_OK,
         lease_error: Exception | None = None):
    """Run ``run()`` with every side effect faked: no database, no subprocess, nothing written to data/."""
    written: list[dict] = []

    async def leases() -> int:
        if lease_error is not None:
            raise lease_error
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


def _expected(gaps, *, only: bool, status: str, rotation_returncode: int = 0, external=ROTATION_OK,
              lease_error: Exception | None = None) -> dict:
    report = {"timestamp": FIXED_NOW, "mode": "OBSERVE", "trading_actions": 0,
              "historical_gaps": "PRESERVED_FOR_OFFLINE_REVIEW",
              "security_findings": "PRESERVED_FOR_TARGETED_REVIEW"}
    if lease_error is not None:
        report["lease_recovery_error"] = type(lease_error).__name__
    else:
        report["expired_leases_released"] = 0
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


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
def test_no_open_gaps_is_pass_not_not_run(monkeypatch, only) -> None:
    code, report, written = _run(monkeypatch, NO_OPEN_GAPS, only=only)
    assert report == _expected(NO_OPEN_GAPS, only=only, status="PASS")
    assert code == 0
    assert written == [report]


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
def test_unexecuted_verification_is_not_run_not_pass(monkeypatch, only) -> None:
    code, report, _ = _run(monkeypatch, NOT_RUN, only=only)
    assert report == _expected(NOT_RUN, only=only, status="NOT_RUN")
    assert code == 2


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
@pytest.mark.parametrize("gaps", [ALL_CLOSED, ONE_OPEN_GAP], ids=["all_closed", "one_closed"])
def test_complete_verification_is_pass(monkeypatch, gaps, only) -> None:
    code, report, _ = _run(monkeypatch, gaps, only=only)
    assert report == _expected(gaps, only=only, status="PASS")
    assert code == 0


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
@pytest.mark.parametrize("gaps", [GAP_LEFT, OVER_LIMIT], ids=["gap_left", "over_limit"])
def test_incomplete_verification_is_attention(monkeypatch, gaps, only) -> None:
    code, report, _ = _run(monkeypatch, gaps, only=only)
    assert report == _expected(gaps, only=only, status="ATTENTION_REQUIRED")
    assert code == 2


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
def test_gap_verification_exception_is_attention(monkeypatch, only) -> None:
    code, report, _ = _run(monkeypatch, RuntimeError("db down"), only=only)
    assert "verified_current_gaps" not in report
    assert report == _expected(RuntimeError(), only=only, status="ATTENTION_REQUIRED")
    assert code == 2


def test_lease_error_is_attention_even_when_gaps_are_complete(monkeypatch) -> None:
    code, report, _ = _run(monkeypatch, ALL_CLOSED, only=False, lease_error=RuntimeError("lease db down"))
    assert report == _expected(ALL_CLOSED, only=False, status="ATTENTION_REQUIRED",
                               lease_error=RuntimeError())
    assert code == 2


@pytest.mark.parametrize("rotation_returncode, external", [(1, ROTATION_OK), (0, ROTATION_FAILED)],
                         ids=["cooperative_rotation_failed", "external_recovery_failed"])
def test_log_failure_is_attention_even_without_open_gaps(monkeypatch, rotation_returncode, external) -> None:
    code, report, _ = _run(monkeypatch, NO_OPEN_GAPS, only=False,
                           rotation_returncode=rotation_returncode, external=external)
    assert report == _expected(NO_OPEN_GAPS, only=False, status="ATTENTION_REQUIRED",
                               rotation_returncode=rotation_returncode, external=external)
    assert code == 2


@pytest.mark.parametrize("only", [True, False], ids=["gap_branch", "full_branch"])
def test_missing_examined_is_attention(monkeypatch, only) -> None:
    code, report, _ = _run(monkeypatch, NO_EXAMINED_KEY, only=only)
    assert report == _expected(NO_EXAMINED_KEY, only=only, status="ATTENTION_REQUIRED")
    assert code == 2


@pytest.mark.parametrize("gaps", [
    {"examined": True, "closed": True, "open_gap_count": True, "maximum_trade_ids": 10_000,
     "verification_state": "VERIFIED"},
    {"examined": 1, "closed": 1, "open_gap_count": 1, "maximum_trade_ids": 10_000,
     "verification_state": "UNKNOWN"},
    {"examined": 1, "closed": 0, "open_gap_count": 1, "maximum_trade_ids": 10_000,
     "verification_state": "VERIFIED"},
], ids=["booleans", "unknown_state", "contradictory_verified"])
def test_malformed_or_contradictory_verification_is_attention(gaps) -> None:
    assert tim_maintenance.maintenance_status({"verified_current_gaps": gaps}) == "ATTENTION_REQUIRED"


class _FakeDatabase:
    def __init__(self, *_args, **_kwargs) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _fake_store(monkeypatch, gap_count: int):
    class FakeSettings:
        database_url = "postgresql://test:test@127.0.0.1/test"
        symbol = "BTCUSDT"

    class FakeStore:
        def __init__(self, _database) -> None:
            self.gaps = [{"gap_id": f"g{index}"} for index in range(gap_count)]

        async def open_gaps(self, _symbol: str, *, limit: int, maximum_trade_ids: int | None = None):
            return self.gaps[:limit]

        async def resolve_gap(self, gap_id: str) -> bool:
            self.gaps = [gap for gap in self.gaps if gap["gap_id"] != gap_id]
            return True

    monkeypatch.setattr(tim_maintenance, "settings", FakeSettings)
    monkeypatch.setattr(tim_maintenance, "Database", _FakeDatabase)
    monkeypatch.setattr(tim_maintenance, "DurableIngestionStore", FakeStore)


@pytest.mark.parametrize("gap_count, state, examined, closed, open_count", [
    (0, "NO_OPEN_GAPS", 0, 0, 0),
    (1, "VERIFIED", 1, 1, 1),
    (26, "INCOMPLETE", 25, 25, 26),
])
def test_close_verified_recent_gaps_distinguishes_empty_one_and_over_limit(
    monkeypatch, gap_count, state, examined, closed, open_count,
) -> None:
    _fake_store(monkeypatch, gap_count)
    result = asyncio.run(tim_maintenance.close_verified_recent_gaps(maximum=25, maximum_trade_ids=10_000))
    assert result["verification_state"] == state
    assert result["examined"] == examined
    assert result["closed"] == closed
    assert result["open_gap_count"] == open_count


def test_store_cap_is_not_mistaken_for_complete_verification(monkeypatch) -> None:
    _fake_store(monkeypatch, 1_000)
    result = asyncio.run(tim_maintenance.close_verified_recent_gaps(maximum=1_000, maximum_trade_ids=10_000))
    assert result["verification_state"] == "INCOMPLETE"
    assert result["examined"] == result["closed"] == result["open_gap_count"] == 1_000


def test_filtered_out_open_gap_cannot_produce_pass(monkeypatch) -> None:
    _fake_store(monkeypatch, 0)
    class FilteredStore:
        def __init__(self, _database):
            pass

        async def open_gaps(self, _symbol, *, limit, maximum_trade_ids=None):
            return [] if maximum_trade_ids is not None else [{"gap_id": "large-or-invalid"}]

    monkeypatch.setattr(tim_maintenance, "DurableIngestionStore", FilteredStore)
    result = asyncio.run(tim_maintenance.close_verified_recent_gaps())
    assert result["verification_state"] == "INCOMPLETE"
    assert tim_maintenance.maintenance_status({"verified_current_gaps": result}) == "ATTENTION_REQUIRED"
