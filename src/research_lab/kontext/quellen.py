"""Free public context feeds for BTC (no key, no account, read-only GET): funding, open interest, spot price, volatility.

Every minute one raw answer per source is appended to ``<root>/quellen/YYYY-MM-DD.jsonl.gz`` (one gzip member per line,
so a cut-off write loses one line). Row: ``{"source", "recv_ms", "ok", "data" | "error"}``; ``data`` is the answer unchanged.
A failing source writes an error row and never stops the others. Sources: Bybit (linear ticker incl. funding + OI),
OKX (funding, open interest), Coinbase and Kraken (spot ticker), Deribit (volatility index DVOL, last hour).

    python -m src.research_lab.kontext quellen --root ~/Documents/TIM/marktdaten/kontext [--seconds 120]
"""
from __future__ import annotations

import gzip
import json
import logging
import threading
import time
import urllib.request
import zlib
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("kontext-quellen")
INTERVAL = 60.0
TIMEOUT = 10.0
Fetch = Callable[[str], Any]


def sources(now_ms: int) -> dict[str, str]:
    return {
        "bybit_ticker": "https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT",
        "okx_funding": "https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP",
        "okx_oi": "https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=BTC-USDT-SWAP",
        "coinbase_ticker": "https://api.exchange.coinbase.com/products/BTC-USD/ticker",
        "kraken_ticker": "https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
        "deribit_dvol": ("https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&resolution=60"
                         f"&start_timestamp={now_ms - 3_600_000}&end_timestamp={now_ms}"),
    }


def fetch_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "tim-kontext/1"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - fixed https URLs above
        return json.loads(response.read())


def poll_once(fetch: Fetch = fetch_json, now_ms: int | None = None) -> list[dict[str, Any]]:
    """One row per source. ``recv_ms`` is taken right after each answer (or failure), so a round that crosses UTC
    midnight puts each row into the file of the day it really arrived. ``now_ms`` only fixes the clock for tests."""
    start_ms = int(time.time() * 1000) if now_ms is None else now_ms
    rows = []
    for name, url in sources(start_ms).items():
        try:
            data = fetch(url)
            rows.append({"source": name, "recv_ms": _now(now_ms), "ok": True, "data": data})
        except Exception as exc:  # one broken source must not stop the others
            rows.append({"source": name, "recv_ms": _now(now_ms), "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"[:200]})
    return rows


def _now(fixed_ms: int | None) -> int:
    return int(time.time() * 1000) if fixed_ms is None else fixed_ms


def day_file(root: Path, recv_ms: int) -> Path:
    day = datetime.fromtimestamp(recv_ms / 1000, timezone.utc).strftime("%Y-%m-%d")
    return root / "quellen" / f"{day}.jsonl.gz"


def append(rows: list[Mapping[str, Any]], root: Path) -> None:
    for row in rows:
        path = day_file(root, int(row["recv_ms"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        with path.open("ab") as handle:
            handle.write(gzip.compress(line))


def read_day(root: Path, recv_ms: int) -> list[dict[str, Any]]:
    path = day_file(root, recv_ms)
    if not path.exists():
        return []
    return _read_members(path.read_bytes())


def _read_members(raw: bytes) -> list[dict[str, Any]]:
    """Rows of a file made of one gzip member per line. A cut-off last member (killed write) is dropped, the rows
    before it stay readable."""
    rows: list[dict[str, Any]] = []
    while raw:
        decoder = zlib.decompressobj(wbits=31)
        try:
            text = decoder.decompress(raw)
        except zlib.error:
            break
        if not decoder.eof:
            break
        try:
            rows.extend(json.loads(line) for line in text.decode().splitlines() if line.strip())
        except ValueError:
            break
        raw = decoder.unused_data
    return rows


MIN_INTERVAL = 30.0


def run(root: Path, stop: threading.Event, interval: float = INTERVAL, fetch: Fetch = fetch_json,
        seconds: float | None = None) -> int:
    """Poll until ``stop`` is set (or ``seconds`` passed); returns the number of rows written."""
    interval = max(interval, MIN_INTERVAL) if interval else 0.0  # 0 only for tests; real runs never poll faster than 30 s
    started, written = time.monotonic(), 0
    while not stop.is_set():
        rows = poll_once(fetch)
        append(rows, root)
        written += len(rows)
        failed = [r["source"] for r in rows if not r["ok"]]
        if failed:
            log.warning("sources failed: %s", ",".join(failed))
        if seconds is not None and time.monotonic() - started >= seconds:
            break
        stop.wait(interval)
    return written
