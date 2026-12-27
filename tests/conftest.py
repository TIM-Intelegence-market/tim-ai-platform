from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

import asyncpg
import pytest

from src.database.safety import DatabaseSafetyError, require_safe_test_database


def _dsn(args: tuple[object, ...], kwargs: dict[str, object]) -> str:
    value = args[0] if args else kwargs.get("dsn")
    if not isinstance(value, str):
        raise DatabaseSafetyError("tests must use an explicit PostgreSQL DSN")
    # asyncpg gives target kwargs precedence over the validated DSN. Keep one
    # source of truth, including for matching, empty, or multi-host overrides.
    if any(kwargs.get(key) is not None for key in ("host", "port", "database")):
        raise DatabaseSafetyError("test database target overrides are forbidden; use only the explicit DSN")
    for key in ("user", "password"):
        supplied = kwargs.get(key)
        if isinstance(supplied, str) and any(ord(char) < 32 or ord(char) == 127 for char in supplied):
            raise DatabaseSafetyError("test database credential overrides contain control characters")
    # Startup parameters are appended to the wire message after user/database.
    # A second database field (or embedded NUL) can evade a DSN-only check.
    settings = kwargs.get("server_settings")
    if settings is not None and settings != {} and settings != {"default_transaction_read_only": "on"}:
        raise DatabaseSafetyError("test database server_settings are restricted to read-only mode")
    return value


def _install_database_isolation(monkeypatch: pytest.MonkeyPatch):
    original_connect = asyncpg.connect
    original_create_pool = asyncpg.create_pool

    async def safe_connect(*args, **kwargs):
        require_safe_test_database(_dsn(args, kwargs))
        return await original_connect(*args, **kwargs)

    def safe_create_pool(*args, **kwargs):
        require_safe_test_database(_dsn(args, kwargs))
        return original_create_pool(*args, **kwargs)

    monkeypatch.setattr(asyncpg, "connect", safe_connect)
    monkeypatch.setattr(asyncpg, "create_pool", safe_create_pool)
    # Public aliases and pool reconnects converge here before asyncpg parses
    # configuration, reads credential files, resolves DNS, or opens a socket.
    connect_utils = getattr(asyncpg, "connect_utils", None)
    if connect_utils is not None:
        original_internal_connect = connect_utils._connect

        async def safe_internal_connect(*args, **kwargs):
            require_safe_test_database(_dsn(args, kwargs))
            return await original_internal_connect(*args, **kwargs)

        monkeypatch.setattr(connect_utils, "_connect", safe_internal_connect)


def pytest_configure(config):
    """Protect collection/imports and session fixtures, not only test bodies."""
    patch = pytest.MonkeyPatch()
    config._tim_database_patch = patch
    patch.setenv("TIM_RUNTIME_ENV", "test")
    patch.setenv("TIM_DATABASE_SECRET_PROVIDER", "url-env")
    patch.setenv("TIM_ALLOW_DATABASE_URL_ENV_FOR_TESTS", "true")
    _install_database_isolation(patch)


def pytest_unconfigure(config):
    patch = getattr(config, "_tim_database_patch", None)
    if patch is not None:
        patch.undo()


@pytest.fixture(autouse=True)
def desk_now_file_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """The market read file for the Bitunix bot is never written to the real home folder from a test."""
    monkeypatch.setenv("TIM_DESK_NOW_FILE", str(tmp_path / "desk_now.json"))


@pytest.fixture(autouse=True)
def liquidation_records_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """No test reads the real liquidation record of the Mac: it grows every day and slowed a chart test into its timeout."""
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "no-liquidation-record"))


@pytest.fixture(autouse=True)
def enforce_database_isolation(monkeypatch: pytest.MonkeyPatch):
    """Reapply around test-local fakes while retaining the session guard."""
    _install_database_isolation(monkeypatch)


# Parallel runs (pytest-xdist, used in CI):
# - Every module that talks to the shared PostgreSQL test database runs on one worker, so two workers
#   never touch the same tables at the same time (mark xdist_group, needs `--dist loadgroup`).
# - Modules that scan the real repository or its runtime files get the mark `serial`. They expect no
#   other process to write there during the scan; CI runs them in a second, non-parallel step.
# Without xdist both marks change nothing.
_POSTGRES_GROUP = "postgres-test-db"
_POSTGRES_HINT = "TIM_DURABLE_TEST_DATABASE_URL"
_SERIAL_DIRS = ("tim_manager", "graph_mcp")
_SERIAL_HINTS = ("scan_project", "refresh_runtime_readonly")


def _module_text(path, cache: dict) -> str:
    if path not in cache:
        try:
            cache[path] = path.read_text(encoding="utf-8")
        except OSError:
            cache[path] = ""
    return cache[path]


# tryfirst: xdist reads the group mark in its own collection hook, so the mark must already be set.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    tests_root = Path(__file__).resolve().parent
    cache: dict = {}
    for item in items:
        text = _module_text(item.path, cache)
        if _POSTGRES_HINT in text:
            item.add_marker(pytest.mark.xdist_group(_POSTGRES_GROUP))
        try:
            parts = item.path.resolve().relative_to(tests_root).parts
        except ValueError:
            parts = ()
        if (parts and parts[0] in _SERIAL_DIRS) or any(hint in text for hint in _SERIAL_HINTS):
            item.add_marker(pytest.mark.serial)
    shard = os.environ.get("TIM_TEST_SHARD")
    if shard:
        _keep_shard(config, items, shard)


