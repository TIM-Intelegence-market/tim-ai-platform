"""TIM OPS MCP server (#152 M3, M3b): line-delimited JSON-RPC 2.0 over stdio,
same conventions and argument validation as src/graph_mcp/mcp_server.py.
Every tool is read-only; errors are structured results, never tracebacks."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

from src.graph_mcp.mcp_server import PROTOCOL_VERSION, ToolError, _validate_arguments
from src.ops_mcp import SCHEMA_VERSION, SERVER_NAME
from src.ops_mcp.coverage import MAX_HOURS, SYMBOL, TIMEFRAMES, CoverageReader
from src.ops_mcp.approvals import load_approved
from src.ops_mcp.datafiles import DataArea
from src.ops_mcp.filearea import FileArea, parse_roots
from src.ops_mcp.marketdata import TIMEFRAMES as MD_TIMEFRAMES, MarketDataReader
from src.ops_mcp.readers import MAX_LIMIT, ResearchReader, SourceError, TaskReader
from src.ops_mcp.trading import JOURNALS, TradingReader
from src.task_engine.model import TaskState


def _schema(properties: dict, required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


_LIMIT = {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT}}

TOOLS: list[dict[str, Any]] = [
    {"name": "ops_health", "description": "Server liveness and which sources are configured",
     "inputSchema": _schema({}, [])},
    {"name": "task_summary", "description": "Task Engine counts by state (read-only)",
     "inputSchema": _schema({}, [])},
    {"name": "task_list", "description": "Task Engine tasks, filtered by state/type, bounded",
     "inputSchema": _schema({"state": {"type": "string",
                                       "enum": [s.value for s in TaskState]},
                             "type": {"type": "string", "minLength": 1}, **_LIMIT}, [])},
    {"name": "task_get", "description": "One task with transition history, evidence, checkpoints",
     "inputSchema": _schema({"task_id": {"type": "string", "minLength": 1}}, ["task_id"])},
    {"name": "tool_health", "description": "Agent tool probes (Serena, graph, Obsidian, Ollama, ...)",
     "inputSchema": _schema({}, [])},
    {"name": "research_register", "description": "Research Lab hypothesis register: chain check, m, statuses",
     "inputSchema": _schema({}, [])},
    {"name": "research_reports", "description": "Committed Research Lab report files",
     "inputSchema": _schema({}, [])},
    {"name": "research_report", "description": "Per-variant train/validation summary of one report",
     "inputSchema": _schema({"name": {"type": "string", "minLength": 1}, **_LIMIT}, ["name"])},
    {"name": "data_coverage",
     "description": "Candle coverage, missing ranges and open ingestion gaps (Postgres, read-only)",
     "inputSchema": _schema({"symbol": {"type": "string", "minLength": 2},
                             "timeframe": {"type": "string", "enum": list(TIMEFRAMES)},
                             "hours": {"type": "integer", "minimum": 1, "maximum": MAX_HOURS},
                             **_LIMIT}, [])},
    {"name": "plan_journal",
     "description": "One TIM paper plan journal: summary and latest entries (read-only)",
     "inputSchema": _schema({"journal": {"type": "string", "enum": list(JOURNALS)}, **_LIMIT}, ["journal"])},
    {"name": "live_status", "description": "Public status file of the Kraken live test (read-only, no keys)",
     "inputSchema": _schema({}, [])},
    {"name": "orderflow_live",
     "description": "Live orderflow state: wave (direction, strength, phase), levels with absorption/imbalance, perp delta (read-only)",
     "inputSchema": _schema({}, [])},
    {"name": "ki_filter", "description": "KI1 shadow filter: rules alone vs rules plus AI, latest judgements",
     "inputSchema": _schema({**_LIMIT}, [])},
    {"name": "market_snapshot",
     "description": "Latest closed candles with volume and delta from TIM's Postgres (read-only)",
     "inputSchema": _schema({"symbol": {"type": "string", "minLength": 2},
                             "timeframe": {"type": "string", "enum": ["15m", "1h", "4h", "1d"]},
                             "candles": {"type": "integer", "minimum": 1, "maximum": 96}}, [])},
]

_SYM = {"symbol": {"type": "string", "minLength": 2}}
_WIN = {"start": {"type": "string", "minLength": 10}, "end": {"type": "string", "minLength": 10}}
_TF = {"timeframe": {"type": "string", "enum": list(MD_TIMEFRAMES)}}
TOOLS += [
    {"name": "market_inventory",
     "description": "All market data sources with first/last timestamp, rows and known gaps (read-only)",
     "inputSchema": _schema({**_SYM}, [])},
    {"name": "market_candles",
     "description": "Historical/current candles with source, timestamps and gaps inside the result",
     "inputSchema": _schema({**_SYM, **_TF, **_WIN, "limit": {"type": "integer", "minimum": 1, "maximum": 2000}},
                            ["timeframe", "start", "end"])},
    {"name": "market_trades", "description": "Aggregated trades, window at most 1 hour, max 1000 rows",
     "inputSchema": _schema({**_SYM, **_WIN, "limit": {"type": "integer", "minimum": 1, "maximum": 1000}},
                            ["start", "end"])},
    {"name": "market_volume_profile",
     "description": "Volume profile (POC, 70% value area, buy/sell per level), window at most 48 hours",
     "inputSchema": _schema({**_SYM, **_WIN, "bin_size": {"type": "number", "minimum": 0.01, "maximum": 10000}},
                            ["start", "end", "bin_size"])},
    {"name": "market_orderflow",
     "description": "Buy/sell volume, delta and CVD per candle plus rule observation counts, window at most 7 days",
     "inputSchema": _schema({**_SYM, **_TF, **_WIN}, ["timeframe", "start", "end"])},
    {"name": "market_liquidations",
     "description": "Liquidation events and totals from the recorded forceOrder stream, window at most 2 days",
     "inputSchema": _schema({"venue": {"type": "string", "enum": ["binance", "bybit"]}, **_SYM, **_WIN,
                             "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, ["start", "end"])},
    {"name": "market_footprint",
     "description": "Footprint bars (bid/ask volume per price level and candle), window at most 2 hours",
     "inputSchema": _schema({**_SYM, **_TF, **_WIN, "tick": {"type": "number", "minimum": 0.01, "maximum": 10000}},
                            ["timeframe", "start", "end", "tick"])},
    {"name": "market_vwap",
     "description": "Trade-based VWAP (sum price*qty / sum qty over executed trades) with sigma bands and hourly values, window at most 7 days",
     "inputSchema": _schema({**_SYM, **_WIN}, ["start", "end"])},
    {"name": "files_roots", "description": "Readable roots (code, docs, studies, logs) and the rules for them",
     "inputSchema": _schema({}, [])},
    {"name": "files_list", "description": "List a folder inside a root (secrets, .git, 2025 holdout data are hidden)",
     "inputSchema": _schema({"root": {"type": "string", "minLength": 2}, "path": {"type": "string"},
                             "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, ["root"])},
    {"name": "files_read", "description": "Read a text file by line range (max 2000 lines, 256 KB), secrets redacted",
     "inputSchema": _schema({"root": {"type": "string", "minLength": 2}, "path": {"type": "string", "minLength": 1},
                             "offset": {"type": "integer", "minimum": 1}, "limit": {"type": "integer", "minimum": 1, "maximum": 2000}},
                            ["root", "path"])},
    {"name": "files_search", "description": "Literal text search inside a root or folder, bounded",
     "inputSchema": _schema({"root": {"type": "string", "minLength": 2}, "query": {"type": "string", "minLength": 2},
                             "path": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
                            ["root", "query"])},
    {"name": "data_catalog",
     "description": "Recorded data files (perpetual flow, Bybit flow, gamma zones, order book, Bitunix, historical daily files): "
                    "first/last day, missing days, freshness, size. 2025 holdout files are hidden",
     "inputSchema": _schema({}, [])},
    {"name": "data_read",
     "description": "Bounded slice of a recorded data file: JSON Lines/CSV by line range, JSON by key and list range, gzip allowed",
     "inputSchema": _schema({"dataset": {"type": "string", "minLength": 2}, "path": {"type": "string", "minLength": 1},
                             "offset": {"type": "integer", "minimum": 1},
                             "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                             "key": {"type": "string"}}, ["dataset", "path"])},
    {"name": "market_gaps",
     "description": "Missing candles and trade-stream pauses in a window of at most 31 days",
     "inputSchema": _schema({**_SYM, **_TF, **_WIN}, ["timeframe", "start", "end"])},
]


PROFILE_FULL = "full"
PROFILE_CHATGPT = "chatgpt_readonly"
# tools that start local probes (pgrep, a request to the local model server): not part of the ChatGPT read-only access
NOT_IN_CHATGPT_PROFILE = {"tool_health"}


def _default_health() -> dict:
    from src.agent_infra.health import ToolHealthRegistry
    return ToolHealthRegistry().refresh()


class OpsMcpServer:
    def __init__(self, tasks: TaskReader, research: ResearchReader,
                 health: Callable[[], dict] = _default_health,
                 coverage: CoverageReader | None = None,
                 trading: TradingReader | None = None,
                 market: MarketDataReader | None = None, files: FileArea | None = None,
                 data: DataArea | None = None, profile: str = PROFILE_FULL) -> None:
        if profile not in (PROFILE_FULL, PROFILE_CHATGPT):
            raise ValueError("unknown profile")
        self.profile = profile
        self.tasks = tasks
        self.trading = trading or TradingReader(None, None, None)
        self.research = research
        self.coverage = coverage or CoverageReader(None)
        self.market = market or MarketDataReader(None)
        self.files = files or FileArea({})
        self.data = data or DataArea({})
        self.health = health
        self._initialized = False

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        if method == "notifications/initialized":
            return None
        request_id = message.get("id")
        try:
            result = self._dispatch(method, message.get("params") or {})
        except ToolError as error:
            return self._error(request_id, -32000, str(error))
        except SourceError as error:
            return self._error(request_id, -32001, str(error))
        except Exception as error:  # never leak tracebacks
            return self._error(request_id, -32603, f"internal error: {type(error).__name__}")
        if request_id is None:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize":
            self._initialized = True
            return {"protocolVersion": PROTOCOL_VERSION,
                    "serverInfo": {"name": SERVER_NAME, "version": SCHEMA_VERSION},
                    "capabilities": {"tools": {}}}
        if not self._initialized:
            raise ToolError("server not initialized")
        if method == "tools/list":
            return {"tools": [{**tool, "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}
                              for tool in self._tools()]}
        if method == "tools/call":
            return self._call_tool(params.get("name"), params.get("arguments") or {})
        if method == "ping":
            return {}
        raise ToolError(f"unknown method: {method}")

    def _tools(self) -> list[dict[str, Any]]:
        if self.profile == PROFILE_CHATGPT:
            return [tool for tool in TOOLS if tool["name"] not in NOT_IN_CHATGPT_PROFILE]
        return TOOLS

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        schema = next((tool for tool in self._tools() if tool["name"] == name), None)
        if schema is None:
            raise ToolError(f"unknown tool: {name}")
        _validate_arguments(schema["inputSchema"], arguments)
        if name == "ops_health":
            payload = {"status": "ok", "read_only_tim": True, "schema_version": SCHEMA_VERSION,
                       "task_store": "configured" if self.tasks.path else "not_configured",
                       "coverage_db": ("configured" if self.coverage.configured
                                       else "not_configured")}
        elif name == "task_summary":
            payload = self.tasks.summary()
        elif name == "task_list":
            payload = self.tasks.list(arguments.get("state"), arguments.get("type"),
                                      arguments.get("limit"))
        elif name == "task_get":
            payload = self.tasks.get(arguments["task_id"])
        elif name == "tool_health":
            payload = {"status": "ok", "tools": self.health()}
        elif name == "research_register":
            payload = self.research.register()
        elif name == "research_reports":
            payload = self.research.reports()
        elif name == "data_coverage":
            symbol = arguments.get("symbol", "BTCUSDT")
            if not SYMBOL.fullmatch(symbol):
                raise ToolError("argument symbol must match [A-Z0-9]{2,20}")
            payload = self.coverage.coverage(symbol, arguments.get("timeframe", "1m"),
                                             arguments.get("hours", 24), arguments.get("limit"))
        elif name == "plan_journal":
            payload = self.trading.plan_journal(arguments["journal"], arguments.get("limit"))
        elif name == "live_status":
            payload = self.trading.live_status()
        elif name == "orderflow_live":
            payload = self.trading.orderflow_live()
        elif name == "ki_filter":
            payload = self.trading.ki_filter(arguments.get("limit"))
        elif name == "market_snapshot":
            symbol = arguments.get("symbol", "BTCUSDT")
            if not SYMBOL.fullmatch(symbol):
                raise ToolError("argument symbol must match [A-Z0-9]{2,20}")
            payload = self.trading.market_snapshot(symbol, arguments.get("timeframe", "15m"),
                                                   arguments.get("candles", 24))
        elif name.startswith(("files_", "data_")):
            payload = self._files(name, arguments)
        elif name.startswith("market_") and name != "market_snapshot":
            payload = self._market(name, arguments)
        else:
            payload = self.research.report(arguments["name"], arguments.get("limit"))
        return {"content": [{"type": "text",
                             "text": json.dumps(payload, indent=2, sort_keys=True, default=str)}],
                "isError": False}

    def _files(self, name: str, a: dict[str, Any]) -> dict[str, Any]:
        if name == "data_catalog":
            return self.data.catalog()
        if name == "data_read":
            return self.data.read_data(a["dataset"], a["path"], a.get("offset", 1), a.get("limit"), a.get("key"))
        if name == "files_roots":
            return self.files.list_roots()
        if name == "files_list":
            return self.files.list_dir(a["root"], a.get("path", ""), a.get("limit"))
        if name == "files_read":
            return self.files.read(a["root"], a["path"], a.get("offset", 1), a.get("limit"))
        return self.files.search(a["root"], a["query"], a.get("path", ""), a.get("limit"))

    def _market(self, name: str, a: dict[str, Any]) -> dict[str, Any]:
        symbol = a.get("symbol", "BTCUSDT")
        if name == "market_inventory":
            return self.market.inventory(symbol)
        if name == "market_candles":
            return self.market.candles(symbol, a["timeframe"], a["start"], a["end"], a.get("limit"))
        if name == "market_trades":
            return self.market.trades(symbol, a["start"], a["end"], a.get("limit"))
        if name == "market_volume_profile":
            return self.market.volume_profile(symbol, a["start"], a["end"], a["bin_size"])
        if name == "market_orderflow":
            return self.market.orderflow(symbol, a["timeframe"], a["start"], a["end"])
        if name == "market_liquidations":
            return self.market.liquidations(a["start"], a["end"], a.get("venue", "binance"), a.get("symbol"),
                                            a.get("limit"))
        if name == "market_footprint":
            return self.market.footprint(symbol, a["timeframe"], a["start"], a["end"], a["tick"])
        if name == "market_vwap":
            return self.market.vwap(symbol, a["start"], a["end"])
        return self.market.gaps(symbol, a["timeframe"], a["start"], a["end"])

    @staticmethod
    def _error(request_id, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def serve(self, stream_in=None, stream_out=None) -> None:
        stream_in = stream_in or sys.stdin
        stream_out = stream_out or sys.stdout
        for line in stream_in:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                response = self._error(None, -32700, "parse error")
            else:
                response = (self.handle(message) if isinstance(message, dict)
                            else self._error(None, -32600, "invalid request"))
            if response is not None:
                stream_out.write(json.dumps(response, default=str) + "\n")
                stream_out.flush()


def main() -> int:
    from src.research_lab.ki_filter.market import MarketReader

    profile = os.environ.get("TIM_OPS_PROFILE", PROFILE_FULL) or PROFILE_FULL
    approved = load_approved(os.environ.get("TIM_OPS_APPROVED_ROOTS")) if profile == PROFILE_CHATGPT else None
    names = {"TIM_OPS_JOURNAL_DIR": "journal_dir", "TIM_OPS_LIVE_STATUS": "live_status", "TIM_OPS_KI_LOG": "ki_log",
             "TIM_OPS_ORDERFLOW_LIVE": "orderflow_live", "TIM_OPS_TASK_DB": "task_db", "TIM_OPS_LAB_DIR": "lab_dir",
             "TIM_OPS_ORDERBOOK_DIR": "orderbook_dir", "TIM_OPS_BITUNIX_DIR": "bitunix_dir", "TIM_OPS_MCP_ROOT": "repo_root"}

    def _path(name: str) -> Path | None:
        if approved is not None:           # ChatGPT profile: only what the approval manifest lists, never the environment
            return approved["sources"].get(names[name])
        value = os.environ.get(name)
        return Path(value).expanduser() if value else None

    root = (_path("TIM_OPS_MCP_ROOT") or Path(".")).resolve()
    task_db = _path("TIM_OPS_TASK_DB")
    dsn = os.environ.get("TIM_OPS_COVERAGE_DSN")
    trading = TradingReader(_path("TIM_OPS_JOURNAL_DIR"), _path("TIM_OPS_LIVE_STATUS"), _path("TIM_OPS_KI_LOG"),
                            market=MarketReader(dsn), orderflow_live=_path("TIM_OPS_ORDERFLOW_LIVE"))
    if approved is not None:
        # ChatGPT profile: only the approved, curated areas of the manifest; the free-form root variables are not read
        files = FileArea(approved["read"].roots, approved["read"].allow)
        data = DataArea(approved["data"].roots, approved["data"].allow)
    else:
        files = FileArea(parse_roots(os.environ.get("TIM_OPS_READ_ROOTS")))
        data = DataArea(parse_roots(os.environ.get("TIM_OPS_DATA_ROOTS")))
    OpsMcpServer(TaskReader(task_db), ResearchReader(root),
                 coverage=CoverageReader(dsn), trading=trading,
                 market=MarketDataReader(dsn, _path("TIM_OPS_LAB_DIR"), _path("TIM_OPS_ORDERBOOK_DIR"),
                                         _path("TIM_OPS_BITUNIX_DIR"),
                                         expected_role=os.environ.get("TIM_OPS_DB_ROLE", "tim_ops_ro") or "tim_ops_ro"),
                 files=files, data=data, profile=profile).serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
