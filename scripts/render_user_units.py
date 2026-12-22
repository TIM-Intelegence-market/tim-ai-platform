#!/usr/bin/env python3
"""Render ops/systemd as systemd *user* units for a host without root, such as the PS5 (writes files, starts nothing).

    python scripts/render_user_units.py --root ~/tim/app --env-file ~/.config/tim/tim.env \\
        --backup-dir /srv/tim-daten/tim/backups --out /tmp/units

ops/systemd stays the only source, and the venv stays in <root>/.venv: update agent and maintenance call it there. A user unit already runs as its own account, so User/Group go away together with the
system-wide sandbox options, and it cannot order itself after system units such as postgresql.service. The env file
must set TIM_SYSTEMD_SCOPE=user, so that scripts/timctl and the health check ask the user manager.
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNITS = ("tim-runtime.service", "tim-watchdog.service") + tuple(
    f"{name}.{kind}" for name in ("tim-history-recovery", "tim-maintenance", "tim-readiness-inputs", "tim-candle-finalizer",
                                  "tim-rolling-liveness", "tim-coverage-worker", "tim-server-health", "tim-backup",
                                  "tim-dashboard-refresh")
    for kind in ("service", "timer"))
DROP = ("User=", "Group=", "ProtectSystem=", "ReadWritePaths=", "PrivateTmp=", "NoNewPrivileges=", "Wants=network-online")


def render(text: str, *, root: Path, env_file: Path, backup_dir: Path) -> str:
    lines = []
    for line in text.splitlines():
        if line.startswith(DROP):
            continue
        if line.startswith("After="):
            units = [unit for unit in line.removeprefix("After=").split() if unit.startswith("tim-")]
            if not units:
                continue
            line = "After=" + " ".join(units)
        line = (line.replace("/etc/tim/tim.env", str(env_file))
                .replace("/var/backups/tim", str(backup_dir)).replace("--disk-path /srv", f"--disk-path {backup_dir}")
                .replace("/opt/tim", str(root)).replace("WantedBy=multi-user.target", "WantedBy=default.target"))
        lines.append(line)
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("root", "env-file", "backup-dir", "out"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).expanduser().absolute(), required=True)
    args = parser.parse_args()
    if any(char.isspace() for path in (args.root, args.env_file, args.backup_dir) for char in str(path)):
        parser.error("paths with spaces would break ExecStart")
    args.out.mkdir(parents=True, exist_ok=True)
    for name in UNITS:
        text = (ROOT / "ops/systemd" / name).read_text(encoding="utf-8")
        target = args.out / name
        target.write_text(render(text, root=args.root, env_file=args.env_file,
                                 backup_dir=args.backup_dir), encoding="utf-8")
        target.chmod(0o644)
        print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
