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
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    rows = []
    for name, url in sources(now_ms).items():
        try:
            rows.append({"source": name, "recv_ms": now_ms, "ok": True, "data": fetch(url)})
        except Exception as exc:  # one broken source must not stop the others
            rows.append({"source": name, "recv_ms": now_ms, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]})
    return rows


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
    with gzip.open(path, "rb") as handle:
        return [json.loads(line) for line in handle.read().decode().splitlines() if line.strip()]


def run(root: Path, stop: threading.Event, interval: float = INTERVAL, fetch: Fetch = fetch_json,
        seconds: float | None = None) -> int:
    """Poll until ``stop`` is set (or ``seconds`` passed); returns the number of rows written."""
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
