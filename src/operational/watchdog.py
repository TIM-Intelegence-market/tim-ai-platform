from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.database.connection import Database
from src.operational.logging import RotationPolicy
from src.orderflow.live_state import DELAYED_SECONDS


@dataclass(frozen=True, slots=True)
class WatchdogThresholds:
    collector_freshness_seconds: float = 180.0
    data_age_seconds: float = 180.0
    queue_age_seconds: float = 300.0
    cursor_age_seconds: float = 180.0
    gap_age_seconds: float = 300.0
    disk_warning_percent: float = 80.0
    disk_critical_percent: float = 90.0
    # P33: managed logs rotate at RotationPolicy.max_bytes (10 MiB) in the writer and in tim_log_maintenance (every
    # 15 min for launchd logs). A warning below that size fired for every healthy log once it passed 8 MiB; it now
    # means "rotation overdue": past the rotation size plus 2 MiB of headroom for logs rotated between job runs.
    log_warning_bytes: int = RotationPolicy().max_bytes + 2 * 1024 * 1024


# Only failures that a clean TIM restart can plausibly resolve are eligible for
# automatic recovery. Governance, security, historical-data and capacity
# findings remain visible but must never cause a restart loop.
RESTARTABLE_CHECKS = frozenset({
    "runtime_process",
    "dashboard",
    "collector_freshness",
    "data_age",
    "cursor_age",
})
# The status command gave no answer. Under overload it ran into its time limit while TIM was alive, and three
# restarts on nothing else (26. and 27.12.2026) caused the outage they were meant to end. Shown RED, but no proof of a
# dead process: that shows in the dashboard and the data ages.
UNKNOWN = "UNKNOWN"


def _check(status: str, value: Any, reason: str) -> dict[str, Any]:
    return {"status": status, "value": value, "reason": reason}


# Checks whose facts come from the database probe. When the probe fails they carry its error (P32-F).
DATABASE_CHECKS = ("collector_freshness", "postgres_listener", "data_age", "queue_age", "cursor_age",
                   "gap_incidents", "trading_action_count")


def _realtime(observed: dict[str, Any]) -> dict[str, Any]:
    """Whether the market data are live, beside the checks: those bound a dead feed (180 s, restart and diagnosis hold).

    Three ages, the oldest decides: when the newest trade was stored, when it happened at the exchange, when the cursor
    moved. A trade that came a minute late and was stored just now is fresh by the first only (review of 26.12.2026)."""
    ages = {name: observed.get(name) for name in ("data_age_seconds", "market_age_seconds", "cursor_age_seconds")}
    known = all(isinstance(age, (int, float)) for age in ages.values())
    return {"status": "UNKNOWN" if not known else "LIVE" if max(ages.values()) <= DELAYED_SECONDS else "DELAYED",
            "limit_seconds": DELAYED_SECONDS, **ages}


