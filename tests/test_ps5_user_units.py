"""PS5: TIM as systemd user units of an account without root."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import render_user_units as units
from scripts import tim_server_health as health
from src.operational import dashboard_refresh as dr
from tests.test_timctl_systemd import make_control, unit_text
from tests.test_v2_completion_runtime_control import completed, load_timctl

PATHS = dict(root=Path("/home/x/tim/app"), env_file=Path("/home/x/.config/tim/tim.env"), backup_dir=Path("/srv/daten/backups"))


@pytest.mark.parametrize("name", units.UNITS)
def test_user_units_need_no_root_and_name_no_server_path(name: str) -> None:
    text = units.render((units.ROOT / "ops/systemd" / name).read_text(encoding="utf-8"), **PATHS)
    settings = [line for line in text.splitlines() if not line.startswith("#")]
    assert not [line for line in settings if line.startswith(units.DROP) or "/opt/tim" in line or "/etc/tim" in line
                or "/var/" in line or "postgresql.service" in line or "multi-user" in line]
    if name.endswith(".service"):
        assert f"EnvironmentFile={PATHS['env_file']}" in settings
        assert any(line.startswith(f"ExecStart={PATHS['root']}/.venv/bin/python {PATHS['root']}/") for line in settings)


def test_render_writes_every_unit_and_starts_nothing(tmp_path) -> None:
    out = tmp_path / "units"
    result = subprocess.run([sys.executable, str(units.ROOT / "scripts/render_user_units.py"), "--root", "/r",
                             "--env-file", "/e", "--backup-dir", "/b", "--out", str(out)], capture_output=True, text=True, check=True)
    assert {path.name for path in out.iterdir()} == set(units.UNITS) and "start" not in result.stdout
    assert "--dir /b --keep-days" in (out / "tim-backup.service").read_text()


def test_paths_with_spaces_are_refused_and_the_readme_enables_every_unit(tmp_path) -> None:
    result = subprocess.run([sys.executable, str(units.ROOT / "scripts/render_user_units.py"), "--root", "/TIM Live",
                             "--env-file", "/e", "--backup-dir", "/b", "--out", str(tmp_path / "units")], capture_output=True, text=True)
    assert result.returncode == 2 and not (tmp_path / "units").exists()
    enabled = (units.ROOT / "ops/systemd/README.md").read_text(encoding="utf-8").split("systemctl --user enable", 1)[1].split("```", 1)[0]
    started = [name for name in units.UNITS if name.endswith(".timer")] + ["tim-runtime.service", "tim-watchdog.service"]
    assert all(name in enabled for name in started)


def test_timctl_asks_the_user_manager_only_with_the_scope(tmp_path, monkeypatch) -> None:
    for scope, expected in (("user", ["--user", "show"]), ("", ["show", "tim-runtime.service"])):
        monkeypatch.setenv("TIM_SYSTEMD_SCOPE", scope)
        module, control = make_control(tmp_path, monkeypatch)
        calls: list[list[str]] = []
        monkeypatch.setattr(module, "run", lambda command, **kwargs: calls.append(command) or completed(command, returncode=1))
        control.service_status()
        assert calls[0][1:3] == expected


def test_timctl_reads_the_user_unit(tmp_path, monkeypatch) -> None:
    folder = tmp_path / ".config/systemd/user"
    folder.mkdir(parents=True)
    (folder / "tim-runtime.service").write_text(unit_text(), encoding="utf-8")
    (folder / "tim-runtime.service").chmod(0o644)
    monkeypatch.setenv("TIMCTL_TEST_MODE", "true")
    monkeypatch.setenv("TIMCTL_PLATFORM", "linux")
    monkeypatch.setenv("TIM_SYSTEMD_SCOPE", "user")
    monkeypatch.delenv("TIMCTL_UNIT_PATH", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert load_timctl().RuntimeControl().unit_path == folder / "tim-runtime.service"


def test_health_check_asks_the_same_manager(monkeypatch) -> None:
    monkeypatch.setenv("TIM_SYSTEMD_SCOPE", "user")
    assert health.systemctl_show_runtime()[:3] == ["systemctl", "--user", "show"]
    monkeypatch.delenv("TIM_SYSTEMD_SCOPE")
    assert health.systemctl_show_runtime()[:2] == ["systemctl", "show"]


def test_update_agent_works_without_launchd_and_github_login(tmp_path, monkeypatch) -> None:
    policy = dr.load_policy(units.ROOT / "ops/dashboard_refresh/policy-ps5.json")
    assert policy["branch"] == "platform-main" and policy["busy_process_patterns"] and policy["worker_dashboard"] == {}
    calls: list[list[str]] = []
    answers = {"systemctl": "4242\n"}

    def runner(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, answers.get(command[0], ""), "")

    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self): return json.dumps({"check_runs": []}).encode()

    asked: list[str] = []
    monkeypatch.setattr(dr, "urlopen", lambda url, timeout: asked.append(url) or Response())
    monkeypatch.setenv("TIM_SYSTEMD_SCOPE", "user")
    agent = dr.DashboardRefresh(tmp_path, tmp_path, policy, runner=runner)
    assert agent.runtime_pid() == 4242 and calls[0][:2] == ["systemctl", "--user"]
    assert agent.check_run("abc") is None and asked == [
        "https://api.github.com/repos/TIM-Intelegence-market/tim-ai-platform/commits/abc/check-runs?per_page=100"]
    assert agent.ci_counts(9) == {} and len(calls) == 1
    answers["systemctl"] = "0\n"
    assert agent.runtime_pid() is None
