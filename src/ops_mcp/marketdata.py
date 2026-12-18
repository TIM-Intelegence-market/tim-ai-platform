"""Read-only market data for the tim-ops MCP server (ChatGPT via CCB bridge/tunnel).

Candles, aggregated trades, volume profile, orderflow (delta/CVD), liquidations
and gap reports. Every answer names its source, the first and last timestamp
and the missing ranges it knows about. Nothing here can write:

* Postgres is opened with default_transaction_read_only, every read runs in a
  READ ONLY transaction, a session that does not report itself read-only is
  refused, and statements are fixed strings (only values are bound).
* File sources (liquidation JSONL, recorder folders, daily trade manifest) are
  opened for reading only and only below configured roots; no symlinks.
* Windows overlapping the 2025 holdout are refused; row counts are capped.
* No account, key or trading function exists in this module.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime, timedelta, timezone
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
MAX_PROFILE_WINDOW = timedelta(hours=48)
MAX_ORDERFLOW_WINDOW = timedelta(days=7)
MAX_GAP_WINDOW = timedelta(days=31)
MAX_LIQ_WINDOW = timedelta(days=2)
MAX_LIQ_ROWS = 500
HOLDOUT_START = datetime(2025, 1, 1, tzinfo=UTC)
HOLDOUT_END = datetime(2026, 1, 1, tzinfo=UTC)
READ_ONLY_SETTINGS = {"default_transaction_read_only": "on"}
READ_ONLY_CHECK = "SHOW default_transaction_read_only"
VENUES = ("binance", "bybit")

SQL_NOW = "SELECT clock_timestamp()"
SQL_CANDLE_RANGE = ("SELECT timeframe, count(*) AS n, min(open_time) AS first_at, "
                    "max(open_time) AS last_at FROM candles WHERE symbol=$1 GROUP BY timeframe")
SQL_TRADE_RANGE = ("SELECT count(*) AS n, min(trade_time) AS first_at, max(trade_time) AS last_at "
                   "FROM agg_trades WHERE symbol=$1")
SQL_OBS_RANGE = ("SELECT count(*) AS n, min(observed_at) AS first_at, max(observed_at) AS last_at "
                 "FROM orderflow_observations WHERE symbol=$1")
SQL_CANDLES = (
    "SELECT open_time, close_time, open, high, low, close, volume, trade_count, closed "
    "FROM candles WHERE symbol=$1 AND timeframe=$2 AND open_time >= $3 AND open_time < $4 "
    "ORDER BY open_time LIMIT $5")
SQL_TRADES = (
    "SELECT aggregate_trade_id, trade_time, price, quantity, buyer_is_maker, ingest_timestamp "
    "FROM agg_trades WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3 "
    "ORDER BY trade_time, aggregate_trade_id LIMIT $4")
SQL_PROFILE = (
    "SELECT floor(price / $4::float8) * $4::float8 AS level, sum(quantity) AS volume, "
    "sum(quantity) FILTER (WHERE NOT buyer_is_maker) AS buy_volume, "
    "sum(quantity) FILTER (WHERE buyer_is_maker) AS sell_volume, count(*) AS trades "
    "FROM agg_trades WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3 "
    "GROUP BY 1 ORDER BY 1")
SQL_ORDERFLOW = (
    "SELECT date_bin(make_interval(mins => $4::int), trade_time, TIMESTAMPTZ '1970-01-01') AS bucket, "
    "sum(quantity) FILTER (WHERE NOT buyer_is_maker) AS buy_volume, "
    "sum(quantity) FILTER (WHERE buyer_is_maker) AS sell_volume, count(*) AS trades, "
    "(array_agg(price ORDER BY trade_time, aggregate_trade_id))[1] AS open, max(price) AS high, "
    "min(price) AS low, (array_agg(price ORDER BY trade_time DESC, aggregate_trade_id DESC))[1] AS close "
    "FROM agg_trades WHERE symbol=$1 AND trade_time >= $2 AND trade_time < $3 GROUP BY 1 ORDER BY 1")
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


def check_window(start: str, end: str, longest: timedelta) -> tuple[datetime, datetime]:
    first, last = parse_time(start, "start"), parse_time(end, "end")
    if last <= first:
        raise SourceError("end must be after start")
    if last - first > longest:
        raise SourceError(f"window too long, at most {longest}")
    if first < HOLDOUT_END and last > HOLDOUT_START:
        raise SourceError("window touches the 2025 holdout, which needs Uzi's explicit word")
    return first, last


def check_symbol(symbol: str) -> str:
    if not SYMBOL.fullmatch(symbol or ""):
        raise SourceError("symbol must match [A-Z0-9]{2,20}")
    return symbol


def _num(value: Any) -> Any:
    return float(value) if value is not None and not isinstance(value, (int, bool)) else value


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


class MarketDataReader:
    """Postgres plus read-only file sources. Every call is a bounded read."""

    def __init__(self, dsn: str | None, lab_dir: Path | None = None, orderbook_dir: Path | None = None,
                 bitunix_dir: Path | None = None,
                 connect: Callable[..., Awaitable[Any]] | None = None) -> None:
        self.dsn = dsn or None
        self.lab_dir, self.orderbook_dir, self.bitunix_dir = lab_dir, orderbook_dir, bitunix_dir
        self._connect = connect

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
                return await work(connection)
        except SourceError:
            raise
        except Exception as error:
            raise SourceError(f"market query failed: {type(error).__name__}") from None
        finally:
            await connection.close()

    # ---- inventory ---------------------------------------------------------
    def inventory(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        symbol = check_symbol(symbol)

        async def work(c: Any) -> dict[str, Any]:
            now = await c.fetchval(SQL_NOW)
            candles = await c.fetch(SQL_CANDLE_RANGE, symbol)
            trades = await c.fetchrow(SQL_TRADE_RANGE, symbol)
            obs = await c.fetchrow(SQL_OBS_RANGE, symbol)
            return {"now": now, "candles": candles, "trades": trades, "obs": obs}

        db = self._run(work)
        sources: list[dict[str, Any]] = []
        for row in sorted(db["candles"], key=lambda r: TIMEFRAMES.get(r["timeframe"], 0)):
            sources.append({"data": f"candles {row['timeframe']}", "source": "postgres.candles (live Binance, TIM-built)",
                            "rows": row["n"], "first": iso(row["first_at"]), "last": iso(row["last_at"])})
        t = db["trades"]
        sources.append({"data": "trades (aggregated)", "source": "postgres.agg_trades (Binance spot aggTrade, live)",
                        "rows": t["n"], "first": iso(t["first_at"]), "last": iso(t["last_at"])})
        sources.append({"data": "volume profile / orderflow (delta, CVD)",
                        "source": "computed on request from postgres.agg_trades",
                        "rows": t["n"], "first": iso(t["first_at"]), "last": iso(t["last_at"])})
        o = db["obs"]
        sources.append({"data": "orderflow observations", "source": "postgres.orderflow_observations (rule outputs)",
                        "rows": o["n"], "first": iso(o["first_at"]), "last": iso(o["last_at"])})
        sources.extend(self._file_sources())
        gaps = self._known_gaps(db, sources)
        return {"status": "ok", "read_only": True, "symbol": symbol, "as_of": iso(db["now"]),
                "sources": sources, "known_gaps": gaps,
                "holdout": "2025 is excluded from every tool"}

    def _file_sources(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        manifest = self._safe(self.lab_dir, "aggtrades", "manifest.json")
        if manifest and manifest.is_file():
            days = sorted(json.loads(manifest.read_text(encoding="utf-8")))
            out.append({"data": "historical daily trades + prices (reduced)",
                        "source": "research-lab/aggtrades (Binance Vision spot aggTrades BTCUSDT, file only)",
                        "rows": len(days), "unit": "days", "first": days[0] if days else None,
                        "last": days[-1] if days else None, "access": "inventory only, not served by a tool yet"})
        liq = self._safe(self.lab_dir, "liquidations", "raw")
        for venue in VENUES:
            folder = liq / venue if liq else None
            if folder and folder.is_dir():
                days = sorted(p.stem for p in folder.glob("*.jsonl"))
                out.append({"data": f"liquidations {venue}", "source": f"research-lab/liquidations/raw/{venue} (forceOrder stream)",
                            "rows": len(days), "unit": "days", "first": days[0] if days else None,
                            "last": days[-1] if days else None})
        for label, root in (("orderbook depth binance", self._safe(self.orderbook_dir, "BTCUSDT")),
                            ("bitunix recorder", self._safe(self.bitunix_dir, "BTCUSDT"))):
            if root and root.is_dir():
                days = sorted({p.name.split(".")[0] for p in root.glob("*.jsonl.gz")})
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
        if files:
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
        rows = self._run(lambda c: c.fetch(SQL_CANDLES, symbol, timeframe, first, last, cap + 1))
        step = timedelta(minutes=TIMEFRAMES[timeframe])
        cut = rows[:cap]
        missing = []
        for a, b in zip(cut, cut[1:]):
            if b["open_time"] - a["open_time"] > step:
                missing.append({"after": iso(a["open_time"]), "before": iso(b["open_time"]),
                                "candles": int((b["open_time"] - a["open_time"]) / step) - 1})
        return {"status": "ok", "read_only": True, "source": "postgres.candles", "symbol": symbol, "timeframe": timeframe,
                "window": [iso(first), iso(last)], "count": len(cut), "truncated": len(rows) > cap,
                "first": iso(cut[0]["open_time"]) if cut else None, "last": iso(cut[-1]["open_time"]) if cut else None,
                "gaps_inside_result": missing[:50],
                "columns": ["open_time", "open", "high", "low", "close", "volume", "trade_count", "closed"],
                "rows": [[iso(r["open_time"]), r["open"], r["high"], r["low"], r["close"], r["volume"],
                          r["trade_count"], r["closed"]] for r in cut]}

    def trades(self, symbol: str, start: str, end: str, limit: int | None) -> dict[str, Any]:
        symbol = check_symbol(symbol)
        first, last = check_window(start, end, MAX_TRADE_WINDOW)
        cap = max(1, min(int(limit or 500), MAX_TRADES))
        rows = self._run(lambda c: c.fetch(SQL_TRADES, symbol, first, last, cap + 1))
        cut = rows[:cap]
        return {"status": "ok", "read_only": True, "source": "postgres.agg_trades (Binance spot aggTrade)",
                "symbol": symbol, "window": [iso(first), iso(last)], "count": len(cut), "truncated": len(rows) > cap,
                "first": iso(cut[0]["trade_time"]) if cut else None, "last": iso(cut[-1]["trade_time"]) if cut else None,
                "side_rule": "buyer_is_maker=false means aggressive buy",
                "columns": ["aggregate_trade_id", "trade_time", "price", "quantity", "buyer_is_maker"],
                "rows": [[r["aggregate_trade_id"], iso(r["trade_time"]), r["price"], r["quantity"],
                          r["buyer_is_maker"]] for r in cut]}

    # ---- volume profile / orderflow ---------------------------------------
    def volume_profile(self, symbol: str, start: str, end: str, bin_size: float) -> dict[str, Any]:
        symbol = check_symbol(symbol)
        first, last = check_window(start, end, MAX_PROFILE_WINDOW)
        if not 0.01 <= float(bin_size) <= 10000:
            raise SourceError("bin_size must be between 0.01 and 10000")
        rows = self._run(lambda c: c.fetch(SQL_PROFILE, symbol, first, last, float(bin_size)))
        levels = [{"price": r["level"], "volume": _num(r["volume"]), "buy": _num(r["buy_volume"] or 0),
                   "sell": _num(r["sell_volume"] or 0), "trades": r["trades"]} for r in rows]
        total = sum(level["volume"] for level in levels)
        poc = max(levels, key=lambda level: level["volume"]) if levels else None
        value_area = None
        if poc:
            chosen, volume = {poc["price"]}, poc["volume"]
            order = sorted(levels, key=lambda level: level["price"])
            index = next(i for i, level in enumerate(order) if level["price"] == poc["price"])
            lo = hi = index
            while volume < 0.7 * total and (lo > 0 or hi < len(order) - 1):
                below = order[lo - 1]["volume"] if lo > 0 else -1
                above = order[hi + 1]["volume"] if hi < len(order) - 1 else -1
                if above >= below:
                    hi += 1
                    volume += order[hi]["volume"]
                else:
                    lo -= 1
                    volume += order[lo]["volume"]
            value_area = {"low": order[lo]["price"], "high": order[hi]["price"] + float(bin_size)}
        return {"status": "ok", "read_only": True, "source": "computed from postgres.agg_trades",
                "symbol": symbol, "window": [iso(first), iso(last)], "bin_size": float(bin_size),
                "total_volume": total, "poc": poc["price"] if poc else None, "value_area_70": value_area,
                "levels_count": len(levels), "levels": levels[:2000], "truncated": len(levels) > 2000}

    def orderflow(self, symbol: str, timeframe: str, start: str, end: str) -> dict[str, Any]:
        symbol = check_symbol(symbol)
        if timeframe not in TIMEFRAMES:
            raise SourceError("unknown timeframe")
        first, last = check_window(start, end, MAX_ORDERFLOW_WINDOW)
        minutes = TIMEFRAMES[timeframe]

        async def work(c: Any) -> Any:
            return (await c.fetch(SQL_ORDERFLOW, symbol, first, last, minutes),
                    await c.fetch(SQL_OBSERVATIONS, symbol, first, last))

        rows, obs = self._run(work)
        cvd, out = 0.0, []
        for r in rows[:MAX_CANDLES]:
            delta = float(r["buy_volume"] or 0) - float(r["sell_volume"] or 0)
            cvd += delta
            out.append([iso(r["bucket"]), r["open"], r["high"], r["low"], r["close"], _num(r["buy_volume"] or 0),
                        _num(r["sell_volume"] or 0), delta, cvd, r["trades"]])
        return {"status": "ok", "read_only": True, "source": "computed from postgres.agg_trades; observations from postgres.orderflow_observations",
                "symbol": symbol, "timeframe": timeframe, "window": [iso(first), iso(last)],
                "columns": ["bucket_start", "open", "high", "low", "close", "buy_volume", "sell_volume", "delta", "cvd", "trades"],
                "cvd_starts_at_zero_at_window_start": True, "count": len(out), "truncated": len(rows) > MAX_CANDLES,
                "first": out[0][0] if out else None, "last": out[-1][0] if out else None,
                "rows": out, "rule_observations": [{"kind": o["kind"], "count": o["n"]} for o in obs]}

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
        return {"status": "ok", "read_only": True, "source": "postgres.candles, postgres.agg_trades",
                "symbol": symbol, "timeframe": timeframe, "window": [iso(first), iso(last)],
                "expected_candles": expected, "missing_candles": len(missing),
                "coverage": round(1 - len(missing) / expected, 4),
                "missing_ranges": [{"from": iso(r["_from"]), "to": iso(r["_to"]), "candles": r["candles"]} for r in ranges[:100]],
                "missing_truncated": len(ranges) > 100,
                "trade_stream_pauses_over_60s": [{"from": iso(g["prev_time"]), "to": iso(g["trade_time"]),
                                                  "seconds": float(g["gap_seconds"])} for g in trade_gaps]}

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
        return {"status": "ok", "read_only": True, "source": f"research-lab/liquidations/raw/{venue} (forceOrder / allLiquidation stream)",
                "window": [iso(first), iso(last)], "days_read": files_read, "days_missing": missing_days,
                "totals": {k: round(v, 2) if isinstance(v, float) else v for k, v in total.items()},
                "events_returned": len(events), "events_truncated": total["count"] > len(events),
                "first": events[0]["time"] if events else None, "last": events[-1]["time"] if events else None,
                "note": "liquidated = side of the position that was liquidated; stream shows only liquidations that arrived while the recorder ran; see days_missing",
                "events": events}