def evaluate_watchdog(observed: dict[str, Any], thresholds: WatchdogThresholds) -> dict[str, Any]:
    """Pure fail-closed policy evaluation over independently collected facts."""
    checks: dict[str, dict[str, Any]] = {}
    database_failed = observed.get("database_healthy") is False
    runtime_error = observed.get("runtime_probe_error")
    checks["runtime_process"] = _check(
        "GREEN" if observed.get("runtime_running") is True else "RED",
        UNKNOWN if runtime_error else observed.get("runtime_running"),
        "launchd reports the canonical TIM service running" + (f"; no value: status probe failed ({runtime_error})" if runtime_error else ""),
    )
    collector_count = observed.get("collector_process_count")
    collector_pids = observed.get("collector_pids")
    runtime_pid = observed.get("runtime_pid")
    checks["single_collector"] = _check(
        "GREEN" if collector_count == 1 and collector_pids == [runtime_pid] else "RED",
        {"count": collector_count, "pids": collector_pids},
        "exactly one canonical TIM collector process must be active",
    )
    checks["dashboard"] = _check(
        "GREEN" if observed.get("dashboard_healthy") is True else "RED",
        observed.get("dashboard_status"),
        "loopback /api/health must return OBSERVE-only health",
    )
    collector_age = observed.get("collector_age_seconds")
    checks["collector_freshness"] = _check(
        "GREEN" if isinstance(collector_age, (int, float)) and collector_age <= thresholds.collector_freshness_seconds else "RED",
        collector_age,
        f"latest raw persistence must be <= {thresholds.collector_freshness_seconds:.0f}s old",
    )
    checks["postgres_listener"] = _check(
        "GREEN" if observed.get("postgres_loopback_only") is True else "RED",
        observed.get("postgres_listen_addresses"),
        "PostgreSQL listen_addresses must be socket/loopback only",
    )
    data_age = observed.get("data_age_seconds")
    checks["data_age"] = _check(
        "GREEN" if isinstance(data_age, (int, float)) and data_age <= thresholds.data_age_seconds else "RED",
        data_age,
        f"latest public market event must be <= {thresholds.data_age_seconds:.0f}s old",
    )
    queue_age = observed.get("queue_oldest_age_seconds")
    checks["queue_age"] = _check(
        "RED" if database_failed  # unknown is not empty
        else "GREEN" if queue_age is None or (isinstance(queue_age, (int, float)) and queue_age <= thresholds.queue_age_seconds)
        else "RED",
        queue_age,
        f"oldest durable work must be <= {thresholds.queue_age_seconds:.0f}s old; None means empty",
    )
    cursor_age = observed.get("cursor_age_seconds")
    checks["cursor_age"] = _check(
        "GREEN" if isinstance(cursor_age, (int, float)) and cursor_age <= thresholds.cursor_age_seconds else "RED",
        cursor_age,
        f"durable cursor commit must be <= {thresholds.cursor_age_seconds:.0f}s old",
    )
    gap_count = observed.get("open_gap_count")
    gap_age = observed.get("oldest_gap_age_seconds")
    if gap_count == 0:
        gap_status = "GREEN"
    elif isinstance(gap_age, (int, float)) and gap_age <= thresholds.gap_age_seconds:
        gap_status = "YELLOW"
    else:
        gap_status = "RED"
    checks["gap_incidents"] = _check(
        gap_status,
        {"open": gap_count, "oldest_age_seconds": gap_age},
        "new gaps warn immediately and become critical after the bounded recovery window",
    )
    disk = observed.get("disk_used_percent")
    disk_status = (
        "RED" if not isinstance(disk, (int, float)) or disk >= thresholds.disk_critical_percent
        else "YELLOW" if disk >= thresholds.disk_warning_percent
        else "GREEN"
    )
    checks["disk_space"] = _check(
        disk_status,
        disk,
        f"disk warning/critical thresholds are {thresholds.disk_warning_percent:.0f}/{thresholds.disk_critical_percent:.0f}%",
    )
    largest_log = observed.get("largest_log_bytes")
    checks["log_growth"] = _check(
        "GREEN" if isinstance(largest_log, int) and largest_log <= thresholds.log_warning_bytes else "YELLOW",
        {"largest_bytes": largest_log, "path": observed.get("largest_log_path")},
        f"largest managed log should remain <= {thresholds.log_warning_bytes} bytes",
    )
    checks["observe_only"] = _check(
        "GREEN" if observed.get("observe_only") is True else "RED",
        observed.get("observe_only"),
        "runtime and frozen manifest must both prove OBSERVE-only",
    )
    actions = observed.get("trading_action_count")
    checks["trading_action_count"] = _check(
        "GREEN" if actions == 0 else "RED",
        actions,
        "unexpected execution tables or any trading action fail closed",
    )
    if database_failed:
        # Without this the log shows only value null with the normal reason ("Wächter blind", P32-F).
        seconds = observed.get("database_seconds")
        after = f" after {seconds:.1f} s" if isinstance(seconds, (int, float)) else ""
        note = f"; no value: database probe failed ({observed.get('database_error_type') or 'unknown error'}{after})"
        for name in DATABASE_CHECKS:
            checks[name]["reason"] += note
    states = [item["status"] for item in checks.values()]
    status = "RED" if "RED" in states else "YELLOW" if "YELLOW" in states else "GREEN"
    return {
        "status": status,
        "mode": "OBSERVE",
        "trading_actions": actions,
        "checks": checks,
        "realtime": _realtime(observed),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def restartable_failures(report: dict[str, Any]) -> tuple[str, ...]:
    """Return only runtime failures that a controlled restart may repair."""
    checks = report.get("checks")
    if not isinstance(checks, dict):
        return ()
    return tuple(
        name for name in sorted(RESTARTABLE_CHECKS)
        if isinstance(checks.get(name), dict) and checks[name].get("status") == "RED" and checks[name].get("value") != UNKNOWN
    )


class IndependentWatchdog:
    """Read-only collector independent from the TIM collector process."""

    def __init__(
        self,
        root: Path,
        database_url: str,
        *,
        symbol: str = "BTCUSDT",
        dashboard_url: str = "http://127.0.0.1:8765/api/health",
        thresholds: WatchdogThresholds | None = None,
    ) -> None:
        if not dashboard_url.startswith(("http://127.0.0.1:", "http://[::1]:", "http://localhost:")):
            raise ValueError("watchdog dashboard probe must remain loopback-only")
        self.root = root
        self.database_url = database_url
        self.symbol = symbol
        self.dashboard_url = dashboard_url
        self.thresholds = thresholds or WatchdogThresholds()

    @staticmethod
    async def _output(limit: float, *command: str) -> bytes:
        """Output of a local command; raises when it did not run, failed or took too long, and leaves no process behind."""
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=limit)
        except asyncio.TimeoutError:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        if process.returncode != 0:
            raise OSError(f"exit code {process.returncode}")
        return stdout

    async def _runtime(self) -> dict[str, Any]:
        payload, error = None, None
        try:
            payload = json.loads(await self._output(10, sys.executable, str(self.root / "scripts/timctl"), "status"))
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            error = type(exc).__name__
        service = payload.get("service") if isinstance(payload, dict) else None
        if not (isinstance(service, dict) and isinstance(service.get("loaded"), bool) and isinstance(service.get("state"), str)):
            service, error = {}, error or "no service state in the answer"
        runtime_pid = service.get("pid")
        collector_pids: list[int] = []
        processes_known = True
        try:
            stdout = await self._output(5, "/bin/ps", "-axo", "pid=,command=")
            canonical_main = str(self.root / "main.py")
            for line in stdout.decode("utf-8", errors="replace").splitlines():
                if canonical_main not in line:
                    continue
                try:
                    collector_pids.append(int(line.strip().split(maxsplit=1)[0]))
                except (ValueError, IndexError):
                    continue
        except (OSError, asyncio.TimeoutError):
            processes_known = False
        # timctl also says STOPPED when launchctl itself failed, so it is only believed without a TIM process.
        if service.get("loaded") is False and (collector_pids or not processes_known):
            error = "reported stopped, but its process runs" if collector_pids else "reported stopped, process list unavailable"
        return {
            "runtime_running": None if error else service.get("loaded") is True and service.get("state") == "RUNNING",
            "runtime_probe_error": error,
            "runtime_pid": runtime_pid,
            "collector_process_count": len(collector_pids),
            "collector_pids": sorted(collector_pids),
        }

    async def _dashboard(self) -> dict[str, Any]:
        def request() -> dict[str, Any]:
            with urllib.request.urlopen(self.dashboard_url, timeout=3) as response:
                if int(response.status) != 200:
                    return {"dashboard_healthy": False, "dashboard_status": response.status}
                payload = json.loads(response.read(1_000_001))
                healthy = (
                    payload.get("mode") == "OBSERVE"
                    and payload.get("governance", {}).get("observe_only") is True
                )
                return {
                    "dashboard_healthy": healthy,
                    "dashboard_status": response.status,
                    "dashboard_observe_only": healthy,
                }

        try:
            return await asyncio.to_thread(request)
        except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError):
            return {"dashboard_healthy": False, "dashboard_status": "UNAVAILABLE", "dashboard_observe_only": False}

    async def _database(self) -> dict[str, Any]:
        database = Database(self.database_url, min_size=1, max_size=1)
        started = time.monotonic()
        try:
            await database.connect()
            async with database.acquire() as connection:
                listener = str(await connection.fetchval("SELECT current_setting('listen_addresses')"))
                # Newest trade by primary key, not max() over ingest_timestamp: that column has no index,
                # so max() read the whole table (10 GB, 3.3 s idle and database TimeoutError under
                # load on the server). The highest trade ID is the newest live trade; a backfill
                # below the cursor no longer makes a dead live stream look fresh.
                latest = await connection.fetchrow(
                    """SELECT ingest_timestamp,trade_time FROM agg_trades WHERE symbol=$1
                       ORDER BY aggregate_trade_id DESC LIMIT 1""",
                    self.symbol,
                )
                # Filter in WHERE, not in FILTER: the outbox keeps a COMPLETED row per trade, and
                # scanning them all took up to 28 s on the Mac (database TimeoutError, false RED).
                queue = await connection.fetchrow(
                    """SELECT count(*) AS depth,
                       EXTRACT(EPOCH FROM (clock_timestamp()-min(created_at))) AS oldest_age
                       FROM ingestion_outbox WHERE status IN ('PENDING','PROCESSING','RETRY','QUARANTINED')"""
                )
                cursor = await connection.fetchrow(
                    """SELECT last_persisted_at,recovery_state FROM ingestion_cursors
                       WHERE source='BINANCE' AND market='SPOT' AND symbol=$1 AND data_type='AGG_TRADE'""",
                    self.symbol,
                )
                gaps = await connection.fetchrow(
                    """SELECT count(*) AS count,
                       EXTRACT(EPOCH FROM (clock_timestamp()-min(detected_at))) AS oldest_age
                       FROM ingestion_gap_incidents WHERE symbol=$1 AND status IN ('OPEN','CATCHING_UP')""",
                    self.symbol,
                )
                unexpected_execution = int(
                    await connection.fetchval(
                        """SELECT count(*) FROM information_schema.tables
                           WHERE table_schema NOT IN ('pg_catalog','information_schema')
                           AND lower(table_name) IN ('orders','executions','trades_executed','positions')"""
                    )
                )
            now = datetime.now(timezone.utc)
            listener_tokens = {item.strip() for item in listener.split(",") if item.strip()}
            listener_safe = listener_tokens <= {"localhost", "127.0.0.1", "::1"}
            latest_age = max(0.0, (now - latest["ingest_timestamp"]).total_seconds()) if latest else None
            market_age = max(0.0, (now - latest["trade_time"]).total_seconds()) if latest else None
            cursor_age = (
                max(0.0, (now - cursor["last_persisted_at"]).total_seconds())
                if cursor and cursor["last_persisted_at"] else None
            )
            return {
                "database_healthy": True,
                "postgres_listen_addresses": listener,
                "postgres_loopback_only": listener_safe,
                "collector_age_seconds": latest_age,
                "data_age_seconds": latest_age,
                "market_age_seconds": market_age,
                "queue_depth": int(queue["depth"] or 0),
                "queue_oldest_age_seconds": float(queue["oldest_age"]) if queue["oldest_age"] is not None else None,
                "cursor_age_seconds": cursor_age,
                "cursor_recovery_state": cursor["recovery_state"] if cursor else "NO_CURSOR",
                "open_gap_count": int(gaps["count"] or 0),
                "oldest_gap_age_seconds": float(gaps["oldest_age"]) if gaps["oldest_age"] is not None else None,
                "trading_action_count": 0 if unexpected_execution == 0 else None,
                "unexpected_execution_table_count": unexpected_execution,
            }
        except Exception as error:
            return {
                "database_healthy": False,
                "database_error_type": type(error).__name__,
                "database_seconds": round(time.monotonic() - started, 2),
                "postgres_loopback_only": False,
                "trading_action_count": None,
            }
        finally:
            await database.close()

    def _filesystem(self) -> dict[str, Any]:
        usage = shutil.disk_usage(self.root)
        base = self.root / "data/operational"
        log_files = [
            path for path in base.iterdir()
            if path.is_file() and path.suffix in {".log", ".jsonl", ".out"}
        ] if base.exists() else []
        largest = max(log_files, key=lambda path: path.stat().st_size, default=None)
        return {
            "disk_used_percent": (usage.used / usage.total * 100) if usage.total else 100.0,
            "largest_log_bytes": largest.stat().st_size if largest else 0,
            "largest_log_path": str(largest) if largest else None,
        }

    def _manifest(self) -> dict[str, Any]:
        try:
            manifest = json.loads((self.root / "config/core_manifest.json").read_text(encoding="utf-8"))
            observe = manifest.get("status") == "FROZEN" and manifest.get("operating_mode") == "OBSERVE"
        except (OSError, ValueError):
            observe = False
        return {"manifest_observe_only": observe}

    async def collect(self) -> dict[str, Any]:
        runtime, dashboard, database = await asyncio.gather(
            self._runtime(), self._dashboard(), self._database()
        )
        manifest = self._manifest()
        observed = {
            **runtime,
            **dashboard,
            **database,
            **self._filesystem(),
            **manifest,
        }
        observed["observe_only"] = (
            observed.get("manifest_observe_only") is True
            and observed.get("dashboard_observe_only") is True
        )
        report = evaluate_watchdog(observed, self.thresholds)
        report["observed"] = observed
        report["watchdog_process"] = "INDEPENDENT_READ_ONLY"
        report["restart_requested"] = False
        return report
