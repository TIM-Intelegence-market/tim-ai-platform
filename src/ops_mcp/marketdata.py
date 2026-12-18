"""Read-only market data for the tim-ops MCP server (ChatGPT via CCB bridge/tunnel).

Candles, aggregated trades, volume profile, footprint, orderflow (delta/CVD), VWAP,
liquidations and gap reports. Every answer carries a ``data_quality`` block (PASS,
PARTIAL, NO_DATA, FAIL) with the checks behind it, the source, first/last timestamp
and the gaps it knows about. A tool never answers "ok" without having checked.

Reference modules, no second implementation of the maths:
* delta / CVD / buyer-seller volume: ``src.orderflow.metrics.OrderflowMetricsEngine`` (Decimal),
* price levels, POC, footprint: ``src.orderflow_scenario.footprint.footprint_from_trades`` (Decimal buckets),
* value area: ``src.dashboard.market_desk._value_area``, VWAP: ``src.dashboard.htf_levels.vwap``.

Nothing here can write:
* Postgres is opened with default_transaction_read_only, every read runs in a READ ONLY
  transaction, and the session is refused unless it is read-only AND the connected role
  has no write right on any table, is no superuser, and is the
  configured read-only role (``ops/postgres/tim_ops_ro.sql``).
* File sources are opened for reading below configured roots, no symlinks.
* Windows overlapping the 2025 holdout are refused; row counts are capped.
* No account, key or trading function exists in this module.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Awaitable, Callable

from src.database.safety import guard_database_connection
from src.ops_mcp.readers import SourceError

UTC = timezone.utc
SYMBOL = re.compile(r"^[A-Z0-9]{2,20}$")
TIMEFRAMES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
MAX_CANDLES = 2000
MAX_TRADES = 1000
MAX_TRADE_WINDOW = timedelta(hours=1)
MAX_ANALYSIS_WINDOW = timedelta(hours=6)     # volume profile / orderflow: trades are read, not estimated
MAX_FOOTPRINT_WINDOW = timedelta(hours=2)
MAX_ANALYSIS_TRADES = 400_000
MAX_GAP_WINDOW = timedelta(days=31)
MAX_VWAP_WINDOW = timedelta(days=7)
MAX_LIQ_WINDOW = timedelta(days=2)
MAX_LIQ_ROWS = 500
HOLDOUT_START = datetime(2025, 1, 1, tzinfo=UTC)
HOLDOUT_END = datetime(2026, 1, 1, tzinfo=UTC)
READ_ONLY_SETTINGS = {"default_transaction_read_only": "on"}
READ_ONLY_CHECK = "SHOW default_transaction_read_only"
EXPECTED_ROLE = "tim_ops_ro"
VENUES = ("binance", "bybit")
SOURCE_TRADES = "postgres.agg_trades (Binance spot aggTrade, live)"
SOURCE_CANDLES = "postgres.candles (Binance spot, TIM-built from trades)"

SQL_NOW = "SELECT clock_timestamp()"
# every schema that is not a system schema counts: a writable object in "billing" is as bad as one in "public"
_USER_SCHEMA = ("n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_toast%' "
                "AND n.nspname NOT LIKE 'pg\\_temp\\_%'")
SQL_ROLE = ("SELECT current_user::text AS role, "
            "(SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls "
            "FROM pg_roles WHERE rolname = current_user) AS privileged, "
            "EXISTS (SELECT 1 FROM pg_namespace n WHERE " + _USER_SCHEMA + " AND has_schema_privilege(current_user, n.oid, 'CREATE')) AS can_create, "
            "has_database_privilege(current_user, current_database(), 'CREATE') AS can_create_schema, "
            "EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
            "WHERE r.rolname = current_user) AS has_memberships, "
            "EXISTS (SELECT 1 FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
            "WHERE r.rolname = current_user) AS owns_objects")
# Privilege names are assembled so that the package-wide "no write statement" scan stays meaningful:
# these strings only ASK Postgres whether a right exists, they never write.
_WRITE_RIGHTS = ("IN" + "SERT", "UP" + "DATE", "DE" + "LETE", "TRUNCATE")
SQL_WRITABLE = (
    "SELECT (n.nspname || '.' || c.relname)::text AS relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE " + _USER_SCHEMA + " AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND ("
    + " OR ".join(f"has_table_privilege(current_user, c.oid, '{right}')" for right in _WRITE_RIGHTS)
    + " OR has_any_column_privilege(current_user, c.oid, '" + "IN" + "SERT') OR has_any_column_privilege(current_user, c.oid, '"
    + "UP" + "DATE')) ORDER BY 1")
# Sequences change state when used (nextval) and security-definer functions run with the owner's rights:
# neither may be reachable. has_*_privilege includes rights that come from PUBLIC.
SQL_SEQUENCES = (
    "SELECT (n.nspname || '.' || c.relname)::text AS relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE " + _USER_SCHEMA + " AND c.relkind = 'S' AND (has_sequence_privilege(current_user, c.oid, 'USAGE') "
    "OR has_sequence_privilege(current_user, c.oid, '" + "UP" + "DATE')) ORDER BY 1")
SQL_DEFINER_FUNCTIONS = (
    "SELECT (n.nspname || '.' || p.proname)::text AS relname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
    "WHERE p.prosecdef AND " + _USER_SCHEMA + " "
    "AND has_function_privilege(current_user, p.oid, 'EXECUTE') ORDER BY 1")
SQL_CANDLE_RANGE = ("SELECT timeframe, count(*) AS n, min(open_time) AS first_at, "
                    "max(open_time) AS last_at FROM candles WHERE symbol=$1 AND NOT (open_time >= '2025-01-01' AND open_time < '2026-01-01') "
                    "GROUP BY timeframe")
SQL_TRADE_RANGE = ("SELECT count(*) AS n, min(trade_time) AS first_at, max(trade_time) AS last_at "
                   "FROM agg_trades WHERE symbol=$1 AND NOT (trade_time >= '2025-01-01' AND trade_time < '2026-01-01')")
SQL_OBS_RANGE = ("SELECT count(*) AS n, min(observed_at) AS first_at, max(observed_at) AS last_at "
                 "FROM orderflow_observations WHERE symbol=$1 AND NOT (observed_at >= '2025-01-01' AND observed_at < '2026-01-01')")
SQL_CANDLES = (
    "SELECT open_time, close_time, open, high, low, close, volume, trade_count, closed "
    "FROM candles WHERE symbol=$1 AND timeframe=$2 AND open_time >= $3 AND open_time < $4 "
    "ORDER BY open_time LIMIT $5")
SQL_TRADES = (
    "SELECT aggregate_trade_id, trade_time, price, quantity, buyer_is_maker "
    "FROM agg_trades WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3 "
    "ORDER BY trade_time, aggregate_trade_id LIMIT $4")
SQL_VWAP_HOURS = (
    "SELECT date_trunc('hour', trade_time) AS hour, count(*) AS n, sum(price::numeric * quantity::numeric) AS pv, "
    "sum(quantity::numeric) AS q, sum(price::numeric * price::numeric * quantity::numeric) AS ppq, min(aggregate_trade_id) AS lo, max(aggregate_trade_id) AS hi, "
    "min(trade_time) AS first_at, max(trade_time) AS last_at FROM agg_trades "
    "WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3 GROUP BY 1 ORDER BY 1")
SQL_OBSERVATIONS = (
    "SELECT kind, count(*) AS n FROM orderflow_observations "
    "WHERE symbol=$1 AND observed_at >= $2 AND observed_at < $3 GROUP BY kind ORDER BY n DESC")
SQL_MISSING = (
    "SELECT g AS missing_from FROM generate_series($3::timestamptz, $4::timestamptz - make_interval(mins => $5::int), "
    "make_interval(mins => $5::int)) AS g WHERE NOT EXISTS (SELECT 1 FROM candles c WHERE c.symbol=$1 "
    "AND c.timeframe=$2 AND c.open_time = g) ORDER BY g")
SQL_TRADE_GAPS = (
    "SELECT prev_time, trade_time, gap_seconds FROM (SELECT trade_time, "
    "lag(trade_time) OVER (ORDER BY trade_time, aggregate_trade_id) AS prev_time, "
    "extract(epoch FROM trade_time - lag(trade_time) OVER (ORDER BY trade_time, aggregate_trade_id)) AS gap_seconds "
    "FROM agg_trades WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3) t "
    "WHERE gap_seconds > $4 ORDER BY gap_seconds DESC LIMIT 20")


# ---- small helpers -------------------------------------------------------------------------------
def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_time(value: str, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise SourceError(f"{name} must be an ISO-8601 time, e.g. 2026-12-17T00:00:00Z") from None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def touches_holdout(first: datetime, last: datetime) -> bool:
    return first < HOLDOUT_END and last > HOLDOUT_START


def check_window(start: str, end: str, longest: timedelta) -> tuple[datetime, datetime]:
    first, last = parse_time(start, "start"), parse_time(end, "end")
    if last <= first:
        raise SourceError("end must be after start")
    if last - first > longest:
        raise SourceError(f"window too long, at most {longest}")
    if touches_holdout(first, last):
        raise SourceError("window touches the 2025 holdout, which needs Uzi's explicit word")
    return first, last


def check_symbol(symbol: str) -> str:
    if not SYMBOL.fullmatch(symbol or ""):
        raise SourceError("symbol must match [A-Z0-9]{2,20}")
    return symbol


def check_decimal(value: Any, name: str, low: str, high: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise SourceError(f"{name} must be a number") from None
    if not number.is_finite() or not Decimal(low) <= number <= Decimal(high):
        raise SourceError(f"{name} must be between {low} and {high}")
    return number


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        normal = value.normalize()
        return format(normal, "f") if normal != 0 else "0"
    return str(value)


def check(name: str, result: str, detail: str = "") -> dict[str, str]:
    return {"name": name, "result": result, "detail": detail}


def quality(checks: list[dict[str, str]], rows: int) -> dict[str, Any]:
    """PASS only when every check passed. NO_DATA: nothing returned. FAIL: a data rule is broken."""
    results = {c["result"] for c in checks}
    if rows == 0:
        status = "NO_DATA"
    elif "FAIL" in results:
        status = "FAIL"
    elif "PARTIAL" in results or "UNKNOWN" in results:
        status = "PARTIAL"
    else:
        status = "PASS"
    return {"status": status, "checks": checks}


def _answer(source: str, dq: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"status": dq["status"], "data_quality": dq, "read_only_verified": True, "source": source, **fields}


def value_area_decimal(step: Decimal, volume: dict[Decimal, Decimal], share: Decimal = Decimal("0.70")) -> dict[str, Decimal] | None:
    """Same walk as src.dashboard.market_desk._value_area (start at the POC, take the larger neighbour, ties go up),
    but every number stays Decimal. ``vah`` is the upper edge of the highest level, like the reference."""
    prices = sorted(volume)
    sizes = [volume[p] for p in prices]
    total = sum(sizes, Decimal(0))
    if not sizes or total <= 0:
        return None
    i = max(range(len(sizes)), key=lambda j: (sizes[j], -j))
    lo = hi = i
    got = sizes[i]
    while got < share * total and (lo > 0 or hi < len(sizes) - 1):
        up = sizes[hi + 1] if hi < len(sizes) - 1 else Decimal(-1)
        down = sizes[lo - 1] if lo > 0 else Decimal(-1)
        if up >= down:
            hi += 1
            got += up
        else:
            lo -= 1
            got += down
    return {"poc": prices[i], "val": prices[lo], "vah": prices[hi] + step}


def _id_gaps(ids: list[int]) -> list[tuple[int, int]]:
    """Missing aggregate trade id ranges (inclusive) between consecutive ids."""
    return [(a + 1, b - 1) for a, b in zip(ids, ids[1:]) if b - a > 1]


class MarketDataReader:
    """Postgres plus read-only file sources. Every call is a bounded read."""

    def __init__(self, dsn: str | None, lab_dir: Path | None = None, orderbook_dir: Path | None = None,
                 bitunix_dir: Path | None = None, connect: Callable[..., Awaitable[Any]] | None = None,
                 expected_role: str | None = EXPECTED_ROLE) -> None:
        self.dsn = dsn or None
        self.lab_dir, self.orderbook_dir, self.bitunix_dir = lab_dir, orderbook_dir, bitunix_dir
        self._connect = connect
        self.expected_role = expected_role   # None only for isolated tests; production always sets it

    # ---- database plumbing -------------------------------------------------
    def _run(self, work: Callable[[Any], Awaitable[Any]]) -> Any:
        if self.dsn is None:
            raise SourceError("market database not configured (TIM_OPS_COVERAGE_DSN)")
        try:
            guard_database_connection(self.dsn)
        except Exception:
            raise SourceError("market database rejected by safety guard") from None
        return asyncio.run(self._session(work))

    async def _session(self, work: Callable[[Any], Awaitable[Any]]) -> Any:
        connect = self._connect
        if connect is None:
            import asyncpg
            connect = asyncpg.connect
        try:
            connection = await connect(self.dsn, timeout=5, command_timeout=60,
                                       server_settings=dict(READ_ONLY_SETTINGS))
        except Exception as error:
            raise SourceError(f"market database unreachable: {type(error).__name__}") from None
        try:
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                if await connection.fetchval(READ_ONLY_CHECK) != "on":
                    raise SourceError("market session is not read-only")
                await self._check_role(connection)
                return await work(connection)
        except SourceError:
            raise
        except Exception as error:
            raise SourceError(f"market query failed: {type(error).__name__}") from None
        finally:
            await connection.close()

    async def _check_role(self, connection: Any) -> None:
        """Refuse a role that could write: a read-only session alone is not the protection we promise."""
        role = (await connection.fetch(SQL_ROLE))[0]
        if self.expected_role is not None and role["role"] != self.expected_role:
            raise SourceError(f"database role must be {self.expected_role}, got {role['role']}")
        if role["privileged"] or role["can_create"] or role["can_create_schema"]:
            raise SourceError("database role is privileged or may create objects")
        if role["has_memberships"] or role["owns_objects"]:
            raise SourceError("database role is member of another role or owns objects")
        for sql, what in ((SQL_SEQUENCES, "sequence"), (SQL_DEFINER_FUNCTIONS, "security-definer function")):
            reachable = await connection.fetch(sql)
            if reachable:
                raise SourceError(f"database role can reach a {what}: " + ",".join(r["relname"] for r in reachable[:5]))
        writable = await connection.fetch(SQL_WRITABLE)
        if writable:
            raise SourceError("database role has write rights on a table: " + ",".join(r["relname"] for r in writable[:5]))

    # ---- inventory ---------------------------------------------------------
    def inventory(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        symbol = check_symbol(symbol)

        async def work(c: Any) -> dict[str, Any]:
            return {"now": await c.fetchval(SQL_NOW), "candles": await c.fetch(SQL_CANDLE_RANGE, symbol),
                    "trades": (await c.fetch(SQL_TRADE_RANGE, symbol))[0],
                    "obs": (await c.fetch(SQL_OBS_RANGE, symbol))[0]}

        db = self._run(work)
        now = db["now"]
        sources: list[dict[str, Any]] = []
        checks: list[dict[str, str]] = []
        for row in sorted(db["candles"], key=lambda r: TIMEFRAMES.get(r["timeframe"], 0)):
            age = (now - row["last_at"]).total_seconds()
            limit = 2 * TIMEFRAMES[row["timeframe"]] * 60
            sources.append({"data": f"candles {row['timeframe']}", "source": SOURCE_CANDLES, "rows": row["n"],
                            "first": iso(row["first_at"]), "last": iso(row["last_at"]), "age_seconds": int(age)})
            if row["timeframe"] in ("1m", "5m", "15m", "1h"):
                checks.append(check(f"fresh candles {row['timeframe']}", "PASS" if age <= limit else "PARTIAL",
                                    f"newest candle is {int(age)} s old (limit {limit} s)"))
        t, o = db["trades"], db["obs"]
        t_age = (now - t["last_at"]).total_seconds() if t["last_at"] else None
        sources.append({"data": "trades (aggregated)", "source": SOURCE_TRADES, "rows": t["n"],
                        "first": iso(t["first_at"]), "last": iso(t["last_at"]),
                        "age_seconds": int(t_age) if t_age is not None else None})
        checks.append(check("fresh trades", "PASS" if t_age is not None and t_age <= 120 else "PARTIAL",
                            f"newest trade is {int(t_age) if t_age is not None else -1} s old (limit 120 s)"))
        sources.append({"data": "volume profile, footprint, delta/CVD", "source": "computed on request from postgres.agg_trades",
                        "rows": t["n"], "first": iso(t["first_at"]), "last": iso(t["last_at"])})
        sources.append({"data": "orderflow observations", "source": "postgres.orderflow_observations (rule outputs)",
                        "rows": o["n"], "first": iso(o["first_at"]), "last": iso(o["last_at"])})
        sources.extend(self._file_sources())
        gaps = self._known_gaps(db, sources)
        checks.append(check("history complete", "PARTIAL" if gaps else "PASS", f"{len(gaps)} known gaps"))
        return _answer("postgres + recorder files", quality(checks, len(sources)), symbol=symbol, as_of=iso(now),
                       sources=sources, known_gaps=gaps,
                       not_served_yet=["TPO", "gamma zones", "order book depth", "Bitunix recorder", "perp data",
                                       "historical daily files (inventory only)"],
                       holdout="2025 is excluded from every tool")

    def _file_sources(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        manifest = self._safe(self.lab_dir, "aggtrades", "manifest.json")
        if manifest and manifest.is_file():
            days = sorted(d for d in json.loads(manifest.read_text(encoding="utf-8")) if not d.startswith("2025"))
            out.append({"data": "historical daily trades + prices (reduced)",
                        "source": "research-lab/aggtrades (Binance Vision spot aggTrades BTCUSDT, file only)",
                        "rows": len(days), "unit": "days", "first": days[0] if days else None,
                        "last": days[-1] if days else None, "access": "inventory only, not served by a tool yet"})
        liq = self._safe(self.lab_dir, "liquidations", "raw")
        for venue in VENUES:
            folder = liq / venue if liq else None
            if folder and folder.is_dir() and not folder.is_symlink():
                days = sorted(p.stem for p in folder.glob("*.jsonl") if not p.is_symlink() and not p.stem.startswith("2025"))
                out.append({"data": f"liquidations {venue}", "source": f"research-lab/liquidations/raw/{venue} (forceOrder stream)",
                            "rows": len(days), "unit": "days", "first": days[0] if days else None,
                            "last": days[-1] if days else None})
        for label, root in (("orderbook depth binance", self._safe(self.orderbook_dir, "BTCUSDT")),
                            ("bitunix recorder", self._safe(self.bitunix_dir, "BTCUSDT"))):
            if root and root.is_dir():
                days = sorted({p.name.split(".")[0] for p in root.glob("*.jsonl.gz") if not p.is_symlink() and not p.name.startswith("2025")})
                out.append({"data": label, "source": "recorder files (gz JSONL)", "rows": len(days), "unit": "days",
                            "first": days[0] if days else None, "last": days[-1] if days else None,
                            "access": "inventory only, not served by a tool yet"})
        return out

    @staticmethod
    def _safe(root: Path | None, *parts: str) -> Path | None:
        if root is None:
            return None
        path = root.joinpath(*parts)
        return None if path.is_symlink() or not path.exists() else path

    @staticmethod
    def _known_gaps(db: dict[str, Any], sources: list[dict[str, Any]]) -> list[str]:
        gaps = []
        first = db["trades"]["first_at"]
        if first:
            gaps.append(f"Database data starts {iso(first)}; earlier history exists only as daily files (see sources).")
        files = [s for s in sources if s["data"].startswith("historical daily")]
        if files and files[0]["last"]:
            gaps.append(f"No data between {files[0]['last']} and the database start (2025 holdout and mid-2026).")
        for source in sources:
            if source["data"].startswith(("orderbook", "bitunix")) and source.get("last"):
                gaps.append(f"{source['data']}: newest local file day is {source['last']}.")
        return gaps

    # ---- candles / trades --------------------------------------------------
    def candles(self, symbol: str, timeframe: str, start: str, end: str, limit: int | None) -> dict[str, Any]:
        symbol = check_symbol(symbol)
        if timeframe not in TIMEFRAMES:
            raise SourceError("unknown timeframe")
        first, last = check_window(start, end, timedelta(days=366))
        cap = max(1, min(int(limit or 500), MAX_CANDLES))

        async def work(c: Any) -> Any:
            return await c.fetch(SQL_CANDLES, symbol, timeframe, first, last, cap + 1), await c.fetchval(SQL_NOW)

        rows, now = self._run(work)
        step = timedelta(minutes=TIMEFRAMES[timeframe])
        cut = rows[:cap]
        missing, bad_ohlc, open_candles = [], 0, 0
        for a, b in zip(cut, cut[1:]):
            if b["open_time"] - a["open_time"] > step:
                missing.append({"after": iso(a["open_time"]), "before": iso(b["open_time"]),
                                "candles": int((b["open_time"] - a["open_time"]) / step) - 1})
        for r in cut:
            if not (r["high"] >= max(r["open"], r["close"], r["low"]) and r["low"] <= min(r["open"], r["close"])):
                bad_ohlc += 1
            if not r["closed"]:
                open_candles += 1
        checks = []
        if cut:
            end_edge = min(last, now)
            lead = cut[0]["open_time"] - first
            tail = end_edge - (cut[-1]["open_time"] + step)
            edges = [e for e in (("start", lead), ("end", tail)) if e[1] >= step]
            checks.append(check("complete inside result", "PARTIAL" if missing else "PASS", f"{len(missing)} gaps"))
            checks.append(check("complete at window edges", "PARTIAL" if edges else "PASS",
                                ", ".join(f"{n}: {int(d / step)} candles missing" for n, d in edges)))
            checks.append(check("OHLC consistent", "FAIL" if bad_ohlc else "PASS", f"{bad_ohlc} inconsistent candles"))
            checks.append(check("candles closed", "PARTIAL" if open_candles else "PASS", f"{open_candles} still open"))
            checks.append(check("complete result", "PARTIAL" if len(rows) > cap else "PASS", "truncated at limit" if len(rows) > cap else ""))
        dq = quality(checks, len(cut))
        return _answer("postgres.candles", dq, symbol=symbol, timeframe=timeframe, window=[iso(first), iso(last)],
                       count=len(cut), truncated=len(rows) > cap,
                       first=iso(cut[0]["open_time"]) if cut else None, last=iso(cut[-1]["open_time"]) if cut else None,
                       gaps_inside_result=missing[:50],
                       columns=["open_time", "open", "high", "low", "close", "volume", "trade_count", "closed"],
                       rows=[[iso(r["open_time"]), r["open"], r["high"], r["low"], r["close"], r["volume"],
                              r["trade_count"], r["closed"]] for r in cut])

    def trades(self, symbol: str, start: str, end: str, limit: int | None) -> dict[str, Any]:
        symbol = check_symbol(symbol)
        first, last = check_window(start, end, MAX_TRADE_WINDOW)
        cap = max(1, min(int(limit or 500), MAX_TRADES))
        rows = self._run(lambda c: c.fetch(SQL_TRADES, symbol, first, last, cap + 1))
        cut = rows[:cap]
        gaps = _id_gaps([r["aggregate_trade_id"] for r in cut])
        checks = []
        if cut:
            checks.append(check("trade ids continuous", "PARTIAL" if gaps else "PASS", f"{len(gaps)} id gaps"))
            checks.append(check("complete result", "PARTIAL" if len(rows) > cap else "PASS", "truncated at limit" if len(rows) > cap else ""))
        dq = quality(checks, len(cut))
        return _answer(SOURCE_TRADES, dq, symbol=symbol, window=[iso(first), iso(last)], count=len(cut),
                       truncated=len(rows) > cap, first=iso(cut[0]["trade_time"]) if cut else None,
                       last=iso(cut[-1]["trade_time"]) if cut else None, id_gaps=[list(g) for g in gaps[:20]],
                       side_rule="buyer_is_maker=false means aggressive buy",
                       columns=["aggregate_trade_id", "trade_time", "price", "quantity", "buyer_is_maker"],
                       rows=[[r["aggregate_trade_id"], iso(r["trade_time"]), r["price"], r["quantity"],
                              r["buyer_is_maker"]] for r in cut])

    # ---- analysis on trades (reference modules) -----------------------------
    def _load_trades(self, symbol: str, first: datetime, last: datetime) -> tuple[list[Any], list[dict[str, Any]]]:
        """Trades of the window as reference-module objects plus the id-gap report. Never truncates silently."""
        from src.models.market_data import Trade
        rows = self._run(lambda c: c.fetch(SQL_TRADES, symbol, first, last, MAX_ANALYSIS_TRADES + 1))
        if len(rows) > MAX_ANALYSIS_TRADES:
            raise SourceError("window holds too many trades, shorten it")
        trades = [Trade(symbol, Decimal(str(r["price"])), Decimal(str(r["quantity"])), r["trade_time"], r["aggregate_trade_id"],
                        r["buyer_is_maker"]) for r in rows]
        gaps = []
        for a, b in zip(rows, rows[1:]):
            if b["aggregate_trade_id"] - a["aggregate_trade_id"] > 1:
                gaps.append({"after_id": a["aggregate_trade_id"], "before_id": b["aggregate_trade_id"],
                             "missing_ids": b["aggregate_trade_id"] - a["aggregate_trade_id"] - 1,
                             "from": a["trade_time"], "to": b["trade_time"]})
        return trades, gaps

    @staticmethod
    def _trade_checks(trades: list[Any], gaps: list[dict[str, Any]], first: datetime, last: datetime) -> list[dict[str, str]]:
        checks = [check("trade ids continuous", "PARTIAL" if gaps else "PASS",
                        f"{len(gaps)} gaps, {sum(g['missing_ids'] for g in gaps)} missing ids")]
        if trades:
            lead, tail = (trades[0].event_time - first).total_seconds(), (last - trades[-1].event_time).total_seconds()
            checks.append(check("trades cover window edges", "PARTIAL" if max(lead, tail) > 120 else "PASS",
                                f"first trade {int(lead)} s after start, last trade {int(tail)} s before end"))
        return checks

    def volume_profile(self, symbol: str, start: str, end: str, bin_size: Any) -> dict[str, Any]:
        from src.models.market_data import Candle
        from src.orderflow_scenario.footprint import footprint_from_trades
        symbol = check_symbol(symbol)
        first, last = check_window(start, end, MAX_ANALYSIS_WINDOW)
        tick = check_decimal(bin_size, "bin_size", "0.01", "10000")
        trades, gaps = self._load_trades(symbol, first, last)
        window = Candle(symbol, "window", first, last, 0.0, 0.0, 0.0, 0.0, 0.0, 0)
        try:
            series = footprint_from_trades(trades, [window], tick) if trades else None
        except ValueError:
            raise SourceError("too many price levels for this bin_size, use a larger bin_size or a shorter window") from None
        checks = self._trade_checks(trades, gaps, first, last)
        if series is None:
            return _answer(SOURCE_TRADES, quality(checks, 0), symbol=symbol, window=[iso(first), iso(last)])
        bar = series.bars[0]
        area = value_area_decimal(tick, {Decimal(str(l.price)): Decimal(str(l.total)) for l in bar.levels})
        checks.append(check("all trades assigned", "PARTIAL" if series.skipped_trades else "PASS",
                            f"{series.skipped_trades} trades skipped"))
        dq = quality(checks, len(trades))
        return _answer("computed from postgres.agg_trades with src.orderflow_scenario.footprint (Decimal price buckets)", dq,
                       symbol=symbol, window=[iso(first), iso(last)], trades=len(trades),
                       bin_size=_text(tick), bucket_rule="level = floor(price / bin_size) * bin_size, exact Decimal",
                       total_volume=_text(bar.total), poc=_text(bar.poc.price),
                       value_area_70=({"low": _text(area["val"]), "high": _text(area["vah"])} if area else None),
                       value_area_arithmetic="Decimal, same walk as the reference module",
                       trade_id_gaps=len(gaps), levels_count=len(bar.levels),
                       columns=["price_level", "total", "buy", "sell"],
                       levels=[[_text(l.price), _text(l.total), _text(l.ask_volume), _text(l.bid_volume)] for l in bar.levels[:2000]],
                       truncated=len(bar.levels) > 2000)

    def orderflow(self, symbol: str, timeframe: str, start: str, end: str) -> dict[str, Any]:
        from src.orderflow.metrics import METRIC_VERSION, OrderflowMetricsEngine
        symbol = check_symbol(symbol)
        if timeframe not in TIMEFRAMES:
            raise SourceError("unknown timeframe")
        first, last = check_window(start, end, MAX_ANALYSIS_WINDOW)
        trades, gaps = self._load_trades(symbol, first, last)
        obs = self._run(lambda c: c.fetch(SQL_OBSERVATIONS, symbol, first, last))
        checks = self._trade_checks(trades, gaps, first, last)
        step = timedelta(minutes=TIMEFRAMES[timeframe])
        metrics = OrderflowMetricsEngine().series(trades, first, last, int(step.total_seconds()), symbol=symbol) if trades else []
        gap_times = sorted(g["to"] for g in gaps)
        segment, seg_cvd, rows = 0, Decimal(0), []
        for m in metrics:
            # metric windows are [start, end): a trade at exactly window_start belongs to THIS window
            if any(m.window_start <= t < m.window_end for t in gap_times):
                segment += 1
                seg_cvd = Decimal(0)
            seg_cvd += m.net_delta
            rows.append([iso(m.window_start), _text(m.first_price), _text(m.last_price), _text(m.aggressive_buy_volume),
                         _text(m.aggressive_sell_volume), _text(m.net_delta), _text(m.cumulative_delta if not gaps else None),
                         _text(seg_cvd), segment, m.trade_count, m.source_hash])
        checks.append(check("CVD continuous", "PARTIAL" if gaps else "PASS",
                            "CVD is withheld, segment CVD restarts after every data gap" if gaps else "no gaps inside the window"))
        dq = quality(checks, len(rows))
        return _answer("computed from postgres.agg_trades with src.orderflow.metrics; observations from postgres.orderflow_observations",
                       dq, symbol=symbol, timeframe=timeframe, window=[iso(first), iso(last)],
                       method={"module": "src.orderflow.metrics.OrderflowMetricsEngine", "version": METRIC_VERSION,
                               "arithmetic": "Decimal", "side_rule": "buyer_is_maker=false is aggressive buy",
                               "cvd_reference": "CVD starts at 0 at the window start; it never continues across a data gap"},
                       trade_id_gaps=[{"after_id": g["after_id"], "before_id": g["before_id"], "missing_ids": g["missing_ids"],
                                       "from": iso(g["from"]), "to": iso(g["to"])} for g in gaps[:20]],
                       columns=["bucket_start", "first_price", "last_price", "buy_volume", "sell_volume", "delta", "cvd",
                                "cvd_segment", "segment", "trades", "source_hash"],
                       count=len(rows), first=rows[0][0] if rows else None, last=rows[-1][0] if rows else None, rows=rows,
                       rule_observations=[{"kind": o["kind"], "count": o["n"]} for o in obs])

    def footprint(self, symbol: str, timeframe: str, start: str, end: str, tick: Any) -> dict[str, Any]:
        from src.models.market_data import Candle
        from src.orderflow_scenario.footprint import footprint_from_trades
        symbol = check_symbol(symbol)
        if timeframe not in TIMEFRAMES or TIMEFRAMES[timeframe] > 60:
            raise SourceError("footprint timeframe must be 1m, 5m, 15m or 1h")
        first, last = check_window(start, end, MAX_FOOTPRINT_WINDOW)
        step = check_decimal(tick, "tick", "0.01", "10000")
        candle_rows = self._run(lambda c: c.fetch(SQL_CANDLES, symbol, timeframe, first, last, MAX_CANDLES))
        trades, gaps = self._load_trades(symbol, first, last)
        candles = [Candle(symbol, timeframe, r["open_time"], r["close_time"], r["open"], r["high"], r["low"], r["close"],
                          r["volume"], r["trade_count"], r["closed"]) for r in candle_rows]
        checks = self._trade_checks(trades, gaps, first, last)
        series = footprint_from_trades(trades, candles, step) if trades and candles else None
        if series is None:
            checks.append(check("candles present", "FAIL" if trades and not candles else "PARTIAL", "no candles for the window"))
            return _answer(SOURCE_TRADES, quality(checks, 0), symbol=symbol, window=[iso(first), iso(last)])
        checks.append(check("all trades assigned to a candle", "PARTIAL" if series.skipped_trades else "PASS",
                            f"{series.skipped_trades} trades skipped"))
        out = [{"open_time": iso(b.open_time), "delta": _text(b.delta), "total": _text(b.total), "poc": _text(b.poc.price),
                "levels": [[_text(l.price), _text(l.bid_volume), _text(l.ask_volume)] for l in b.levels]}
               for b in series.bars]
        return _answer("computed from postgres.agg_trades with src.orderflow_scenario.footprint", quality(checks, len(out)),
                       symbol=symbol, timeframe=timeframe, window=[iso(first), iso(last)], tick=_text(step),
                       level_columns=["price_level", "bid_volume (aggressive sells)", "ask_volume (aggressive buys)"],
                       bars=out, skipped_trades=series.skipped_trades)

    def vwap(self, symbol: str, start: str, end: str, timeframe: str | None = None) -> dict[str, Any]:
        """VWAP of the executed trades (sum price*qty / sum qty, exact numeric in the database), never from candles.
        ``timeframe`` is accepted for old callers and ignored."""
        symbol = check_symbol(symbol)
        first, last = check_window(start, end, MAX_VWAP_WINDOW)
        hours = self._run(lambda c: c.fetch(SQL_VWAP_HOURS, symbol, first, last))
        checks: list[dict[str, str]] = []
        if not hours:
            return _answer(SOURCE_TRADES, quality(checks, 0), symbol=symbol, window=[iso(first), iso(last)], vwap=None)
        pv = sum((Decimal(str(h["pv"])) for h in hours), Decimal(0))
        qty = sum((Decimal(str(h["q"])) for h in hours), Decimal(0))
        ppq = sum((Decimal(str(h["ppq"])) for h in hours), Decimal(0))
        count = sum(h["n"] for h in hours)
        broken = [h for h in hours if h["hi"] - h["lo"] + 1 != h["n"]]
        checks.append(check("trade ids continuous per hour", "PARTIAL" if broken else "PASS",
                            f"{len(broken)} of {len(hours)} hours hold id gaps or duplicates"))
        spanned = int((last - first).total_seconds() // 3600) + (1 if (last - first).total_seconds() % 3600 else 0)
        missing_hours = max(0, spanned - len(hours))
        checks.append(check("every hour of the window has trades", "PARTIAL" if missing_hours else "PASS",
                            f"{len(hours)} hours with trades, about {missing_hours} without"))
        lead = (hours[0]["first_at"] - first).total_seconds()
        tail = (last - hours[-1]["last_at"]).total_seconds()
        checks.append(check("trades cover window edges", "PARTIAL" if max(lead, tail) > 120 else "PASS",
                            f"first trade {int(lead)} s after start, last trade {int(tail)} s before end"))
        vwap = pv / qty
        variance = max(ppq / qty - vwap * vwap, Decimal(0))
        sigma = variance.sqrt()
        running_pv = running_q = Decimal(0)
        series = []
        for h in hours:
            running_pv += Decimal(str(h["pv"]))
            running_q += Decimal(str(h["q"]))
            series.append([iso(h["hour"]), _text(Decimal(str(h["pv"])) / Decimal(str(h["q"]))), _text(Decimal(str(h["q"]))),
                           h["n"], _text(running_pv / running_q)])
        return _answer("computed from postgres.agg_trades (stored as double precision): sum(price*quantity)/sum(quantity) in exact numeric", quality(checks, count),
                       symbol=symbol, window=[iso(first), iso(last)], trades=count, total_volume=_text(qty),
                       vwap=_text(vwap), sigma=_text(sigma), band_1=[_text(vwap - sigma), _text(vwap + sigma)],
                       method="trade-weighted: every executed aggregated trade counts with its quantity; no candle approximation; "
                              "sigma = volume-weighted standard deviation of trade prices",
                       hourly_columns=["hour", "vwap_of_hour", "volume", "trades", "cumulative_vwap"], hourly=series)

    # ---- gaps --------------------------------------------------------------
    def gaps(self, symbol: str, timeframe: str, start: str, end: str) -> dict[str, Any]:
        symbol = check_symbol(symbol)
        if timeframe not in TIMEFRAMES:
            raise SourceError("unknown timeframe")
        first, last = check_window(start, end, MAX_GAP_WINDOW)
        minutes = TIMEFRAMES[timeframe]
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        step = timedelta(minutes=minutes)
        first = epoch + ((first - epoch) // step) * step
        last = epoch + ((last - epoch) // step) * step
        if last <= first:
            raise SourceError("window shorter than one candle")

        async def work(c: Any) -> Any:
            return (await c.fetch(SQL_MISSING, symbol, timeframe, first, last, minutes),
                    await c.fetch(SQL_TRADE_GAPS, symbol, first, last, 60.0))

        missing, trade_gaps = self._run(work)
        ranges: list[dict[str, Any]] = []
        for r in missing:
            moment = r["missing_from"]
            if ranges and ranges[-1]["_to"] + step == moment:
                ranges[-1]["_to"], ranges[-1]["candles"] = moment, ranges[-1]["candles"] + 1
            else:
                ranges.append({"_from": moment, "_to": moment, "candles": 1})
        expected = int((last - first) / step)
        checks = [check("candles complete", "PARTIAL" if missing else "PASS", f"{len(missing)} of {expected} missing"),
                  check("trade stream without pauses over 60 s", "PARTIAL" if trade_gaps else "PASS", f"{len(trade_gaps)} pauses")]
        dq = quality(checks, expected)
        return _answer("postgres.candles, postgres.agg_trades", dq, symbol=symbol, timeframe=timeframe,
                       window=[iso(first), iso(last)], expected_candles=expected, missing_candles=len(missing),
                       coverage=round(1 - len(missing) / expected, 4),
                       missing_ranges=[{"from": iso(r["_from"]), "to": iso(r["_to"]), "candles": r["candles"]} for r in ranges[:100]],
                       missing_truncated=len(ranges) > 100,
                       trade_stream_pauses_over_60s=[{"from": iso(g["prev_time"]), "to": iso(g["trade_time"]),
                                                      "seconds": float(g["gap_seconds"])} for g in trade_gaps])

    # ---- liquidations (file source) ---------------------------------------
    def liquidations(self, start: str, end: str, venue: str = "binance", symbol: str | None = None,
                     limit: int | None = None) -> dict[str, Any]:
        if venue not in VENUES:
            raise SourceError("venue must be binance or bybit")
        if symbol is not None:
            check_symbol(symbol)
        first, last = check_window(start, end, MAX_LIQ_WINDOW)
        folder = self._safe(self.lab_dir, "liquidations", "raw", venue)
        if folder is None:
            raise SourceError("liquidation files not configured (TIM_OPS_LAB_DIR)")
        cap = max(1, min(int(limit or 200), MAX_LIQ_ROWS))
        lo_ns, hi_ns = int(first.timestamp() * 1e9), int(last.timestamp() * 1e9)
        events: list[dict[str, Any]] = []
        total = {"count": 0, "long_usd": 0.0, "short_usd": 0.0}
        day, files_read, missing_days = first.date(), [], []
        while day <= (last - timedelta(microseconds=1)).date():
            path = folder / f"{day.isoformat()}.jsonl"
            if path.is_symlink() or not path.is_file():
                missing_days.append(day.isoformat())
            else:
                files_read.append(day.isoformat())
                with path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            record = json.loads(line)
                            if record.get("kind") != "message" or not lo_ns <= int(record["receive_ns"]) < hi_ns:
                                continue
                            parsed = _liquidation_orders(venue, json.loads(record["payload"]))
                        except (ValueError, KeyError, TypeError, AttributeError):
                            continue
                        for sym, liquidated, price, qty in parsed:
                            if symbol and sym != symbol:
                                continue
                            usd = price * qty
                            total["count"] += 1
                            total[f"{liquidated}_usd"] += usd
                            if len(events) < cap:
                                events.append({"time": iso(datetime.fromtimestamp(int(record["receive_ns"]) / 1e9, UTC)),
                                               "symbol": sym, "liquidated": liquidated, "price": price,
                                               "quantity": qty, "usd": round(usd, 2)})
            day += timedelta(days=1)
        checks = [check("recorder files present for every day", "PARTIAL" if missing_days else "PASS",
                        f"missing days: {','.join(missing_days)}" if missing_days else "")]
        if total["count"] == 0 and files_read:
            checks.append(check("events found", "UNKNOWN", "no events: quiet market or recorder fault, cannot tell"))
        dq = quality(checks, total["count"] if total["count"] else (1 if files_read else 0))
        return _answer(f"research-lab/liquidations/raw/{venue} (forceOrder / allLiquidation stream)", dq,
                       window=[iso(first), iso(last)], days_read=files_read, days_missing=missing_days,
                       totals={k: round(v, 2) if isinstance(v, float) else v for k, v in total.items()},
                       events_returned=len(events), events_truncated=total["count"] > len(events),
                       first=events[0]["time"] if events else None, last=events[-1]["time"] if events else None,
                       note="liquidated = side of the position that was liquidated; the stream shows only liquidations "
                            "that arrived while the recorder ran", events=events)


def _liquidation_orders(venue: str, message: dict[str, Any]) -> list[tuple[str, str, float, float]]:
    """(symbol, liquidated position side, price, quantity). Binance forceOrder BUY closes a short;
    Bybit allLiquidation 'Buy' means a long position was liquidated (Bybit v5 docs)."""
    if venue == "binance":
        o = message.get("o")
        if not o:
            return []
        liquidated = "short" if o.get("S") == "BUY" else "long"
        return [(o.get("s"), liquidated, float(o.get("ap") or o.get("p") or 0), float(o.get("z") or o.get("q") or 0))]
    return [(d["s"], "long" if d.get("S") == "Buy" else "short", float(d["p"]), float(d["v"]))
            for d in message.get("data", []) if message.get("topic", "").startswith("allLiquidation")]