# CI spreads the suite over several machines (.github/workflows/ci.yml): TIM_TEST_SHARD is "serial" or "1/3", "2/3", "3/3".
# Whole modules stay together, heavy ones are placed first. Every machine computes the same plan from the same collection
# and writes it to TIM_TEST_SHARD_REPORT; .github/scripts/ci_summary.py fails unless each test was given to exactly one.
# Seconds on a GitHub machine (25.12.2026, printed by the job `test`); a missing or old number only makes the machines less even, never drops a test.
_MODULE_SECONDS: dict[str, float] = {
    "tests/test_research_lab_of2.py": 285,
    "tests/test_gap_filler.py": 260,
    "tests/test_research_lab_guard.py": 214,
    "tests/test_research_forward_s7b.py": 107,
    "tests/test_task_engine_fixed_gate.py": 76,
    "tests/test_research_lab_s27.py": 74,
    "tests/test_research_lab_orderbook_audit.py": 70,
    "tests/test_research_lab_s24.py": 58,
    "tests/test_hyperliquid_recorder.py": 55,
    "tests/test_research_lab_s22.py": 52,
    "tests/test_research_lab_s7_train.py": 49,
    "tests/test_research_lab_s7b.py": 46,
    "tests/test_public_dashboard.py": 43,
    "tests/test_research_lab_hypotheses.py": 43,
    "tests/test_research_forward_of_paper.py": 42,
    "tests/test_task_engine_self_heal.py": 37,
    "tests/test_dashboard_refresh.py": 29,
    "tests/test_research_forward_of_live.py": 19,
    "tests/test_research_workshop_rules.py": 19,
    "tests/task_governance/test_task_governance.py": 15,
    "tests/bugfixer/test_diagnosis.py": 14,
    "tests/test_s40.py": 14,
    "tests/test_local_qwen_developer.py": 13,
    "tests/task_governance/test_github_gateway.py": 12,
    "tests/test_binance_ws_watchdog.py": 12,
    "tests/test_control_portal.py": 12,
    "tests/test_dashboard_v3.py": 12,
    "tests/test_move_calibration.py": 12,
    "tests/test_research_lab_s2.py": 12,
    "tests/test_chart_footprint.py": 10,
    "tests/test_dashboard_cockpit_p2.py": 10,
    "tests/test_github_issue_pipeline_identity.py": 10,
    "tests/test_research_lab_s13_random.py": 10,
    "tests/test_research_lab_s13_run.py": 10,
    "tests/obsidian/test_auto_refresh.py": 8,
    "tests/test_analysis_card.py": 8,
    "tests/test_chart_bubbles.py": 8,
    "tests/test_dashboard_cockpit.py": 8,
    "tests/test_outbox_autovacuum_settings.py": 8,
    "tests/test_pr_gate.py": 8,
    "tests/test_repo_quellen_namen.py": 8,
    "tests/test_research_lab_s14_run.py": 8,
    "tests/test_research_s51.py": 8,
    "tests/test_task_engine_evidence_collector.py": 8,
    "tests/test_ingestion_health_efficiency.py": 7,
    "tests/test_p1_log_lines.py": 7,
    "tests/test_research_lab_s19.py": 7,
    "tests/test_s39.py": 7,
    "tests/test_strict_batch_claims.py": 7,
    "tests/test_auto_merge_controller.py": 2,
    "tests/test_engine_rust.py": 2,
    "tests/test_orderflow_live_state.py": 2,
    "tests/test_qwen_tools.py": 2,
    "tests/test_research_lab_external_v1_1.py": 2,
    "tests/test_task_engine_state_machine.py": 2,
    "tests/test_tim_incident_policy.py": 2,
    "tests/test_tim_incident_protocol.py": 2,
}
_DEFAULT_TEST_SECONDS = 0.05


def _shard_plan(tests: dict[str, int], count: int) -> dict[str, int]:
    """Module -> machine (1-based): the heaviest module first, each to the machine with the least work so far."""
    load = [0.0] * count
    plan = {}
    for module, seconds in sorted(((m, _MODULE_SECONDS.get(m, n * _DEFAULT_TEST_SECONDS)) for m, n in tests.items()),
                                  key=lambda pair: (-pair[1], pair[0])):
        target = load.index(min(load))
        load[target] += seconds
        plan[module] = target + 1
    return plan


def _keep_shard(config, items, shard: str) -> None:
    def module(item) -> str:
        return item.nodeid.split("::", 1)[0]

    wanted = [item for item in items if item.get_closest_marker("local_env") is None]
    parallel = [item for item in wanted if item.get_closest_marker("serial") is None]
    if shard == "serial":
        chosen = {id(item) for item in wanted} - {id(item) for item in parallel}
    else:
        number, count = (int(part) for part in shard.split("/"))
        if not 1 <= number <= count:
            raise pytest.UsageError(f"TIM_TEST_SHARD {shard!r} is not i/n")
        plan = _shard_plan(Counter(module(item) for item in parallel), count)
        chosen = {id(item) for item in parallel if plan[module(item)] == number}
    report = os.environ.get("TIM_TEST_SHARD_REPORT")
    if report and os.environ.get("PYTEST_XDIST_WORKER", "gw0") == "gw0":
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        Path(report).write_text(json.dumps({"shard": shard, "all": sorted(item.nodeid for item in wanted),
                                            "chosen": sorted(item.nodeid for item in wanted if id(item) in chosen)}), encoding="utf-8")
    config.hook.pytest_deselected(items=[item for item in items if id(item) not in chosen])
    items[:] = [item for item in items if id(item) in chosen]
