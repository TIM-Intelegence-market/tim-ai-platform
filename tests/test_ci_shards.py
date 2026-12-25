"""CI spreads the suite over several machines (25.12.2026): no test may be dropped or hidden by that."""
from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path

from src.operational.dashboard_refresh import pytest_counts
from tests import conftest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ci_summary", ROOT / ".github/scripts/ci_summary.py")
ci_summary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci_summary)
SHARDS = ["1/2", "2/2", "serial"]


def _machine(root: Path, name: str, shard: str, every: list[str], chosen: list[str], cases: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "shard.json").write_text(json.dumps({"shard": shard, "all": every, "chosen": chosen}))
    (folder / "pytest.junit.xml").write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")


def _case(name: str, inner: str = "", classname: str = "tests.x") -> str:
    return f'<testcase classname="{classname}" name="{name}" time="1.5">{inner}</testcase>'


def _run(root: Path, **changed) -> int:
    every = ["a", "b", "c", "d"]
    collected_skip = _case("tests.numpy_only", "<skipped/>", classname="")
    machines = {"1/2": (every, ["a", "b"], _case("a") + _case("b", "<skipped/>") + collected_skip),
                "2/2": (every, ["c"], _case("c") + collected_skip), "serial": (every, ["d"], _case("d") + collected_skip)}
    machines.update(changed.get("machines", {}))
    for number, (shard, (seen, chosen, cases)) in enumerate(machines.items()):
        _machine(root, f"tests-{number}", shard, seen, chosen, cases)
    return ci_summary.main(str(root), SHARDS)


def test_summary_line_is_readable_for_the_deploy_agent(tmp_path, capsys) -> None:
    assert _run(tmp_path) == 0
    assert pytest_counts(capsys.readouterr().out) == {"passed": 3, "failed": 0, "skipped": 2}  # the module skip counts once


def test_summary_fails_when_a_test_is_missing_doubled_or_failed(tmp_path) -> None:
    every = ["a", "b", "c", "d"]
    assert _run(tmp_path / "missing", machines={"2/2": (every, [], _case("c"))}) == 1
    assert _run(tmp_path / "doubled", machines={"2/2": (every, ["c", "a"], _case("c"))}) == 1
    assert _run(tmp_path / "other", machines={"2/2": (every[:3], ["c"], _case("c"))}) == 1
    assert _run(tmp_path / "failed", machines={"2/2": (every, ["c"], _case("c", "<failure/>"))}) == 1
    (tmp_path / "empty").mkdir()
    assert ci_summary.main(str(tmp_path / "empty"), SHARDS) == 1


def test_summary_fails_when_a_machine_did_not_report(tmp_path) -> None:
    _run(tmp_path)
    (tmp_path / "tests-1/shard.json").unlink()
    assert ci_summary.main(str(tmp_path), SHARDS) == 1


def test_plan_places_every_module_once_and_balances_the_heavy_ones() -> None:
    modules = {f"tests/test_{number}.py": 10 for number in range(50)} | {name: 5 for name in conftest._MODULE_SECONDS}
    plan = conftest._shard_plan(modules, 3)
    assert set(plan) == set(modules) and set(plan.values()) == {1, 2, 3}
    load = Counter()
    for module, machine in plan.items():
        load[machine] += conftest._MODULE_SECONDS.get(module, modules[module] * conftest._DEFAULT_TEST_SECONDS)
    assert max(load.values()) - min(load.values()) < 5


def test_modules_with_measured_seconds_exist() -> None:
    assert [name for name in conftest._MODULE_SECONDS if not (ROOT / name).exists()] == []


def test_the_workflow_joins_exactly_the_machines_it_starts() -> None:
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    started = [part.split("shard:")[1].split(",")[0].strip().strip("'") for part in text.splitlines() if "{ name:" in part and "shard:" in part]
    joined = next(line for line in text.splitlines() if "ci_summary.py" in line).split("ci_summary.py shards ")[1].split()
    assert started == joined and len(started) == 4
    job = text.split("\n  test:\n")[1].split("\n  report-red-main:")[0]
    assert "if: always() && github.event_name != 'schedule'" in job  # a skipped required check would count as passed
    assert 'test "$MACHINES" = success' in job
