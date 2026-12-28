"""Data for the interactive TIM chart (/chart): candles and labelled drawings.

Read-only display data, never research data and never orders:

- candles of BTC, ETH, SOL, Monero (XMR) or gold (PAXG) in every Binance interval (public klines, cached
  briefly); the newest, still open candle is shown but flagged ``closed=False``
  and never enters a level,
- drawings: every level as a labelled segment from the moment it formed to the
  newest candle ("1D VAH", "1W POC", "nPOC 1D 24.10."), BOS/MSS as segments
  from the swing to the break, and two automatic trend lines through the last
  confirmed swing highs and lows.

Levels for BTC come from the runtime series (the same data the plan journals
use); ETH, SOL, XMR and gold are display only and fetched on demand. XMR comes from the
USD-M perpetual (Binance ended XMR spot in February 2024), every other symbol from spot. The multi-coin
runtime stays off: nothing here writes to a journal, the database or a plan.
"""

from __future__ import annotations

import json
import math
import threading
import time
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from src.dashboard.chart_model import _nice_step, analytical_series, clean_candles, structure_events, swing_points
from src.options_gamma.snapshot import PROFILE_COLUMNS

# PAXGUSDT = tokenised gold (1 PAXG = 1 troy ounce), the gold market Binance offers with the
# same public klines (Uzi 27.10.2026: gold into the analysis). It trades 24/7, real gold does not.
# XMRUSDT = Monero (Barti 02.11.2026). Binance has no XMR spot market since 20.02.2024, so its
# candles come from the USD-M perpetual (same kline format, /fapi/v1/klines); see XMR_NOTE.
# NDX = Nasdaq-100 index (Uzi 16.11.2026: "den NASDAQ auch im Chart"). Binance has no index market, so its
# candles come from the public Yahoo Finance chart endpoint (^NDX, same source as the P3 stock bars), see INDEX_NOTE.
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XMRUSDT", "PAXGUSDT", "NDX", "USDTD")
SYMBOL_NAMES = {"BTCUSDT": "Bitcoin", "ETHUSDT": "Ethereum", "SOLUSDT": "Solana", "XMRUSDT": "Monero (XMR-Perp)",
                "PAXGUSDT": "Gold (PAXG)", "NDX": "Nasdaq-100", "USDTD": "USDT-Dominanz (USDT.D)"}
INDEX_SYMBOLS = {"NDX": "^NDX"}  # chart symbol -> Yahoo symbol
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval={interval}&range={range}"
# view timeframe -> (Yahoo interval, Yahoo range, aggregate N source bars); others (3m, 6h, 12h, 3d) are not offered for the index
YAHOO_FRAMES = {"1m": ("1m", "7d", 1), "5m": ("5m", "60d", 1), "15m": ("15m", "60d", 1), "30m": ("30m", "60d", 1),
                "1h": ("60m", "2y", 1), "2h": ("60m", "2y", 2), "4h": ("60m", "2y", 4), "1d": ("1d", "10y", 1),
                "1w": ("1wk", "10y", 1), "1M": ("1mo", "max", 1)}
# Symbols without a Binance spot market: klines from the USD-M perpetual instead.
PERP_ONLY = frozenset({"XMRUSDT"})
SPOT_KLINES = "https://api.binance.com/api/v3/klines?"
PERP_KLINES = "https://fapi.binance.com/fapi/v1/klines?"
SYMBOL_TABS = {"PAXGUSDT": "GOLD", "NDX": "NASDAQ", "USDTD": "USDT.D"}
GOLD_NOTE = ("Gold über PAXG (tokenisiertes Gold, 1 PAXG = 1 Feinunze): handelt rund um die Uhr, echtes Gold nicht; "
             "Wochenend-Kerzen und dünnere Liquidität können Level gegenüber XAUUSD verschieben.")
XMR_NOTE = ("Monero über den Binance-Perpetual XMRUSDT (USD-M Futures): Binance hat XMR-Spot im Februar 2024 "
            "eingestellt. Perp-Preis kann durch Funding leicht vom Spotpreis abweichen; reine Anzeige, kein Papier-Trading.")
INDEX_KEY_NOTE = ("Nasdaq-100 über Twelve Data (eigener API-Key) als ETF QQQ (folgt dem Nasdaq-100, Preis etwa ein Vierzigstel des Index; "
                  "der Gratis-Plan liefert den Index NDX nicht): Kerzen nur zu US-Handelszeiten "
                  "(Mo-Fr 15:30-22:00 deutsche Zeit), Wochenende und Nacht ohne Kerzen. Keine Trades, kein Footprint, "
                  "kein Papier-Trading; reine Anzeige zum Vergleich mit BTC.")
INDEX_FOOTPRINT_NOTE = ("Nasdaq: Footprint, Volume Profile und CVD sind eine Näherung aus 1m-Kerzen, keine echten Trades "
                        "(Volumen gleich über die Kerzenspanne verteilt, Käuferanteil nach Lage des Schlusses). Bubbles, OI und Funding gibt es nicht.")
INDEX_SCALED_NOTE = ("Nasdaq-100 in Indexpunkten: Kerzen von QQQ über Twelve Data (eigener API-Key) mal {ratio} "
                     "(letzter gemeinsamer Tagesschluss ^NDX/QQQ, alle 6 h neu); Abweichung zum echten Index meist unter 0,1 %. "
                     "Kerzen nur zu US-Handelszeiten (Mo-Fr 15:30-22:00 deutsche Zeit). Reine Anzeige zum Vergleich mit BTC.")
INDEX_NOTE = ("Nasdaq-100 (^NDX) von Yahoo Finance (öffentlich, inoffiziell, teils verzögert; kein Twelve-Data-Key hinterlegt): Kerzen nur zu US-Handelszeiten "
              "(Mo-Fr 15:30-22:00 deutsche Zeit), Wochenende und Nacht ohne Kerzen. Volumen des Index ist 0, keine Trades, kein Footprint, "
              "kein Papier-Trading; reine Anzeige zum Vergleich mit BTC.")
DEFAULT_SYMBOL = "BTCUSDT"
# Every interval Binance Spot offers, as on TradingView.
VIEW_TIMEFRAMES = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "3d", "1w", "1M")
DEFAULT_VIEW = "30m"
LEVEL_TIMEFRAMES = ("30m", "1h", "4h", "1d", "1w", "1M")  # what the level logic (session map) reads
VIEW_LIMIT = 1000  # candles per view (Binance maximum per request)
LEVEL_LIMIT = 500  # same depth as the runtime chart history
INTERVAL_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400,
                    "6h": 21600, "12h": 43200, "1d": 86400, "3d": 259200, "1w": 604800, "1M": 2678400}
INTRADAY_ONLY = ("session", "ib", "running", "monday")  # not drawn on 1d and above
MAX_STRUCTURE = 6  # newest BOS/MSS segments
STRUCTURE_PIVOT = 3  # candles on each side of a structure swing (journals keep their own width)
TREND_PIVOT = 5  # wider pivots for trend lines than for BOS: only clear swings
PROVENANCE = "BINANCE_PUBLIC_KLINES_CHART_DISPLAY"
FAIL_PAUSE = 30.0  # seconds without exchange requests after a failure (one slow page, not seven)
PREFETCH_WORKERS = 6  # candle requests at the same time; their number stays the same

# Colour per group; the page legend uses the same names.
GROUP_STYLE = {
    "macro": ("#f0b429", "solid"),
    "usdtd_swing": ("#e6e9ef", "solid"),
    "usdtd_sr": ("#8a94a6", "dashed"),
    "usdtd_ema": ("#f5c542", "solid"),
    "day": ("#4c8dff", "solid"),
    "week": ("#b07cff", "solid"),
    "month": ("#ff9f43", "solid"),
    "naked": ("#f5c542", "dashed"),
    "absorb": ("#35d39a", "solid"),  # summed bubbles bring their own colour (buy green, sell red)
    "running": ("#5ec8d8", "dotted"),
    "session": ("#8a94a6", "dotted"),
    "ib": ("#8a94a6", "dashed"),
    "monday": ("#9ccc65", "dashed"),
    "structure": ("#35d39a", "solid"),
    "trend": ("#e879c6", "solid"),
    "quarter": ("#f08c4a", "solid"),
    "year": ("#ff5c9a", "solid"),
    "vwap": ("#3fd0c9", "solid"),
    "vwap_bands": ("#3fd0c9", "dotted"),
    "tpo_month": ("#c8ccd6", "dashed"),
    "fib": ("#c9a227", "dotted"),
    "gamma": ("#ffb020", "solid"),  # each gamma level brings its own colour (gamma_data.LEVEL_STYLE)
    "gamma_ob": ("#ffd24a", "solid"),  # gamma level with a standing order book wall (gamma_zones.py), drawn as a band
    "liq": ("#ff6b3d", "dashed"),  # cluster levels bring their own colour (liquidation_data.LEVEL_COLOR)
    "liqev": ("#ff3d7f", "solid"),  # real liquidations are markers (liquidation_events.py), no lines
}
GROUP_NAMES = {
    "day": "Tag (1D)", "week": "Woche (1W)", "month": "Monat (1M)", "quarter": "Quartal (1Q)", "year": "Jahr (1Y)",
    "vwap": "VWAP (Woche, Monat, Quartal, Jahr)",
    "vwap_bands": "VWAP-Bänder Woche (±1σ, ±2σ, schattiert)", "naked": "naked POC",
    "absorb": "Summen-Blasen (Orders am selben Preis addiert, als Linie)",
    "running": "laufende POCs", "session": "Sessions", "ib": "Initial Balance",
    "structure": "BOS / MSS", "trend": "Trendlinien", "fib": "Fibonacci (letzter Swing)", "tpo": "TPO (Tagesprofil)",
    "tpo_month": "TPO Monat (Zeit, 4h-Blöcke, 50-$-Zeilen)",
    "vp": "Volume Profile (Tag, echte Trades)", "fp": "Footprint (Bid × Ask)",
    "bubbles": "Volume Bubbles (große Market Orders; Perp: Binance + Bybit)",
    "bubbles_exo": "Market Order Bubbles Exo-Stil (Medium ×3, Large ×4,5)",
    "tape": "Großorder-Zonen (mehrere große Market Orders am selben Preis: Anzahl | Käuferanteil)",
    "depth": "Orderbuch live am rechten Rand (Limit-Orders: rot Verkauf, grün Kauf)",
    "monkey": "Monkey Bands (Übergewicht im Orderbuch, bis zu 6 Börsen, nur BTC)",
    "vp_range": "Volume Profile Range (240 Kerzen, 130 Zeilen, VA 70 %, Nodes)",
    "vpoc": "VPOC je Kerze (Delta-Seite, Schwelle 50 %, Trapped)",
    "plans_lagebild": "Lagebild-Trades (ein Gesamturteil, Papier)", "plans_gehirn": "KI-Gehirn-Trades (Papier)",
    "plans_short": "Alte Regel-Pläne 15m", "plans_mid": "Alte Regel-Pläne 1h", "plans_long": "Alte Regel-Pläne 1D",
    "plans_old": "TIM-Pläne Testversionen 30m",
    "gamma": "Options-Gamma (Deribit)",
    "gamma_ob": "Gamma-Level mit Orderbuch-Mauer",
    "gex": "GEX-Profil (Gamma-Exposure je Preisstufe, grün Calls / rot Puts, Deribit)",
    "reading": "TIM-Deutung Englisch (nur angemeldet)", "reading_de": "TIM-Deutung Deutsch (nur angemeldet)",
    "liq": "Liquidations-Heatmap (Modell, keine echten Liquidationen)",
    "liqev": "Liquidationen (echt, Binance + Bybit)",
    "cvd": "CVD Spot vs. Perp", "delta": "Delta Volume je Kerze (gewählter Markt)", "oi": "Open Interest je Börse (Binance, Bybit) + Z-Score (7,5 T, nur Binance)",
    "funding": "Funding Rate (Binance Perp)", "premium": "Coinbase-Premium (USD vs. USDT)",
    "dominance": "BTC- und USDT-Dominanz (täglich)",
    "macro": "Termine (US-CPI, FOMC)",
    "usdtd_swing": "USDT.D: Swing-Hochs und -Tiefs mit Wert",
    "usdtd_sr": "USDT.D: letzte Unterstützung und Widerstand",
    "usdtd_ema": "USDT.D: EMA 20 und EMA 50",
    "overview": "TIM Gesamtbild (Zonen aus allen Ebenen)",
    "monday": "Wochenende und Montag (Hoch, Tief)",
    "elliott": "Elliott Wave (eine mögliche Zählung, 1h, 4h, Tag)",
}
# Footprint, volume profile, delta and bubbles from spot or perp trades (Beirat 29.10.2026, F5); since 09.11.2026
# the levels, value areas, TPO and VWAP follow the chosen market too (plans stay on spot).
MARKETS = {"spot": "Spot", "perp": "Perp"}
DEFAULT_MARKET = "spot"
TPO_DAYS = 6  # finished days drawn as TPO profiles, plus the running day
DAYS_KEPT_TPO = 14  # days the naked tPOC check looks back (same as the trade store, footprint_data.DAYS_KEPT)
TPO_BINS = 40  # price rows per day profile
TPO_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuv"  # 48 half-hour periods from 00:00 UTC
# Month TPO (Uzi 26.11.2026, compared with a reference TPO indicator): time at price per calendar month (00:00 UTC on the 1st),
# one TPO per 4h block, fixed rows of about 0.05 % of price, rounded up (50 USDT for BTC), value area 70 %. The levels sit in the
# middle of their row, as on the reference (TPOC 64925 = row 64900-64950). Finer blocks (30m) move the November 2026
# POC to the other of two almost equal peaks (~75.9k instead of ~64.9k), so the block size matters.
MONTH_TPO_BLOCK_HOURS = 4
MONTH_TPO_PEAK_GAP = 0.02  # a second peak counts when it lies more than 2 % of the month high away from the POC
MONTH_TPO_PEAK_SHARE = 0.9  # ... and has at least 90 % of the POC's blocks
MONTH_TPO_ROW_SHARE = 0.0005  # rounded up to a nice number: 50 USDT for BTC between 50k and 100k
# The earlier 30m test versions start hidden: their many closed trades crowd the candles (Uzi 27.10.2026).
DEFAULT_GROUPS = ("day", "week", "month", "naked", "absorb", "vwap", "vwap_bands", "structure", "trend", "tpo", "tpo_month", "vp", "fp", "bubbles",
                  "plans_lagebild", "plans_gehirn", "gamma", "gamma_ob", "liq", "liqev", "cvd", "oi", "macro", "usdtd_swing", "usdtd_sr", "usdtd_ema")
# TIM's paper plans on the chart (Uzi 27.10.2026: "man kann nicht richtig sehen wo die Entrys von TIM waren").
# Journal key -> (layer, short label); the earlier 30m test versions share one layer.
# Uzi 15.12.2026: the chart shows the Lagebild (one overall verdict) and the KI-Gehirn by default. The old rule journals
# (15m / 1h / 1D horizons) keep counting in the background for the comparison, their layers start hidden. Their label
# names the rule, not the direction: "SHORT" stood for the 15m horizon and read like a short trade on a long.
PLAN_JOURNALS = {"lagebild": ("plans_lagebild", "Lagebild"), "gehirn": ("plans_gehirn", "KI-Gehirn"),
                 "short": ("plans_short", "Regel 15m"), "mid": ("plans_mid", "Regel 1h"), "long": ("plans_long", "Regel 1D"),
                 "tim": ("plans_old", "TIM 30m"), "struct": ("plans_old", "Struktur 30m"), "level": ("plans_old", "Level 30m"),
                 "vp": ("plans_old", "VP 30m")}
# Timeframe each paper journal reads (B2): shown on the chart beside paper and market so a trade mark says where it comes from.
PLAN_TIMEFRAMES = {"lagebild": "1D/4h", "gehirn": "4h/15m/1m", "short": "15m", "mid": "1h", "long": "1D",
                   "tim": "30m", "struct": "30m", "level": "30m", "vp": "30m"}
PLAN_LIMIT = 40  # newest plans drawn per chart
PLAN_SHOWN = {"OPEN", "FILLED", "CLOSED"}
# Fibonacci retracement of the newest swing leg, drawn like TradingView's Fib tool (Uzi 30.10.2026):
# 0 = end of the leg, 1 = its start, zones between the levels, 1.618 beyond the start.
# 0.886 and 0.941 come from the Signalgruppe EDUCATION lesson (02.10.2026): zones where price often reacts.
# Display only, never a signal or a score.
FIB_RATIOS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 0.886, 0.941, 1.0, 1.618)
# A swing counts once price moved this many average candle ranges (ATR) against it (TradingView Auto Fib: 3).
FIB_ATR_MULT = 3.0
FIB_ATR_BARS = 100  # closed candles behind the average range
FIB_MAX_STEPS = 6  # older legs looked at when the newest moves are pullbacks

Fetch = Callable[[str, str, int], list[dict[str, Any]]]


def tab_label(symbol: str) -> str:
    """Short name on the coin tabs: BTC, ETH, SOL, XMR, GOLD."""
    return SYMBOL_TABS.get(symbol, symbol.removesuffix("USDT"))


def kline_url(symbol: str) -> str:
    """Binance kline endpoint for a chart symbol (both answer in the same row format)."""
    return PERP_KLINES if symbol in PERP_ONLY else SPOT_KLINES


def fetch_klines(symbol: str, interval: str, limit: int, perp: bool = False) -> list[dict[str, Any]]:
    """Public Binance klines (spot, USD-M perpetual for ``PERP_ONLY`` or ``perp``), including the open candle (``closed`` False)."""
    if symbol not in SYMBOLS or interval not in INTERVAL_SECONDS:
        raise ValueError("Unsupported symbol or interval")
    if symbol in INDEX_SYMBOLS:
        return fetch_index_klines(symbol, interval, limit)
    query = urlencode({"symbol": symbol, "interval": interval, "limit": max(1, min(int(limit), VIEW_LIMIT))})
    with urlopen((PERP_KLINES if perp else kline_url(symbol)) + query, timeout=10) as response:
        rows = json.load(response)
    if not isinstance(rows, list):
        raise ValueError("Invalid exchange candle response")
    now = datetime.now(timezone.utc)
    result = []
    for row in rows:
        opened = datetime.fromtimestamp(row[0] / 1000, timezone.utc)
        end = datetime.fromtimestamp((row[6] + 1) / 1000, timezone.utc)
        result.append(dict(symbol=symbol, timeframe=interval, open_time=opened.isoformat(), close_time=end.isoformat(),
                           open=float(row[1]), high=float(row[2]), low=float(row[3]), close=float(row[4]),
                           volume=float(row[5]), provenance=PROVENANCE, closed=end <= now))
    return result


def parse_yahoo_klines(payload: Any, symbol: str, interval: str, limit: int, now: datetime | None = None) -> list[dict[str, Any]]:
    """Candles of one Yahoo chart answer in the Binance row format; ``interval`` is the view timeframe.

    2h and 4h are built from hourly bars (floor of the epoch, so the first and last bar of a session can be short).
    A bar is closed once its end has passed; empty bars are dropped.
    """
    frame = YAHOO_FRAMES.get(interval)
    result = ((payload or {}).get("chart") or {}).get("result") or []
    if frame is None or not result:
        raise ValueError(f"{symbol}: no chart result")
    block = result[0]
    quote_ = ((block.get("indicators") or {}).get("quote") or [{}])[0]
    bars = []
    for i, t in enumerate(block.get("timestamp") or []):
        try:
            o, h, lo, c = (float(quote_[k][i]) for k in ("open", "high", "low", "close"))
            vol = quote_.get("volume", [])[i] if i < len(quote_.get("volume") or []) else 0
        except (TypeError, ValueError, KeyError, IndexError):
            continue
        if not all(math.isfinite(v) and v > 0 for v in (o, h, lo, c)):
            continue
        bars.append([int(t), o, h, lo, c, float(vol or 0)])
    bars.sort()
    seconds = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "60m": 3600, "1d": 86400, "1wk": 604800, "1mo": 2678400}[frame[0]]
    size = seconds * frame[2]
    if frame[2] > 1:
        grouped: dict[int, list[list[float]]] = {}
        for bar in bars:
            grouped.setdefault(bar[0] // size * size, []).append(bar)
        bars = [[start, g[0][1], max(b[2] for b in g), min(b[3] for b in g), g[-1][4], sum(b[5] for b in g)]
                for start, g in sorted(grouped.items())]
    now = now or datetime.now(timezone.utc)
    rows = []
    for t, o, h, lo, c, vol in bars[-max(1, min(int(limit), 5000)):]:
        opened = datetime.fromtimestamp(t, timezone.utc)
        end = opened + timedelta(seconds=INTERVAL_SECONDS[interval] if interval != "1M" else seconds)
        rows.append(dict(symbol=symbol, timeframe=interval, open_time=opened.isoformat(), close_time=end.isoformat(),
                         open=o, high=max(h, o, c), low=min(lo, o, c), close=c, volume=vol,
                         provenance="YAHOO_PUBLIC_CHART_DISPLAY", closed=end <= now))
    return rows


def fetch_yahoo_index(symbol: str, interval: str, limit: int) -> list[dict[str, Any]]:
    """Index candles (Nasdaq-100) from the public Yahoo Finance chart endpoint: fallback without a Twelve Data key."""
    from urllib.parse import quote
    from urllib.request import Request

    frame = YAHOO_FRAMES.get(interval)
    if frame is None:
        raise ValueError("Timeframe not offered for the index")
    url = YAHOO_CHART.format(symbol=quote(INDEX_SYMBOLS[symbol]), interval=frame[0], range=frame[1])
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (TIM-dashboard/1.0)", "Accept": "application/json"})
    with urlopen(request, timeout=10) as response:
        raw = response.read(3_000_001)
    if len(raw) > 3_000_000:
        raise ValueError("answer too large")
    return parse_yahoo_klines(json.loads(raw), symbol, interval, limit)


def fetch_index_klines(symbol: str, interval: str, limit: int) -> list[dict[str, Any]]:
    """Index candles: Twelve Data with TIM's API key when one is stored (Uzi 16.11.2026), else Yahoo."""
    from src.dashboard import index_data

    key = index_data.runtime_key()
    if key is not None:
        return index_data.fetch(symbol, interval, limit, key=lambda: key)
    return fetch_yahoo_index(symbol, interval, limit)


class KlineCache:
    """Small in-memory cache so a page full of clicks does not hammer the exchange."""

    def __init__(self, fetch: Fetch | None = None) -> None:
        self.fetch = fetch or fetch_klines
        self.lock = threading.Lock()
        self.rows: dict[tuple[str, str, int], tuple[float, list[dict[str, Any]]]] = {}
        self.failed_at: float | None = None  # last failed fetch: the exchange gets a pause, the page no wait

    @staticmethod
    def ttl(interval: str) -> float:
        seconds = INTERVAL_SECONDS[interval]
        return 10.0 if seconds <= 300 else 30.0 if seconds <= 3600 else 120.0

    def fresh(self, symbol: str, interval: str, limit: int) -> bool:
        with self.lock:
            cached = self.rows.get((symbol, interval, limit))
        return cached is not None and time.monotonic() - cached[0] < self.ttl(interval)

    def get(self, symbol: str, interval: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
        """Rows and an error note; on a failed fetch the last good rows are kept."""
        key = (symbol, interval, limit)
        with self.lock:
            cached = self.rows.get(key)
        if cached and time.monotonic() - cached[0] < self.ttl(interval):
            return [dict(r) for r in cached[1]], None
        if self.failed_at is not None and time.monotonic() - self.failed_at < FAIL_PAUSE:
            error = "Börse nicht erreichbar, neuer Versuch in Kürze."
        else:
            started = time.monotonic()
            try:
                rows = self.fetch(symbol, interval, limit)
            except Exception as exc:  # noqa: BLE001 - network trouble must not break the page
                self.failed_at = time.monotonic()
                error = f"Börse nicht erreichbar ({type(exc).__name__})."
            else:
                if self.failed_at is not None and self.failed_at < started:  # not a failure next to this request (prefetch)
                    self.failed_at = None
                with self.lock:
                    self.rows[key] = (time.monotonic(), rows)
                return [dict(r) for r in rows], None
        if cached:
            return [dict(r) for r in cached[1]], f"{error} Zeige Stand von vor {int(time.monotonic() - cached[0])} s."
        return [], error


def fetch_perp_klines(symbol: str, interval: str, limit: int) -> list[dict[str, Any]]:
    """USD-M perpetual klines: the candles under a perp footprint (Uzi 07.11.2026, footprint sat below spot candles)."""
    return fetch_klines(symbol, interval, limit, perp=True)


CACHE = KlineCache()
PERP_CACHE = KlineCache(fetch_perp_klines)


def prefetch_candles(symbol: str | None, timeframes: Sequence[str | None], market: str | None,
                     runtime_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
                     footprint: Mapping[str, Any] | None = None, perp: Mapping[str, Any] | None = None) -> None:
    """Load the candles ``build_live_chart`` will ask for side by side instead of one after another (measured 25.12.2026:
    ten requests in a row were 5.6 of 7.0 s). Only fills the caches: a request missing here is fetched by the build itself."""
    symbol = symbol if symbol in SYMBOLS else DEFAULT_SYMBOL
    if symbol in INDEX_SYMBOLS or symbol == "USDTD":  # other sources with their own limits
        return
    spot_trades = bool(footprint and footprint.get("symbol") == symbol and footprint.get("days"))
    perp_trades = bool(perp and perp.get("symbol") == symbol and perp.get("days"))
    wanted: dict[tuple[bool, str, int], None] = {}  # (perp?, interval, limit), in order, each once
    for timeframe in timeframes:
        timeframe = timeframe if timeframe in VIEW_TIMEFRAMES else DEFAULT_VIEW
        on_perp = (perp_trades and (market == "perp" or not spot_trades) and symbol not in PERP_ONLY
                   and INTERVAL_SECONDS[timeframe] <= 14400)
        wanted[(on_perp, timeframe, VIEW_LIMIT)] = None
        if on_perp:
            wanted[(False, timeframe, 2)] = None
        if on_perp or not (symbol == "BTCUSDT" and runtime_series and runtime_series.get("30m") and runtime_series.get("1h")):
            wanted.update({(on_perp, tf, LEVEL_LIMIT): None for tf in LEVEL_TIMEFRAMES})
        if spot_trades or perp_trades:
            wanted[(on_perp, "30m", VIEW_LIMIT)] = None
    if symbol == "BTCUSDT":
        wanted[(False, "4h", VIEW_LIMIT)] = None
    missing = [(PERP_CACHE if on_perp else CACHE, tf, limit) for on_perp, tf, limit in wanted
               if not (PERP_CACHE if on_perp else CACHE).fresh(symbol, tf, limit)]
    # After a failure the build asks one request at a time, as before: no burst at an exchange that just refused.
    if len(missing) > 1 and CACHE.failed_at is None and PERP_CACHE.failed_at is None:
        with ThreadPoolExecutor(max_workers=PREFETCH_WORKERS) as pool:
            list(pool.map(lambda item: item[0].get(symbol, item[1], item[2]), missing))


# Live price for the newest candle (Uzi 10.12.2026, "kurs live": TIM was up to 15 s behind MMT). The page asks
# every second for the last two klines only (weight 1-2); the answer is kept one second, so many open pages cost
# the exchange at most one request a second per symbol, timeframe and market.
TICK_TTL = 1.0


class TickCache(KlineCache):
    @staticmethod
    def ttl(interval: str) -> float:
        return TICK_TTL


TICK_CACHE = TickCache()
TICK_PERP_CACHE = TickCache(fetch_perp_klines)


def stream_rows(symbol: str, timeframe: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Spot BTC candles with the newest trades of the live stream (depth_stream.live_candles); a new list when the
    stream was used, else ``rows`` itself. Binance's kline servers answer the same open candle a few dollars apart
    from request to request; the trades do not jump."""
    from src.dashboard import depth_stream

    if symbol != depth_stream.SYMBOL or timeframe not in INTERVAL_SECONDS:
        return rows
    return depth_stream.live_candles(rows, INTERVAL_SECONDS[timeframe])


def latest_candle(symbol: str | None, timeframe: str | None, market: str | None) -> dict[str, Any]:
    """The open (or just closed) candle of one Binance symbol, for the page to move its last candle every second.

    ``market`` is the candle market of the shown chart (``model["candle_market"]``). Index and USDT.D charts have
    no exchange tick: an empty answer, the page keeps its 5 s refresh."""
    if symbol not in SYMBOLS or timeframe not in INTERVAL_SECONDS or symbol in INDEX_SYMBOLS or symbol == "USDTD":
        return {}
    perp = market == "perp" or symbol in PERP_ONLY
    rows, error = [], None
    if not perp:  # BTC spot: from TIM's own trade stream (Uzi 10.12.2026 "kurs strom"), no kline request a second
        klines, error = CACHE.get(symbol, timeframe, 2)
        live = stream_rows(symbol, timeframe, klines)
        rows = live if live is not klines else []
    if not rows:
        rows, error = (TICK_PERP_CACHE if perp else TICK_CACHE).get(symbol, timeframe, 2)
    if not rows:
        return {"symbol": symbol, "timeframe": timeframe, "error": error}
    last = rows[-1]
    return {"symbol": symbol, "timeframe": timeframe, "market": "perp" if perp else "spot",
            "time": _epoch(last["open_time"]), "open": last["open"], "high": last["high"],
            "low": last["low"], "close": last["close"], "volume": last["volume"], "closed": bool(last["closed"])}
class IndexCache(KlineCache):
    """Own failure pause (an index outage must not pause Binance) and longer keep times: the
    Twelve Data key allows 800 requests a day."""

    @staticmethod
    def ttl(interval: str) -> float:
        from src.dashboard.index_data import INDEX_TTL

        return INDEX_TTL.get(interval, 900.0)


INDEX_CACHE = IndexCache()


def _epoch(value: Any) -> int:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _extreme_time(candles: Sequence[Mapping[str, Any]], start: datetime, end: datetime, price: float, key: str) -> datetime:
    """Open time of the first candle in [start, end) that printed ``price`` as high/low."""
    for candle in candles:
        if start <= candle["open_time"] < end and abs(candle[key] - price) <= max(price * 1e-9, 1e-9):
            return candle["open_time"]
    return start


def _short_day(day: date) -> str:
    return f"{day.day:02d}.{day.month:02d}."


def level_drawings(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime,
                   trades: Mapping[str, Any] | None = None,
                   tpo_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
                   index_session: bool = False) -> list[dict[str, Any]]:
    """Every reference level with timeframe, name and the moment it formed.

    Uses the session map (same rules as /prep and the level plans) and adds
    where each level starts: profile levels at the start of their day/week,
    highs and lows at the candle that printed them. With ``trades`` (TIM's
    aggTrades store, ``DashboardState.footprint``) the value levels and naked
    POCs of the days it covers come from the real trades (``trade_levels``).
    """
    from src.dashboard.session_map import build_session_map

    prep = build_session_map(series, now, index_session=index_session)
    base_tf = "30m" if series.get("30m") else "15m"
    base = [c for c in clean_candles(series.get(base_tf) or [], base_tf) if c["close_time"] <= now]
    hours = [c for c in clean_candles(series.get("1h") or [], "1h") if c["close_time"] <= now]
    out: list[dict[str, Any]] = []

    def add(group: str, tf: str, name: str, price: float | None, start: datetime, note: str = "") -> None:
        if price is None:
            return
        out.append({"group": group, "tf": tf, "name": name, "label": f"{tf} {name}".strip(), "price": float(price),
                    "start": start.isoformat(), "note": note})

    pd = prep.get("previous_day")
    if pd:
        day = date.fromisoformat(pd["day"])
        start, end = _day_start(day), _day_start(day) + timedelta(days=1)
        note = f"Vortag {_short_day(day)}"
        for key, name in (("vah", "VAH"), ("poc", "POC"), ("val", "VAL")):
            add("day", "1D", name, pd.get(key), start, note)
        add("day", "1D", "High" + (" (poor)" if pd.get("poor_high") else ""), pd.get("high"), _extreme_time(base, start, end, pd["high"], "high"), note)
        add("day", "1D", "Low" + (" (poor)" if pd.get("poor_low") else ""), pd.get("low"), _extreme_time(base, start, end, pd["low"], "low"), note)
    pw = prep.get("previous_week")
    if pw:
        start = _day_start(date.fromisoformat(pw["week"]))
        end = start + timedelta(days=7)
        note = f"Vorwoche ab {_short_day(start.date())}"
        for key, name in (("vah", "VAH"), ("poc", "POC"), ("val", "VAL")):
            add("week", "1W", name, pw.get(key), start, note)
        add("week", "1W", "High", pw.get("high"), _extreme_time(hours, start, end, pw["high"], "high"), note)
        add("week", "1W", "Low", pw.get("low"), _extreme_time(hours, start, end, pw["low"], "low"), note)
    months = [c for c in clean_candles(series.get("1M") or [], "1M") if c["close_time"] <= now]
    if months:
        month = months[-1]
        days = [c for c in clean_candles(series.get("1d") or [], "1d")]
        note = f"Vormonat {month['open_time'].strftime('%m.%Y')}"
        for key, name in (("high", "High"), ("low", "Low")):
            moment = _extreme_time(days, month["open_time"], month["close_time"], month[key], key) if days else month["open_time"]
            # The label names the period: a prior month's low above today's price confused readers (Uzi 10.11.2026).
            add("month", "1M", f"{name} · {note}", month[key], moment, note)
    for profile in (prep.get("htf_levels") or {}).get("profiles") or []:
        group = {"1M": "month", "1Q": "quarter", "1Y": "year"}[profile["tf"]]
        start = datetime.fromisoformat(profile["start"])
        for key, name in (("vah", "VAH"), ("poc", "POC"), ("val", "VAL")):
            add(group, profile["tf"], name, profile.get(key), start, f"{profile['name']}, {profile['estimate']}")
        if group != "month":  # the month's high/low is drawn above from the monthly candle
            add(group, profile["tf"], f"High · {profile['name']}", profile.get("high"), start, profile["name"])
            add(group, profile["tf"], f"Low · {profile['name']}", profile.get("low"), start, profile["name"])
    prev_day = pd["day"] if pd else None
    for item in prep.get("naked_pocs") or []:
        if item["day"] == prev_day:
            continue  # the previous day's POC is already drawn as "1D POC"
        day = date.fromisoformat(item["day"])
        add("naked", "1D", f"nPOC {_short_day(day)}", item["price"], _day_start(day), "unberührter Tages-POC")
    today = _day_start(now.astimezone(timezone.utc).date())
    week = today - timedelta(days=today.weekday())
    for level in prep.get("levels") or []:
        if "heute POC (laufend)" in level["label"]:
            add("running", "1D", "POC lfd.", level["price"], today, "laufendes Tagesprofil")
        if "Woche POC (laufend)" in level["label"]:
            add("running", "1W", "POC lfd.", level["price"], week, "laufendes Wochenprofil")
    for session in prep.get("sessions") or []:
        begin = datetime.fromisoformat(session["start"])
        add("session", "", f"{session['name']} High", session["high"], begin, "Session" + (" (läuft)" if session.get("running") else ""))
        add("session", "", f"{session['name']} Low", session["low"], begin, "Session" + (" (läuft)" if session.get("running") else ""))
    ib = prep.get("initial_balance")
    if ib:
        add("ib", "", "IB High", ib["high"], today, "Initial Balance (90 min ab 00:00 UTC)")
        add("ib", "", "IB Low", ib["low"], today, "Initial Balance (90 min ab 00:00 UTC)")
    for name, begin, length in (("Wochenende", week - timedelta(days=2), 48), ("Montag", week, 24)):
        part = [c for c in hours if begin <= c["open_time"] < begin + timedelta(hours=length)]
        if len(part) == length:  # a missing or still running hour could hold the high or the low
            end, note = begin + timedelta(hours=length), f"{name} {_short_day(begin.date())}"
            for key, word, pick in (("high", "Hoch", max), ("low", "Tief", min)):
                price = pick(c[key] for c in part)
                add("monday", "", f"{name} {word}", price, _extreme_time(part, begin, end, price, key), note)
    if trades and trades.get("days"):
        out = trade_levels(out, trades, series, now, tpo_series)
    for profile in month_tpo_profiles(series, now):
        start = datetime.fromisoformat(profile["start"])
        note = f"TPO Monat {start:%m.%Y}" + (" (läuft)" if profile["running"] else "")
        suffix = " lfd." if profile["running"] else f" {start:%m.%y}"
        for key, name in (("tvah", "TVAH"), ("tpoc", "TPOC"), ("tval", "TVAL")):
            add("tpo_month", "1M", name + suffix, profile[key], start, note)
        if profile.get("tpoc2") is not None:
            add("tpo_month", "1M", "TPOC 2" + suffix, profile["tpoc2"], start,
                f"{note}: zweite Spitze, {profile['tpoc2_count']} statt {profile['tpoc_count']} Blöcke (fast gleich lang)")
    return out


TRADE_NOTE = "echte Trades"


def _week_rows(store: Mapping[str, Any], monday: date, last: date, running: bool = False) -> list[list[float]] | None:
    """Stored rows of the days ``monday`` .. ``last``, or None when a day is missing or was not read in full
    (only the last day of a ``running`` week may still be open)."""
    days, complete = store.get("days") or {}, store.get("complete") or {}
    rows: list[list[float]] = []
    day = monday
    while day <= last:
        key = day.isoformat()
        if key not in days:
            return None
        if key not in complete and not (running and day == last):
            return None
        rows.extend(days[key])
        day += timedelta(days=1)
    return rows


def trade_levels(drawings: Sequence[Mapping[str, Any]], store: Mapping[str, Any], series: Mapping[str, Sequence[Mapping[str, Any]]],
                 now: datetime, tpo_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """Value levels and naked POCs from TIM's own trades instead of the candle estimate (Beirat 29.10.2026).

    For every day the store covers: previous day VAH/POC/VAL, previous week value (when all
    seven days are stored), the running day/week POC, and naked POCs of both kinds, as Mentor
    marks them: vPOC (most volume, real trades) and tPOC (most 30m periods). A POC is naked
    while no later trade (vPOC) or closed candle (tPOC) has printed inside its row. Days older
    than the store keep the candle estimate, marked as such. The plan journals do not read
    this (they call ``build_session_map`` directly), so their rules stay unchanged.
    """
    from src.dashboard.footprint_data import profile_from_rows, volume_profiles

    tick = float(store["tick"])
    profiles = {p["day"]: p for p in volume_profiles(store, now)}
    if not profiles:
        return [dict(d) for d in drawings]
    first_day = min(profiles)
    today = now.astimezone(timezone.utc).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    monday = today - timedelta(days=today.weekday())
    replaced: set[tuple[str, str]] = set()
    added: list[dict[str, Any]] = []

    def add(group: str, tf: str, name: str, price: float, start: datetime, note: str) -> None:
        added.append({"group": group, "tf": tf, "name": name, "label": f"{tf} {name}".strip(), "price": float(price),
                      "start": start.isoformat(), "note": note, "source": "trades"})

    previous = profiles.get(yesterday)
    if previous and previous["complete"]:
        day = date.fromisoformat(yesterday)
        note = f"Vortag {_short_day(day)}, {TRADE_NOTE}"
        for key, name in (("vah", "VAH"), ("poc_mid", "POC"), ("val", "VAL")):
            add("day", "1D", name, previous[key], _day_start(day), note)
        replaced |= {("day", "VAH"), ("day", "POC"), ("day", "VAL")}
    week_rows = _week_rows(store, monday - timedelta(days=7), monday - timedelta(days=1))
    week = profile_from_rows(week_rows, tick) if week_rows else None
    if week:
        start = _day_start(monday - timedelta(days=7))
        note = f"Vorwoche ab {_short_day(start.date())}, {TRADE_NOTE}"
        for key, name in (("vah", "VAH"), ("poc_mid", "POC"), ("val", "VAL")):
            add("week", "1W", name, week[key], start, note)
        replaced |= {("week", "VAH"), ("week", "POC"), ("week", "VAL")}
    running = profiles.get(today.isoformat())
    if running:
        add("running", "1D", "POC lfd.", running["poc_mid"], _day_start(today), f"laufendes Tagesprofil, {TRADE_NOTE}")
        replaced.add(("running_day", ""))
        this_week_rows = _week_rows(store, monday, today, running=True)
        this_week = profile_from_rows(this_week_rows, tick) if this_week_rows else None
        if this_week:
            add("running", "1W", "POC lfd.", this_week["poc_mid"], _day_start(monday), f"laufendes Wochenprofil, {TRADE_NOTE}")
            replaced.add(("running_week", ""))

    # Naked vPOCs: no later trade inside the POC row (stored levels are multiples of the tick).
    levels_by_day = {key: {round(float(r[1]), 8) for r in rows} for key, rows in store["days"].items()}
    for key, profile in sorted(profiles.items()):
        if not profile["complete"] or key in (today.isoformat(), yesterday):
            continue
        later: set[float] = set().union(*(v for k, v in levels_by_day.items() if k > key))
        inside = {round(profile["poc"] + i * tick, 8) for i in range(max(1, round(profile["step"] / tick)))}
        if not inside & later:
            day = date.fromisoformat(key)
            add("naked", "1D", f"nPOC {_short_day(day)}", profile["poc_mid"], _day_start(day), f"unberührter Volumen-POC (vPOC), {TRADE_NOTE}")
    # Naked tPOCs: no later closed candle inside the TPO POC row. ``tpo_series`` (longer 30m history) lets
    # the check reach as far back as the trades: the runtime keeps ~10 days of 30m candles, so older days
    # (complete in the store) silently lost their tPOC (Prüfung 31.10.2026: tPOC 21.10. missing).
    time_series = tpo_series if tpo_series and tpo_series.get("30m") else series
    base_tf = "30m" if time_series.get("30m") else "15m"
    candles = [c for c in clean_candles(time_series.get(base_tf) or [], base_tf) if c["close_time"] <= now]
    for profile in tpo_profiles(time_series, now, days=DAYS_KEPT_TPO):
        if profile["running"] or profile["day"] == yesterday or profile["periods"] < 44:
            continue
        end = datetime.fromisoformat(profile["end"])
        low, high = profile["poc"], profile["poc"] + profile["step"]
        if not any(c["open_time"] >= end and c["low"] < high and c["high"] >= low for c in candles):
            day = date.fromisoformat(profile["day"])
            add("naked", "1D", f"tPOC {_short_day(day)}", low + profile["step"] / 2, _day_start(day), "unberührter TPO-POC (Zeit, 30m-Perioden)")

    result = []
    for item in drawings:
        group, name = item["group"], item["name"]
        if (group, name) in replaced:
            continue
        if group == "running" and ((item["tf"] == "1D" and ("running_day", "") in replaced) or (item["tf"] == "1W" and ("running_week", "") in replaced)):
            continue
        if group == "naked":
            if item["start"][:10] >= first_day:
                continue  # covered by the trades: vPOC/tPOC above decide
            item = {**item, "note": "unberührter Tages-POC (Schätzung aus Kerzen)"}
        result.append(dict(item))
    return result + added


def structure_swings(candles: Sequence[Mapping[str, Any]], width: int = STRUCTURE_PIVOT) -> list[dict[str, Any]]:
    """Swing highs/lows for the chart's market structure.

    Like ``chart_model.swing_points`` but equal highs (double tops) and equal
    lows count: the last of two equal extremes is the swing (``>=`` to the
    left, ``>`` to the right). The plan journals keep their own swing rule.
    """
    result = []
    for index in range(width, len(candles) - width):
        candle = candles[index]
        left, right = candles[index - width:index], candles[index + 1:index + width + 1]
        if all(candle["high"] >= c["high"] for c in left) and all(candle["high"] > c["high"] for c in right):
            result.append({"index": index, "price": candle["high"], "kind": "HIGH"})
        if all(candle["low"] <= c["low"] for c in left) and all(candle["low"] < c["low"] for c in right):
            result.append({"index": index, "price": candle["low"], "kind": "LOW"})
    return result


def market_structure(candles: Sequence[Mapping[str, Any]], timeframe: str, width: int = STRUCTURE_PIVOT) -> dict[str, Any]:
    """BOS and MSS of the swing structure, causal, decided by the close (wicks never break).

    - No trend yet: the first close beyond the latest confirmed swing high or low is a BOS
      and sets the trend.
    - Uptrend: BOS up = close above the highest swing high confirmed since the last break
      and above the broken level (the top of the leg; a wick through it is a sweep, not a
      break). At every break up, the lowest low between the broken swing and the break
      becomes the protected low (origin of the impulse, "Strong Low"); every new, higher
      swing high lifts it to the last confirmed swing low before that high (the higher low
      that launched the move).
      MSS down = close below the protected low. Internal swing lows of a pullback do not
      flip the trend. Downtrend mirrored.
    A swing is known at the close of the ``width``-th candle after it (confirmation); that
    close and later ones can break it.
    Mechanical price structure for the display, not an orderflow signal and not a plan.

    Returns ``events`` (oldest first) and the state after the last closed candle:
    ``trend``, ``protected`` (the level whose close-break would be the next MSS) and
    ``target`` (the swing whose close-break would be the next BOS), each with its candle index.
    """
    by_confirm: dict[int, list[dict[str, Any]]] = {}
    for s in structure_swings(candles, width):
        by_confirm.setdefault(s["index"] + width, []).append(s)  # known at the close of the width-th candle after it
    trend: str | None = None
    last_break, last_level = -1, None
    latest: dict[str, dict[str, Any]] = {}  # before a trend: newest confirmed swing per side
    seen: dict[str, list[dict[str, Any]]] = {"HIGH": [], "LOW": []}  # all confirmed swings, oldest first
    pending: dict[str, dict[str, Any] | None] = {"HIGH": None, "LOW": None}  # next BOS level per side
    protected: dict[str, Any] | None = None  # {"index", "price"} on the opposite side of the trend
    events: list[dict[str, Any]] = []

    def emit(kind: str, direction: str, index: int, price: float, i: int) -> None:
        events.append({"kind": kind, "direction": direction, "timeframe": timeframe, "level": price,
                       "swing_time": candles[index]["open_time"].isoformat(),
                       "break_time": candles[i]["open_time"].isoformat(), "break_index": i, "swing_index": index})

    def origin(direction: str, start: int, end: int) -> dict[str, Any]:
        """Extreme between the broken level and the break: lowest low after a break up, highest high after a break down."""
        span = range(start, end + 1)
        if direction == "UP":
            index = min(span, key=lambda j: (candles[j]["low"], -j))
            return {"index": index, "price": candles[index]["low"]}
        index = max(span, key=lambda j: (candles[j]["high"], j))
        return {"index": index, "price": candles[index]["high"]}

    for i, candle in enumerate(candles):
        for s in by_confirm.get(i, []):
            latest[s["kind"]] = s
            seen[s["kind"]].append(s)
            # Next BOS level: the most extreme swing after the last break and beyond the broken level
            # (a higher high in an uptrend, a lower low in a downtrend); internal swings of a pullback do not count.
            beyond = last_level is None or (s["price"] > last_level if s["kind"] == "HIGH" else s["price"] < last_level)
            current = pending[s["kind"]]
            extreme = current is None or (s["price"] > current["price"] if s["kind"] == "HIGH" else s["price"] < current["price"])
            if s["index"] >= last_break and beyond and extreme:
                if trend is not None and s["kind"] == ("HIGH" if trend == "UP" else "LOW"):
                    # A new extreme of the trend leg (also a wick-only higher high / lower low): the protected
                    # level moves up (down) to the last confirmed swing low (high) before it, the higher low
                    # (lower high) that launched the move. It only ever tightens.
                    before = [x for x in seen["LOW" if trend == "UP" else "HIGH"] if x["index"] < s["index"]]
                    if before:
                        candidate = {"index": before[-1]["index"], "price": before[-1]["price"]}
                        if protected is None or (candidate["price"] > protected["price"] if trend == "UP" else candidate["price"] < protected["price"]):
                            protected = candidate
                pending[s["kind"]] = s
        close = candle["close"]
        if trend is None:
            for side, direction in (("HIGH", "UP"), ("LOW", "DOWN")):
                s = latest.get(side)
                if s and (close > s["price"] if direction == "UP" else close < s["price"]):
                    emit("BOS", direction, s["index"], s["price"], i)
                    trend, last_break, last_level, protected = direction, i, s["price"], origin(direction, s["index"], i)
                    pending = {"HIGH": None, "LOW": None}
                    break
            continue
        side = "HIGH" if trend == "UP" else "LOW"
        target = pending[side]
        if target and (close > target["price"] if trend == "UP" else close < target["price"]):
            emit("BOS", trend, target["index"], target["price"], i)
            last_break, last_level, protected = i, target["price"], origin(trend, target["index"], i)
            pending = {"HIGH": None, "LOW": None}
            continue
        if protected and (close < protected["price"] if trend == "UP" else close > protected["price"]):
            direction = "DOWN" if trend == "UP" else "UP"
            emit("MSS", direction, protected["index"], protected["price"], i)
            trend, last_break, last_level, protected = direction, i, protected["price"], origin(direction, protected["index"], i)
            pending = {"HIGH": None, "LOW": None}
    target = pending["HIGH" if trend == "UP" else "LOW"] if trend else None
    return {"events": events, "trend": trend, "protected": protected, "target": target}


def _with_mark(row: dict[str, Any], market: str, name: str) -> dict[str, Any]:
    if market:
        row["mark"] = f"{market} {row['tf']} {name}"
    return row


def structure_drawings(candles: Sequence[Mapping[str, Any]], timeframe: str, market: str = "") -> list[dict[str, Any]]:
    """Newest BOS/MSS as segments from the broken level to the break, plus the open structure levels.

    The open levels run to the newest candle: "Strong Low"/"Strong High" (a close beyond = MSS)
    and "BOS-Ziel" (a close beyond = next BOS in the trend direction).
    """
    closed = [c for c in candles if c.get("closed", True)]
    structure = market_structure(closed, timeframe)
    result = []
    for event in structure["events"][-MAX_STRUCTURE:]:
        arrow = "↑" if event["direction"] == "UP" else "↓"
        what = "Bruch des Swings" if event["kind"] == "BOS" else "Bruch des " + ("Strong Low" if event["direction"] == "DOWN" else "Strong High")
        row = {"group": "structure", "tf": timeframe, "name": f"{event['kind']} {arrow}", "label": f"{timeframe} {event['kind']} {arrow}",
               "price": event["level"], "start": event["swing_time"], "end": event["break_time"],
               "direction": event["direction"], "note": f"{what}, per Schlusskurs (Docht zählt nicht)"}
        result.append(_with_mark(row, market, f"Struktur {event['kind']} {arrow}"))
    trend = structure["trend"]
    if trend:
        level = structure["protected"]
        name = "Strong Low" if trend == "UP" else "Strong High"
        if level:
            row = {"group": "structure", "tf": timeframe, "name": name, "label": f"{timeframe} {name}", "open": True,
                   "price": level["price"], "start": closed[level["index"]]["open_time"].isoformat(),
                   "direction": "DOWN" if trend == "UP" else "UP",
                   "note": f"Trend {'auf' if trend == 'UP' else 'ab'}wärts; Schlusskurs {'darunter' if trend == 'UP' else 'darüber'} = MSS"}
            result.append(_with_mark(row, market, f"Struktur {name}"))
        target = structure["target"]
        if target:
            arrow = "↑" if trend == "UP" else "↓"
            row = {"group": "structure", "tf": timeframe, "name": f"BOS-Ziel {arrow}", "label": f"{timeframe} BOS-Ziel {arrow}", "open": True,
                   "price": target["price"], "start": closed[target["index"]]["open_time"].isoformat(), "direction": trend,
                   "note": f"Schlusskurs {'darüber' if trend == 'UP' else 'darunter'} = BOS"}
            result.append(_with_mark(row, market, f"Struktur BOS-Ziel {arrow}"))
    return result


def trend_drawings(candles: Sequence[Mapping[str, Any]], timeframe: str, width: int = TREND_PIVOT, market: str = "") -> list[dict[str, Any]]:
    """Trend lines through the last two confirmed swing highs and the last two swing lows.

    Straight in candle steps (as the chart's time axis), drawn to the newest
    candle or to the first close through the line ("gebrochen"). A picture of
    the structure, not a signal.
    """
    closed = [c for c in candles if c.get("closed", True)]
    if len(closed) < 2 * width + 3:
        return []
    swings = swing_points(closed, width)
    last = len(closed) - 1
    result = []
    for kind, name in (("HIGH", "Trend Hochs"), ("LOW", "Trend Tiefs")):
        points = [s for s in swings if s["kind"] == kind][-2:]
        if len(points) < 2:
            continue
        first, second = points
        slope = (second["price"] - first["price"]) / (second["index"] - first["index"])
        end, broken = last, False
        for index in range(second["index"] + 1, last + 1):  # the line ends where a close goes through it
            value = second["price"] + slope * (index - second["index"])
            if (closed[index]["close"] > value) if kind == "HIGH" else (closed[index]["close"] < value):
                end, broken = index, True
                break
        end_price = second["price"] + slope * (end - second["index"])
        if end_price <= 0:
            continue
        arrow = "↑" if slope > 0 else "↓" if slope < 0 else "→"
        suffix = " gebrochen" if broken else ""
        row = {"group": "trend", "tf": timeframe, "name": f"{name} {arrow}{suffix}", "label": f"{timeframe} {name} {arrow}{suffix}",
               "price": end_price, "start": closed[first["index"]]["open_time"].isoformat(), "broken": broken,
               "end": closed[end]["open_time"].isoformat(), "start_price": first["price"],
               "anchor_time": closed[second["index"]]["open_time"].isoformat(), "anchor_price": second["price"],
               "note": f"durch die letzten zwei Swing-{'Hochs' if kind == 'HIGH' else 'Tiefs'} ({width} Kerzen je Seite)"}
        result.append(_with_mark(row, market, f"{name} {arrow}{suffix}"))
    return result


BAND_KEYS = ("week",)  # VWAPs drawn with ±1σ/±2σ bands (Mentor: weekly VWAP ±2σ)
BANDS = ((2, "+2σ"), (1, "+1σ"), (-1, "−1σ"), (-2, "−2σ"))


def vwap_drawings(vwaps: Sequence[Mapping[str, Any]], candles: Sequence[Mapping[str, Any]], timeframe: str,
                  now: datetime, trades: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Anchored VWAPs: a running line over the shown candles when the anchor is in view, else the current value.

    A VWAP from trades draws its line from the same trades (``trades``: the footprint store). An estimate is
    recomputed from the shown candles (typical price, including the running candle) and marked "≈". The
    weekly VWAP brings its ±1σ and ±2σ bands (group "vwap_bands"), running with
    the line or, when the anchor is not in view, as the current band values.
    """
    from src.dashboard import trade_vwap
    from src.dashboard.htf_levels import vwap_band_curve, vwap_basis, vwap_label

    out = []
    first = candles[0]["open_time"] if candles else None
    for item in vwaps:
        anchor = datetime.fromisoformat(item["anchor"])
        base = {"group": "vwap", "tf": item["tf"], "name": "VWAP", "label": vwap_label(item), "price": float(item["value"]),
                "note": f"{item['name']}, {vwap_basis(item)}"}
        exact = item["method"] == "trades"
        bands = item["key"] in BAND_KEYS and item.get("sigma") is not None
        if first is not None and anchor >= first and INTERVAL_SECONDS[timeframe] <= 86400:
            if exact:
                curve = trade_vwap.curve((trades or {}).get("vwap"), anchor, now, INTERVAL_SECONDS[timeframe])
                curve = [(datetime.fromtimestamp(moment, timezone.utc), value, sigma) for moment, value, sigma in curve]
            else:
                curve = vwap_band_curve([c for c in candles if c["open_time"] >= anchor])
            if len(curve) >= 2:
                note = f"{item['name']}, {vwap_basis(item, 'den gezeigten Kerzen')}"
                out.append({**base, "price": curve[-1][1], "start": curve[0][0].isoformat(), "note": note,
                            "curve": [[_epoch(moment), value] for moment, value, _ in curve]})
                if bands:
                    for factor, name in BANDS:
                        out.append({**base, "group": "vwap_bands", "name": f"VWAP {name}", "label": f"{base['label']} {name}",
                                    "price": curve[-1][1] + factor * curve[-1][2], "start": curve[0][0].isoformat(), "note": f"{note}, Band {name}",
                                    "curve": [[_epoch(moment), value + factor * sigma] for moment, value, sigma in curve]})
                continue
        out.append({**base, "start": now.isoformat()})
        if bands:
            for factor, name in BANDS:
                out.append({**base, "group": "vwap_bands", "name": f"VWAP {name}", "label": f"{base['label']} {name}",
                            "price": float(item["value"]) + factor * float(item["sigma"]), "start": now.isoformat(),
                            "note": f"{base['note']}, Band {name}"})
    return out


def zigzag_pivots(candles: Sequence[Mapping[str, Any]], threshold: float) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Swing highs/lows that matter: a wick extreme becomes a pivot once price moved ``threshold`` against it.

    Walks the candles in time order (causal, wicks). Returns the confirmed pivots (oldest first,
    alternating HIGH/LOW) and the running extreme of the leg since the last pivot (not confirmed yet).
    """
    if not candles:
        return [], None
    pivots: list[dict[str, Any]] = []
    high = {"index": 0, "price": candles[0]["high"], "kind": "HIGH"}
    low = {"index": 0, "price": candles[0]["low"], "kind": "LOW"}
    direction: str | None = None  # "UP" = hunting the next high, "DOWN" = hunting the next low
    for i, c in enumerate(candles):
        if direction in (None, "UP") and c["high"] > high["price"]:
            high = {"index": i, "price": c["high"], "kind": "HIGH"}
        if direction in (None, "DOWN") and c["low"] < low["price"]:
            low = {"index": i, "price": c["low"], "kind": "LOW"}
        if direction is None:
            if high["price"] - low["price"] >= threshold:
                # the older extreme starts the first leg
                first, direction = (low, "UP") if low["index"] < high["index"] else (high, "DOWN")
                pivots.append(first)
            continue
        # Within one candle the order of high and low is unknown: the reversal needs a later candle.
        if direction == "UP" and high["index"] < i and high["price"] - c["low"] >= threshold:
            pivots.append(high)
            direction = "DOWN"
            low = min(({"index": j, "price": candles[j]["low"], "kind": "LOW"} for j in range(high["index"] + 1, i + 1)),
                      key=lambda x: (x["price"], -x["index"]))
        elif direction == "DOWN" and low["index"] < i and c["high"] - low["price"] >= threshold:
            pivots.append(low)
            direction = "UP"
            high = max(({"index": j, "price": candles[j]["high"], "kind": "HIGH"} for j in range(low["index"] + 1, i + 1)),
                       key=lambda x: (x["price"], x["index"]))
    running = None if direction is None else (high if direction == "UP" else low)
    return pivots, running


def average_range(candles: Sequence[Mapping[str, Any]], bars: int = FIB_ATR_BARS) -> float:
    """Mean true range of the newest ``bars`` candles (0 without candles)."""
    tail = list(candles[-(bars + 1):])
    ranges = [max(c["high"], p["close"]) - min(c["low"], p["close"]) for p, c in zip(tail, tail[1:])]
    if not ranges and tail:
        ranges = [tail[0]["high"] - tail[0]["low"]]
    return sum(ranges) / len(ranges) if ranges else 0.0


def fib_retracement(candles: Sequence[Mapping[str, Any]], timeframe: str,
                    mult: float = FIB_ATR_MULT, market: str = "") -> dict[str, Any] | None:
    """Fibonacci retracement of the newest swing leg, like a Fib drawn by hand in TradingView.

    Swings come from a zigzag on the closed candles' wicks: a high or low counts once price moved
    ``mult`` x the average candle range against it, so small wiggles never start a new leg.
    The leg is the newest move that every later candle stayed inside: while price only pulls back
    (bounce, lower high, drift) the fib stays on the impulse; once a candle trades beyond the leg,
    the running move from the last pivot to its extreme so far is the new leg.
    Level 0 sits at the end of the leg, 1 at its start, as in TradingView. The open candle never
    moves an anchor. A picture of zones, not a signal.
    """
    closed = [c for c in candles if c.get("closed", True)]
    if len(closed) < 3:
        return None
    threshold = mult * average_range(closed)
    if threshold <= 0:
        return None
    pivots, running = zigzag_pivots(closed, threshold)
    if not pivots or running is None:
        return None
    points = pivots + [running]
    legs = list(zip(points, points[1:]))
    if not legs:
        return None
    # Start with the running leg and step back while an older leg still holds everything after it
    # (a later high/low beyond its range would be a break): the moves after it are only pullbacks.
    chosen = len(legs) - 1
    for k in range(len(legs) - 2, max(-1, len(legs) - 1 - FIB_MAX_STEPS), -1):
        a, b = legs[k]
        low, high = min(a["price"], b["price"]), max(a["price"], b["price"])
        later = closed[b["index"] + 1:]
        if later and (min(c["low"] for c in later) < low or max(c["high"] for c in later) > high):
            break
        chosen = k
    start, end = legs[chosen]
    span = end["price"] - start["price"]
    if span == 0 or end["index"] <= start["index"]:
        return None
    up = span > 0
    levels = [{"ratio": ratio, "price": end["price"] - span * ratio} for ratio in FIB_RATIOS]
    side, anchors = ("Long", "Swing-Tief → Hoch") if up else ("Short", "Swing-Hoch → Tief")
    finished = chosen != len(legs) - 1
    return {"group": "fib", "tf": timeframe, "market": market, "direction": "UP" if up else "DOWN",
            "start": _epoch(closed[start["index"]]["open_time"]), "start_price": start["price"],
            "end": _epoch(closed[end["index"]]["open_time"]), "end_price": end["price"],
            "finished": finished, "levels": levels, "threshold": round(threshold, 8),
            "note": f"{side}-Fib {anchors} (Docht), Zone, kein Signal"}


def place_drawings(drawings: Sequence[Mapping[str, Any]], times: Sequence[int]) -> list[dict[str, Any]]:
    """Snap every drawing onto the shown candle times (the chart's time axis).

    Start = the candle containing the start moment, clamped to the first shown
    candle; end = the newest candle unless the drawing has its own end. A level
    that starts at the newest candle keeps one candle of length so it stays visible (a line needs two candle
    times): its drawn start is then the candle before, the exact time stays in the drawing's ``start`` and note.
    """
    if len(times) < 2:
        return []
    placed = []
    for item in drawings:
        start = _epoch(item["start"])
        index = max(0, bisect_right(times, start) - 1)
        end_index = len(times) - 1
        if item.get("end"):
            end_index = max(0, bisect_right(times, _epoch(item["end"])) - 1)
        if index >= end_index:
            if item.get("end"):
                continue  # a finished segment that lies before the shown window
            index = end_index - 1
        # A gamma line snapped to a candle that opened before the level existed would lie over trading the level could
        # not have influenced: it begins at the next candle. Where that leaves no length (the level is from the newest
        # candles) it keeps the earlier candle, dashed, and the drawing says so.
        early = item["group"] in ("gamma", "gamma_ob") and not item.get("past") and times[index] < start and start >= times[0]
        if early and index + 1 < end_index:
            index, early = index + 1, False
        color, style = GROUP_STYLE[item["group"]]
        color, style = item.get("color", color), item.get("style", style)
        if early:
            style = "dashed"
            item = {**item, "starts_inside_candle": True}
        if item["group"] == "structure":
            color = "#35d39a" if item.get("direction") == "UP" else "#ff5c6c"
            if item["name"].startswith("MSS") or item.get("open"):
                color = "#ffb020" if not item["name"].startswith("BOS") else color
            if item.get("open"):
                style = "dashed"
        clipped = start < times[0]
        finished = (item["group"] == "structure" and not item.get("open")) or bool(item.get("broken"))  # history, not a live level
        result = {**item, "color": color, "style": style, "t1": times[index], "t2": times[end_index], "clipped": clipped, "finished": finished,
                  "bars": end_index - index}
        if item.get("curve"):
            # A running line (VWAP): keep only points on shown candles, one per candle.
            shown = set(times)
            curve = [[t, v] for t, v in item["curve"] if t in shown]
            if len(curve) < 2:
                continue
            result.update({"curve": curve, "t1": curve[0][0], "t2": curve[-1][0], "p1": curve[0][1], "p2": curve[-1][1],
                           "bars": len(curve) - 1})
        elif item["group"] == "trend":
            # Straight in candle steps: recompute the start value at the snapped start index.
            anchor = max(0, bisect_right(times, _epoch(item["anchor_time"])) - 1)
            first = max(0, bisect_right(times, start) - 1)
            if anchor <= first:
                continue
            slope = (item["anchor_price"] - item["start_price"]) / (anchor - first)
            result["p1"] = item["start_price"] + slope * (index - first)
            result["p2"] = item["anchor_price"] + slope * (end_index - anchor)
        else:
            result["p1"] = result["p2"] = item["price"]
        if item["group"] == "structure" and not item.get("open"):
            result["tm"] = times[(index + end_index) // 2]  # label in the middle of the segment, as on TradingView
        placed.append(result)
    return placed


def tpo_profiles(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime, days: int = TPO_DAYS) -> list[dict[str, Any]]:
    """Market Profile per UTC day from 30m periods (TPO letters A, B, C ... from 00:00).

    Each day: price rows with the count of periods that traded there and their
    letters, POC (most periods), value area (70 % of the TPOs around the POC),
    single prints (rows with one period, outside the first and last period).
    Rows are a picture of time at price, not volume. The running day is marked.
    """
    base_tf = "30m" if series.get("30m") else "15m"
    candles = [c for c in clean_candles(series.get(base_tf) or [], base_tf) if c["close_time"] <= now]
    by_day: dict[date, list[dict[str, Any]]] = {}
    for candle in candles:
        by_day.setdefault(candle["open_time"].astimezone(timezone.utc).date(), []).append(candle)
    today = now.astimezone(timezone.utc).date()
    result = []
    for day in sorted(by_day)[-(days + 1):]:
        rows = by_day[day]
        periods: dict[int, dict[str, float]] = {}
        for c in rows:
            t = c["open_time"].astimezone(timezone.utc)
            slot = t.hour * 2 + t.minute // 30
            p = periods.setdefault(slot, {"high": c["high"], "low": c["low"]})
            p["high"], p["low"] = max(p["high"], c["high"]), min(p["low"], c["low"])
        if len(periods) < 2:
            continue
        high, low = max(p["high"] for p in periods.values()), min(p["low"] for p in periods.values())
        step = _nice_step(max(high - low, high * 0.0005), TPO_BINS)
        first = math.floor(low / step + 1e-6) * step  # 59.4 / 0.1 is 593.99...: without the margin a price on a row edge slips one row down
        letters: dict[int, str] = {}
        for slot in sorted(periods):
            p = periods[slot]
            for index in range(math.floor((p["low"] - first) / step + 1e-6), math.floor((p["high"] - first) / step + 1e-6) + 1):
                letters[index] = letters.get(index, "") + TPO_LETTERS[slot]
        if not letters:
            continue
        total = sum(len(v) for v in letters.values())
        poc_index = max(sorted(letters), key=lambda i: (len(letters[i]), -abs(i - (max(letters) + min(letters)) / 2)))
        above, below, inside = poc_index + 1, poc_index - 1, len(letters[poc_index])
        while inside < total * 0.7 and (above in letters or below in letters):  # grow the value area to the richer side
            up, down = len(letters.get(above, "")), len(letters.get(below, ""))
            if up >= down and above in letters:
                inside += up
                above += 1
            else:
                inside += down
                below -= 1
        first_slot, last_slot = min(periods), max(periods)
        edge = {TPO_LETTERS[first_slot], TPO_LETTERS[last_slot]}
        profile_rows = [{"price": round(first + i * step, 8), "count": len(letters[i]), "letters": letters[i],
                         "single": len(letters[i]) == 1 and letters[i] not in edge and min(letters) < i < max(letters)}
                        for i in sorted(letters)]
        start = _day_start(day)
        result.append({"day": day.isoformat(), "label": _short_day(day), "start": start.isoformat(), "end": (start + timedelta(days=1)).isoformat(),
                       "running": day == today, "step": step, "periods": len(periods), "rows": profile_rows,
                       "poc": round(first + poc_index * step, 8), "vah": round(first + (above - 1) * step + step, 8),
                       "val": round(first + (below + 1) * step, 8), "high": high, "low": low,
                       "max_count": max(len(v) for v in letters.values())})
    return result


def month_tpo_profiles(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime, months: int = 2,
                       block_hours: int = MONTH_TPO_BLOCK_HOURS) -> list[dict[str, Any]]:
    """Market Profile per calendar month (UTC) by time: one TPO per ``block_hours`` block.

    Takes the finest series that reaches back to the month's start (30m, 1h, then 4h) and only closed
    candles of it; the running block counts with the candles that are already closed. Rows are fixed
    (``MONTH_TPO_ROW_SHARE`` of the month high, a nice number: 50 USDT for BTC). TPOC = row with the most
    blocks (tie: nearer the middle of the range), value area grows row by row to the richer side until
    70 % of all TPOs are inside. ``tpoc``, ``tvah`` and ``tval`` are row middles. Newest ``months``
    months, oldest first; a month whose start the series does not reach is left out. ``tpoc2``: a second
    peak far from the TPOC with at least 90 % of its blocks (else None).
    """
    utc_now = now.astimezone(timezone.utc)
    begin = datetime(utc_now.year, utc_now.month, 1, tzinfo=timezone.utc)
    starts = [begin]
    for _ in range(months - 1):
        prev = starts[0] - timedelta(days=1)
        starts.insert(0, datetime(prev.year, prev.month, 1, tzinfo=timezone.utc))
    result = []
    for start in starts:
        end = datetime(start.year + (start.month == 12), start.month % 12 + 1, 1, tzinfo=timezone.utc)
        candles: list[dict[str, Any]] = []
        for tf in ("30m", "1h", "4h"):
            rows = [c for c in clean_candles(series.get(tf) or [], tf) if c["close_time"] <= now]
            if rows and rows[0]["open_time"] <= start:
                candles = [c for c in rows if start <= c["open_time"] < end]
                break
        blocks: dict[int, list[float]] = {}
        for c in candles:
            slot = int((c["open_time"] - start).total_seconds() // (block_hours * 3600))
            block = blocks.setdefault(slot, [c["high"], c["low"]])
            block[0], block[1] = max(block[0], c["high"]), min(block[1], c["low"])
        if len(blocks) < 2:
            continue
        high, low = max(b[0] for b in blocks.values()), min(b[1] for b in blocks.values())
        step = _nice_step(high * MONTH_TPO_ROW_SHARE, 1)
        first = math.floor(low / step) * step
        counts: dict[int, int] = {}
        for block_high, block_low in blocks.values():
            for index in range(int((block_low - first) // step), int((block_high - first) // step) + 1):
                counts[index] = counts.get(index, 0) + 1
        total, middle = sum(counts.values()), (max(counts) + min(counts)) / 2
        poc = max(sorted(counts), key=lambda i: (counts[i], -abs(i - middle)))
        # A second peak almost as long as the POC (November 2026: 22 vs 21 blocks, ~11k apart) is named too:
        # with two equal peaks the POC flips on small changes, and other tools may show the other one.
        far = [i for i in counts if abs(i - poc) * step > high * MONTH_TPO_PEAK_GAP]
        rival = max(sorted(far), key=lambda i: (counts[i], -abs(i - middle))) if far else None
        if rival is not None and counts[rival] < counts[poc] * MONTH_TPO_PEAK_SHARE:
            rival = None
        lowest, highest = min(counts), max(counts)
        above, below, inside = poc + 1, poc - 1, counts[poc]
        while inside < total * 0.7 and (above <= highest or below >= lowest):  # empty rows inside the range are crossed
            up, down = counts.get(above, 0), counts.get(below, 0)
            if (up >= down and above <= highest) or below < lowest:
                inside += up
                above += 1
            else:
                inside += down
                below -= 1
        mid = lambda i: round(first + i * step + step / 2, 8)  # noqa: E731 - row middle
        result.append({"month": start.strftime("%Y-%m"), "start": start.isoformat(), "end": end.isoformat(),
                       "running": start == begin, "step": step, "blocks": len(blocks), "block_hours": block_hours,
                       "tpoc": mid(poc), "tvah": mid(above - 1), "tval": mid(below + 1), "high": high, "low": low,
                       "tpoc_count": counts[poc], "tpoc2": mid(rival) if rival is not None else None,
                       "tpoc2_count": counts[rival] if rival is not None else None})
    return result


def _level_series(symbol: str, runtime_series: Mapping[str, Sequence[Mapping[str, Any]]] | None,
                  cache: KlineCache, now: datetime, perp: bool = False) -> tuple[dict[str, list[dict[str, Any]]], str, list[str]]:
    """Candle series the level logic reads. With ``perp`` the series come from the perpetual
    klines (``cache`` is then the perp cache) and never from the runtime, which holds spot."""
    notes: list[str] = []
    if not perp and symbol == "BTCUSDT" and runtime_series and runtime_series.get("30m") and runtime_series.get("1h"):
        return dict(runtime_series), "TIM-Runtime (wie Plan-Journale)", notes
    raw: dict[str, list[dict[str, Any]]] = {}
    for tf in LEVEL_TIMEFRAMES:
        rows, error = cache.get(symbol, tf, LEVEL_LIMIT)
        if error:
            notes.append(f"Level {tf}: {error}")
        raw[tf] = [r for r in rows if r.get("closed", True)]
    series = analytical_series(raw, now)
    return {tf: [{**c, "open_time": c["open_time"].isoformat(), "close_time": c["close_time"].isoformat()} for c in rows]
            for tf, rows in series.items() if rows}, (("Twelve-Data-Kerzen (nur Anzeige)" if any(r.get("provenance") == "TWELVEDATA_API_CHART_DISPLAY" for rows in raw.values() for r in rows[-1:]) else "Yahoo-Finance-Kerzen (nur Anzeige)") if symbol in INDEX_SYMBOLS else "Binance-Perp-Klines (nur Anzeige)" if perp else "Binance-Klines (nur Anzeige)"), notes


def _utc_text(seconds: Any) -> str | None:
    return datetime.fromtimestamp(float(seconds), tz=timezone.utc).isoformat() if seconds else None


def lagebild_entries(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Lagebild trades (src.dashboard.lagebild) as plan entries: the runner leg, target 1 and the target zone."""
    out = []
    for trade in state.get("trades") or []:
        leg = trade.get("laeufer") or {}
        if leg.get("status") not in {"OFFEN", "GESCHLOSSEN"} or trade.get("einstieg") is None or trade.get("stop") is None:
            continue
        targets = [t for t in (leg.get("ziel_1_preis"), leg.get("ziel_rest")) if t is not None]
        running = leg["status"] == "OFFEN"
        out.append({"id": trade.get("id"), "direction": trade.get("richtung"), "status": "FILLED" if running else "CLOSED",
                    "entry": trade["einstieg"], "stop": trade["stop"], "targets": targets,
                    "created_at": trade.get("eroeffnet"), "filled_at": trade.get("eroeffnet"),
                    "closed_at": None if running else leg.get("geschlossen"), "net_r": leg.get("netto_r"), "exit_reason": leg.get("grund"),
                    "stop_path": [[leg["ziel_1"], leg["stop_aktiv"], "BREAK_EVEN_COSTS"]] if leg.get("ziel_1") else []})
    return out


def gehirn_entries(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """KI-Gehirn trades (src.research_lab.gehirn.papier) as plan entries: only the model's own leg, not the random twin."""
    out = []
    for trade in state.get("trades") or []:
        leg = next((b for b in trade.get("beine") or [] if b.get("gruppe") == "KI"), None)
        if not leg or leg.get("einstieg") is None or leg.get("stop") is None:
            continue
        running = leg.get("status") == "OFFEN"
        start = _utc_text(trade.get("zeit_s"))
        out.append({"id": trade.get("id"), "direction": leg.get("richtung"), "status": "FILLED" if running else "CLOSED",
                    "entry": leg["einstieg"], "stop": leg["stop"], "targets": [leg["ziel"]] if leg.get("ziel") is not None else [],
                    "created_at": start, "filled_at": start, "closed_at": None if running else _utc_text(leg.get("ende_s")),
                    "net_r": leg.get("netto_r"), "exit_reason": leg.get("grund")})
    return out


PLAIN_JOURNALS = {"lagebild": lagebild_entries, "gehirn": gehirn_entries}  # plain JSON files, no event log
MARKET_PICTURE_MAX_AGE_S = 2 * 3600  # the runtime writes a new picture at least every 30 minutes
BERLIN = ZoneInfo("Europe/Berlin")
PLAN_MARKET = {"gehirn": "perp"}  # the KI-Gehirn trades BTCUSDT perp prices; every other journal prices on spot


_JOURNALS: dict[str, tuple[tuple[Any, ...], list[dict[str, Any]]]] = {}  # journal file -> (state on disk, its entries)


def _journal_entries(key: str, path: Any) -> list[dict[str, Any]]:
    """One journal's entries, read and checked again only when its file or its event log changed on disk
    (25.12.2026: every chart answer re-read and re-hashed all logs, about a quarter of its CPU). Callers do not edit them."""
    from src.dashboard.plan_journal import events_path_for, load_view

    path = Path(path)

    def state() -> tuple[Any, ...]:
        found: list[Any] = [key]
        for file in (path, events_path_for(path)):
            try:
                stat = file.stat()
                found.append((stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            except OSError:
                found.append(None)
        return tuple(found)

    before = state()
    known = _JOURNALS.get(str(path))
    if known is not None and known[0] == before:
        return known[1]
    if key in PLAIN_JOURNALS:
        entries = PLAIN_JOURNALS[key](json.loads(path.read_text(encoding="utf-8"))) if path.exists() else []
    else:
        entries = list(load_view(path).get("entries") or [])
    if state() == before:  # not while somebody writes
        _JOURNALS[str(path)] = (before, entries)
    return entries


def load_plan_journals(paths: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Entries of TIM's paper journals by journal key (missing or locked journals: none).

    During the paper pause nobody follows an open trade to its stop or target, so only finished ones are returned
    (Uzi 24.12.2026: a short from 22.12. still stood on the chart after its stop). The journal files stay as they are."""
    from src.dashboard.paper_pause import paused

    result = {}
    for key, path in paths.items():
        if key in PLAN_JOURNALS and path is not None:
            try:
                result[key] = list(_journal_entries(key, path))
            except Exception:  # noqa: BLE001 - a journal must never break the chart
                result[key] = []
    if paused():
        result = {key: [e for e in entries if e.get("status") not in ("OPEN", "FILLED")] for key, entries in result.items()}
    return result


def market_picture(paths: Mapping[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """The Lagebild's current verdict for the chart while the paper pause hides its open trades; None if unknown or old.

    ``when`` is the picture's own time in Berlin, the zone the chart label names next to the price.
    """
    from src.dashboard.paper_pause import paused

    path = paths.get("lagebild")
    if path is None or not paused():
        return None
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
        latest = state["bilder"][-1]
        made = _epoch(latest["zeit"])
        age = (now or datetime.now(timezone.utc)).timestamp() - made
        if state.get("lage_unbekannt") or latest["lage"] not in ("LONG", "SHORT", "NEUTRAL") or not 0 <= age <= MARKET_PICTURE_MAX_AGE_S:
            return None
        return {"market": "BTC", "side": latest["lage"], "as_of": latest["zeit"],
                "when": datetime.fromtimestamp(made, BERLIN).strftime("%d.%m. %H:%M")}
    except Exception:  # noqa: BLE001 - a journal must never break the chart
        return None


def plan_overlays(journals: Mapping[str, Sequence[Mapping[str, Any]]], times: Sequence[int]) -> list[dict[str, Any]]:
    """TIM's paper plans placed on the shown candles: entry, stop and targets from the plan
    (or fill) until it closed, plus fill and exit times for markers. Corrected entries and
    plans that were never filled are left out; a plan that waits for its entry is drawn dashed."""
    if len(times) < 2:
        return []
    first, last = times[0], times[-1]

    def snap(value: Any) -> int | None:
        if not value:
            return None
        moment = _epoch(value)
        return times[max(0, bisect_right(times, moment) - 1)] if moment >= first else None

    plans = []
    for key, entries in journals.items():
        layer, label = PLAN_JOURNALS.get(key, (None, None))
        if layer is None:
            continue
        for entry in entries:
            if entry.get("excluded") or entry.get("status") not in PLAN_SHOWN or entry.get("entry") is None or entry.get("stop") is None:
                continue
            start = entry.get("filled_at") or entry.get("created_at")
            end_moment = _epoch(entry["closed_at"]) if entry.get("closed_at") else last
            if not start or end_moment < first:
                continue
            t1 = snap(start) or first
            t2 = snap(entry.get("closed_at")) if entry.get("closed_at") else last
            if t2 is None or t2 < t1:
                continue
            if t2 == t1:
                index = times.index(t1)
                t2 = times[min(index + 1, len(times) - 1)]
            # A running trade: where the stop stood since the fill and where it is now (Uzi 27.10.2026).
            steps = []
            if entry.get("status") == "FILLED":
                from src.dashboard.plan_journal import stop_steps
                for at, price, kind in stop_steps(entry):
                    when = snap(at) or first
                    if steps and steps[-1][0] == when:
                        steps[-1] = [when, price, kind]
                    else:
                        steps.append([when, price, kind])
            plans.append({
                "id": entry.get("id"), "journal": key, "group": layer, "label": label, "market": PLAN_MARKET.get(key, "spot"),
                "timeframe": PLAN_TIMEFRAMES.get(key),
                "direction": entry.get("direction"),
                "status": entry.get("status"), "entry": float(entry.get("fill_price") or entry["entry"]), "stop": float(entry["stop"]),
                "targets": [float(t) for t in entry.get("targets") or [] if t is not None], "t1": t1, "t2": t2,
                "fill_t": snap(entry.get("filled_at")), "close_t": snap(entry.get("closed_at")),
                "net_r": entry.get("net_r"), "exit_reason": entry.get("exit_reason"), "clipped": _epoch(start) < first,
                "stop_steps": steps, "stop_now": steps[-1][1] if steps else float(entry["stop"]),
            })
    plans.sort(key=lambda item: item["t1"])
    # The newest PLAN_LIMIT per layer: hidden old rule layers must not push Lagebild or KI-Gehirn trades out (Codex 15.12.2026).
    kept: dict[str, int] = {}
    newest = []
    for plan in reversed(plans):
        if kept.get(plan["group"], 0) < PLAN_LIMIT:
            kept[plan["group"]] = kept.get(plan["group"], 0) + 1
            newest.append(plan)
    return newest[::-1]


def merge_bubbles(first: dict[str, Any], second: dict[str, Any] | None, second_venue_present: bool) -> dict[str, Any]:
    """Binance bubbles plus the Bybit ones (Issue #162): ``venue`` on every item, the largest ``MAX_BUBBLES_VIEW`` kept.

    Without a second store the items get ``venue = "binance"`` and ``venues`` names Binance only, so the
    chart says what it shows.
    """
    from src.dashboard.footprint_data import MAX_BUBBLES_VIEW

    items = [{**item, "venue": "binance"} for item in first.get("items") or []]
    venues = ["binance"]
    if second_venue_present:
        venues.append("bybit")
        items += [{**item, "venue": "bybit"} for item in (second or {}).get("items") or []]
    items = sorted(sorted(items, key=lambda i: i["usd"], reverse=True)[:MAX_BUBBLES_VIEW], key=lambda i: i["time"])
    merged = {**first, "items": items, "venues": venues}
    if items:
        merged["min_usd"] = round(min(i["usd"] for i in items), 2)
        merged["max_usd"] = round(max(i["usd"] for i in items), 2)
        merged["note"] = None
    return merged



def _usdt_dominance_model(model: dict[str, Any], timeframe: str, context: Mapping[str, Any] | None, now: datetime) -> dict[str, Any]:
    """USDT.D tab (Uzi 18.11.2026): own candles from recorded CoinGecko samples, swing marks, EMA, BOS/MSS and trend lines."""
    from src.dashboard import usdt_dominance as ud

    model["notes"].append(ud.SOURCE_NOTE)
    if timeframe not in ud.OFFERED:
        model["notes"].append(f"USDT.D: Zeitrahmen {timeframe} gibt es nicht (5m bis 1M).")
        return model
    ctx = (context or {}).get("usdtd") if context else None
    seconds = INTERVAL_SECONDS[timeframe]
    rows = ud.candle_rows(ctx, timeframe, seconds, now)
    model["groups"] = GROUP_NAMES
    if ctx and ctx.get("error"):
        model["notes"].append(f"CoinGecko nicht erreichbar ({ctx['error']}): Aufzeichnung wartet, letzte Werte bleiben.")
    candles = clean_candles(rows, timeframe)
    if len(candles) < 2:
        model["notes"].append("Noch zu wenige Aufzeichnungen für diesen Zeitrahmen (Kerzen bis 12 h füllen sich alle 5 Minuten; 1d und mehr haben Verlauf).")
        return model
    for c in candles:
        c["closed"] = bool(c.get("closed", True))
    model["candles"] = [{"time": _epoch(c["open_time"]), "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"],
                         "volume": 0.0, "closed": c["closed"]} for c in candles]
    model["last"] = candles[-1]["close"]
    model["last_closed"] = next((c["close_time"].isoformat() for c in reversed(candles) if c["closed"]), None)
    model["stale_after_seconds"] = seconds + 900
    model["candle_market"] = "spot"
    market_name = tab_label(model["symbol"])
    drawings = structure_drawings(candles, timeframe, market_name) + trend_drawings(candles, timeframe, market=market_name) + ud.indicator_drawings(candles, timeframe)
    model["drawings"] = place_drawings(drawings, [_epoch(c["open_time"]) for c in candles])
    model["tpo"], model["volume_profile"], model["footprint"] = [], [], {"step": None, "bars": [], "note": None}
    model["bubbles"] = {"items": [], "min_usd": None, "max_usd": None, "note": None}
    return model


def _gex_view(snapshot: Mapping[str, Any]) -> dict[str, Any] | None:
    """The part of a gamma snapshot the GEX bar profile needs; None when the snapshot has no profile."""
    profile = snapshot.get("gex_profile") or {}
    rows = profile.get("strikes")
    if not rows or profile.get("columns") != PROFILE_COLUMNS:  # an older layout would be read as other quantities
        return None
    overall = snapshot.get("all_expiries") or {}
    return {"as_of": snapshot.get("as_of"), "spot": snapshot.get("spot"), "regime": overall.get("regime"),
            "net": overall.get("net_gex_usd_per_1pct"), "flip": overall.get("gamma_flip"),
            "call_wall": overall.get("call_wall"), "put_wall": overall.get("put_wall"), "strikes": rows,
            "source_as_of": snapshot.get("source_as_of"), "oi_delay_hours": snapshot.get("open_interest_delay_hours"),
            "currency": (profile.get("units") or {}).get("open_interest")}


def build_live_chart(symbol: str | None, timeframe: str | None, runtime_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
                     cache: KlineCache | None = None, now: datetime | None = None, footprint: Mapping[str, Any] | None = None,
                     plan_journals: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
                     gamma: Mapping[str, Any] | None = None, liquidation: Mapping[str, Any] | None = None,
                     perp: Mapping[str, Any] | None = None, open_interest: Mapping[str, Any] | None = None,
                     market: str | None = None, context: Mapping[str, Any] | None = None,
                     macro: Sequence[Mapping[str, Any]] | None = None, perp_cache: KlineCache | None = None,
                     liquidation_root: Any = None, bybit: Mapping[str, Any] | None = None,
                     gamma_zones: Mapping[str, Any] | None = None,
                     gamma_zone_watch: Mapping[str, Any] | None = None,
                     gamma_log: Any = None, gamma_zone_history: Any = None,
                     market_picture: Mapping[str, Any] | None = None,
                     monkey: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Everything the interactive chart draws, as JSON-ready data.

    ``gamma_log`` (gamma_data's level log) and ``gamma_zone_history`` (gamma_zones' history) add the earlier
    positions of the gamma levels and zones as finished segments (Uzi 11.12.2026: expired levels stay visible).

    ``gamma_zones`` is ``DashboardState.gamma_zones`` (gamma_zones.py): gamma levels with a standing order book
    wall as bands (group "gamma_ob"); ``gamma_zone_watch`` is its shadow log, for the count in the notes.

    ``footprint`` is the runtime's aggregated aggTrades store (``DashboardState.footprint``);
    it feeds the volume profiles, footprint bars and volume bubbles (large market orders) for the symbol TIM collects.
    ``plan_journals`` (journal key -> entries, see ``load_plan_journals``) adds TIM's paper
    plans for BTCUSDT, the only symbol the journals follow.
    ``gamma`` is ``DashboardState.gamma`` (snapshot per symbol, gamma_data.py): options
    levels (flip, walls, max pain, expected move) as group "gamma".
    ``liquidation`` is ``DashboardState.liquidation`` (estimate per symbol, liquidation_data.py):
    heat cells under model key ``liquidation`` and the strongest clusters as group "liq".
    ``perp`` is ``DashboardState.perp_flow`` (perp_flow.py, same shape as ``footprint``) and
    ``market`` ("spot" or "perp") picks which trades feed volume profile, footprint and bubbles;
    with "perp" the candles come from the perpetual too (``perp_cache``), so cells and bubbles sit on
    the candles they belong to (perp trades a basis away from spot), and so do the levels, value
    areas, TPO and VWAP (perp klines and perp trades); only TIM's paper plans stay on spot (``plans_market``),
    ``basis`` tells how far spot sits from the perp. Both feed the CVD lines (group "cvd"). ``open_interest`` is
    ``DashboardState.open_interest``: hourly open interest with its 7.5-day Z-score (group "oi").
    ``context`` is ``market_context.CACHE.snapshot(symbol)``: funding rate (group "funding") and
    Coinbase premium (group "premium") for this symbol, and the market-wide daily BTC/USDT dominance
    (group "dominance", key "dominance" in ``context``); all three start hidden.
    ``macro`` is the macro calendar (``macro_calendar.load_calendar``; read from its file when
    None): US-CPI and FOMC release dates as markers on the candle they fall in (group "macro").
    ``liquidation_root`` is the S12 collector's data folder (``liquidation_events.default_root`` when
    None): real Binance and Bybit liquidations of the window under key ``liquidations`` (group "liqev");
    ``False`` skips the read (tests without a record).
    ``bybit`` is ``DashboardState.bybit_flow`` (bybit_flow.py): when the perp is shown, its large taker
    orders join the Binance bubbles as a second venue (``venue`` on every item); footprint, CVD and
    profiles stay Binance.
    ``monkey`` is ``DashboardState.monkey_bands`` (monkey_bands.py): coloured zones where one side of the order
    book is heavier (group "monkey", BTC only).
    """
    symbol = symbol if symbol in SYMBOLS else DEFAULT_SYMBOL
    timeframe = timeframe if timeframe in VIEW_TIMEFRAMES else DEFAULT_VIEW
    cache = cache or (INDEX_CACHE if symbol in INDEX_SYMBOLS else CACHE)
    now = now or datetime.now(timezone.utc)
    model: dict[str, Any] = {"symbol": symbol, "name": SYMBOL_NAMES[symbol], "timeframe": timeframe, "symbols": list(SYMBOLS),
                             "timeframes": list(VIEW_TIMEFRAMES), "generated_at": now.isoformat(), "read_only": True,
                             "provenance": PROVENANCE, "candles": [], "drawings": [], "groups": GROUP_NAMES,
                             "default_groups": list(DEFAULT_GROUPS), "notes": [], "plans": [], "liquidation": None, "fib": None,
                             "gex": None,  # GEX per strike for the bar profile (group "gex"), None = no snapshot
                             "gamma_as_of": None,  # time of the gamma snapshot behind the "gamma" lines; None = no snapshot
                             "markets": {"names": MARKETS, "active": DEFAULT_MARKET, "available": []}, "cvd": None, "oi": None,
                             "funding": None, "premium": None, "dominance": None, "macro": [], "macro_ahead": [], "liquidations": None,
                             "day_light": None,  # calm or restless BTC day (day_light.py), None = unknown or not BTC
                             "overview": None,  # the one start view (overview.py), None = no levels
                             "monkey": None,  # order book weight in four bands around the price (monkey_bands.py)
                             "elliott": None,  # one possible wave count (elliott.py)
                             "interval_seconds": INTERVAL_SECONDS.get(timeframe)}
    if symbol == "USDTD":
        return _usdt_dominance_model(model, timeframe, context, now)
    if symbol == "PAXGUSDT":
        model["notes"].append(GOLD_NOTE)
    if symbol == "XMRUSDT":
        model["notes"].append(XMR_NOTE)
    if symbol in INDEX_SYMBOLS:
        if timeframe not in YAHOO_FRAMES:
            model["notes"].append(INDEX_NOTE)
            model["notes"].append(f"Nasdaq-100: Zeitrahmen {timeframe} gibt es nicht (Quelle liefert 1m, 5m, 15m, 30m, 1h, 2h, 4h, 1d, 1w, 1M).")
            return model
    intraday = INTERVAL_SECONDS[timeframe] <= 14400  # profiles, footprint and bubbles only on intraday views
    spot_trades = footprint if footprint and footprint.get("symbol") == symbol and footprint.get("days") else None
    if symbol in INDEX_SYMBOLS and intraday and timeframe in YAHOO_FRAMES:
        # No single trades for the index: footprint, profiles and CVD from 1m candles, marked as approximation.
        from src.dashboard.index_data import CANDLE_HISTORY, candle_store

        minute_rows, _ = cache.get(symbol, "1m", CANDLE_HISTORY)
        spot_trades = candle_store(minute_rows, symbol, now)
        if spot_trades:
            model["notes"].append(INDEX_FOOTPRINT_NOTE)
    perp_trades = perp if perp and perp.get("symbol") == symbol and perp.get("days") else None
    available = [key for key, store in (("spot", spot_trades), ("perp", perp_trades)) if store]
    active = market if market in available else (available[0] if available else DEFAULT_MARKET)
    candle_market = "perp" if symbol in PERP_ONLY else "spot"
    rows, error = [], None
    if intraday and active == "perp" and symbol not in PERP_ONLY:
        # Perp trades on spot candles sat a basis (~30 USD on BTC) away: candles from the same market.
        rows, error = (perp_cache or PERP_CACHE).get(symbol, timeframe, VIEW_LIMIT)
        if rows:
            candle_market = "perp"
        else:
            model["notes"].append(f"Perp-Kerzen nicht erreichbar ({error}): Spot-Kerzen mit Spot-Trades gezeigt.")
            active = "spot" if spot_trades else active
    model["candle_market"] = candle_market
    if candle_market == "spot" or symbol in PERP_ONLY:
        rows, error = cache.get(symbol, timeframe, VIEW_LIMIT)
        if error:
            model["notes"].append(error)
        rows = stream_rows(symbol, timeframe, rows)
    if symbol in INDEX_SYMBOLS:
        from src.dashboard.index_data import PROVENANCE as KEYED

        model["index_source"] = "twelvedata" if rows and rows[-1].get("provenance") == KEYED else "yahoo"
        ratio = rows[-1].get("index_ratio") if rows else None
        if ratio:
            model["index_ratio"] = ratio
            model["notes"].append(INDEX_SCALED_NOTE.format(ratio=f"{ratio:.2f}".replace(".", ",")))
        else:
            model["notes"].append(INDEX_KEY_NOTE if model["index_source"] == "twelvedata" else INDEX_NOTE)
    candles = clean_candles(rows, timeframe)
    flags = {c["open_time"]: c.get("closed", True) for c in (dict(r, open_time=datetime.fromisoformat(str(r["open_time"]))) for r in rows)}
    if not candles and symbol == "BTCUSDT" and runtime_series and runtime_series.get(timeframe):
        candles = clean_candles(runtime_series[timeframe], timeframe)
        flags = {}
        model["notes"].append("Kerzen aus der TIM-Runtime (Börse nicht erreichbar).")
    for c in candles:
        c["closed"] = flags.get(c["open_time"], c.get("closed", True))
    if len(candles) < 2:
        model["notes"].append("Keine Kerzen für diese Auswahl.")
        return model
    model["candles"] = [{"time": _epoch(c["open_time"]), "open": c["open"], "high": c["high"], "low": c["low"],
                         "close": c["close"], "volume": c["volume"], "closed": bool(c["closed"])} for c in candles]
    model["last"] = candles[-1]["close"]
    model["last_closed"] = next((c["close_time"].isoformat() for c in reversed(candles) if c["closed"]), None)
    # Freshness in the chart head (Hermes 17.11.2026): the newest closed candle is normally younger than one
    # interval; five minutes more and the supply has likely stopped.
    # The Nasdaq index is delayed and has no candles outside US trading hours: no warning there.
    model["stale_after_seconds"] = None if symbol in INDEX_SYMBOLS else INTERVAL_SECONDS.get(timeframe, 0) + 300

    # Uzi 09.11.2026 (Mentor-Sicht): with "Perp" the levels, value areas, TPO and VWAP come from the
    # perpetual too (klines and perp trades); spot and perp are different auctions and sit a basis apart.
    level_perp = candle_market == "perp" and symbol not in PERP_ONLY
    level_cache = (perp_cache or PERP_CACHE) if level_perp else cache
    level_source, source_name, notes = _level_series(symbol, runtime_series, level_cache, now, perp=level_perp)
    model["notes"].extend(notes)
    model["level_source"] = source_name
    model["level_market"] = "perp" if level_perp else "spot"
    trades = (perp_trades if level_perp else spot_trades)
    if level_perp:
        spot_rows, _ = cache.get(symbol, timeframe, 2)
        basis = (float(spot_rows[-1]["close"]) - candles[-1]["close"]) if spot_rows else None
        model["basis"] = round(basis, 2) if basis is not None else None
        basis_text = f" (Spot liegt {basis:+.0f} USDT daneben)" if basis is not None else ""
        model["notes"].append("Kerzen, Footprint, Bubbles, Level, VP und TPO aus dem Perp; TIM-Pläne bleiben auf Spot-Preisen (KI-Gehirn: Perp)" + basis_text + ".")
    tpo_series = None
    if trades:
        # Longer 30m history for the naked tPOC check than the runtime keeps (same Binance candles, cached).
        longer, _ = level_cache.get(symbol, "30m", VIEW_LIMIT)
        if len(longer) > len(level_source.get("30m") or []):
            tpo_series = {"30m": longer}
    drawings = level_drawings(level_source, now, trades, tpo_series, index_session=symbol in INDEX_SYMBOLS)
    if INTERVAL_SECONDS[timeframe] >= 86400:
        drawings = [d for d in drawings if d["group"] not in INTRADAY_ONLY]
    market_name = tab_label(symbol)
    drawings += structure_drawings(candles, timeframe, market_name) + trend_drawings(candles, timeframe, market=market_name)
    from src.dashboard.htf_levels import build_htf_levels

    drawings += vwap_drawings(build_htf_levels(level_source, now, trades=trades)["vwaps"], candles, timeframe, now, trades)
    window_start = float(model["candles"][0]["time"]) if model["candles"] else now.timestamp()
    past_gamma, open_since = [], {}
    if gamma_log is not None:
        from src.dashboard.gamma_data import history_drawings as gamma_history

        past_gamma, open_since = gamma_history(gamma_log, symbol, window_start, now)
        drawings += past_gamma
    if gamma and gamma.get(symbol):
        from src.dashboard.gamma_data import _same_level as gamma_same_level, chart_drawings as gamma_drawings, with_age

        gamma_items, gamma_notes = gamma_drawings(gamma[symbol], now)
        for item in gamma_items:  # the level log knows the start of a level standing longer than the restart reach
            run = open_since.get(item.get("key"))  # only the run of this very price: a level that just moved starts now
            same_expiry = item.get("key") != "max_pain" or run is None or run.get("expiry") == (gamma[symbol].get("main_expiry") or {}).get("expiry")
            if run and same_expiry and gamma_same_level(item["price"], run["price"]):
                if _epoch(run["since"]) < _epoch(item["start"]):
                    item["start"] = run["since"]
                if run["brief"]:
                    gamma_notes.append(f"{item['label']}: geglättet, {run['brief']} kürzere Wechsel unter 15 Min nicht gezeichnet.")
        if model.get("candle_market") == "perp" and gamma_items:
            # Gamma levels are prices of the Deribit index. On a perpetual chart each line is drawn where that level
            # lies on the perpetual (index level x the ratio the snapshot saw), so line and reading agree; without a
            # ratio the lines stay on the index value and say so.
            ratio = (gamma[symbol].get("analysis_input") or {}).get("perp_ratio")
            if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and 0.5 < ratio < 2.0:
                for item in gamma_items:
                    item.update(index_level=item["price"], price=round(float(item["price"]) * ratio, 2), chart_scale="perp")
                gamma_notes.append("Gamma-Linien auf den Perp umgerechnet (Level gelten für den Deribit-Index).")
            else:
                for item in gamma_items:
                    item["chart_scale"] = "perp_unknown"
                gamma_notes.append("Gamma-Linien stehen auf dem Index-Wert: Abstand zwischen Perp und Deribit-Index unbekannt.")
        current = with_age(gamma[symbol], now)  # stale lines are hidden, so are the bars
        model["gex"] = None if current["stale"] else _gex_view(gamma[symbol])
        model["gamma_as_of"] = gamma[symbol].get("as_of")  # when TIM fetched the Deribit book summary (P14/P18)
        drawings += gamma_items
        model["notes"].extend(gamma_notes)
    if gamma_zone_history is not None:
        from src.dashboard.gamma_zones import history_drawings as zone_history

        drawings += zone_history(gamma_zone_history, symbol, window_start, now)
    if gamma_zones and gamma_zones.get(symbol):
        from src.dashboard.gamma_zones import chart_drawings as zone_drawings

        zone_items, zone_notes = zone_drawings(gamma_zones[symbol], gamma_zone_watch, now, gamma_zone_history, symbol)
        drawings += zone_items
        model["notes"].extend(zone_notes)
    if liquidation and liquidation.get(symbol):
        from src.dashboard.liquidation_data import chart_layer as liquidation_layer
        from src.dashboard.liquidation_data import for_timeframe as liquidation_for_timeframe

        chosen = liquidation_for_timeframe(liquidation, symbol, INTERVAL_SECONDS.get(timeframe or ""), now)
        model["liquidation"], liq_items, liq_notes = liquidation_layer(chosen, model["candles"][0]["time"], now)
        drawings += liq_items
        model["notes"].extend(liq_notes)
    times = [c["time"] for c in model["candles"]]
    if open_interest and open_interest.get("symbol") == symbol:
        from src.dashboard.perp_flow import oi_chart

        model["oi"] = oi_chart(open_interest, times[0], now)
        if model["oi"] and model["oi"]["stale"]:
            model["notes"].append("Open Interest: Binance-Stand älter als 3 h, ausgeblendet.")
            model["oi"] = None
        elif model["oi"] and len(model["oi"]["venues"]) > 1:
            names = " + ".join(v["venue"].capitalize() for v in model["oi"]["venues"])
            model["notes"].append(f"Open Interest je Börse ({names}, BTC); Z-Score auf Binance.")
        elif model["oi"]:
            model["notes"].append("Open Interest nur Binance (Bybit noch ohne Stand).")
    if liquidation_root is not False and symbol == "BTCUSDT":
        from src.dashboard.liquidation_events import chart_items as liquidation_items

        model["liquidations"] = liquidation_items(liquidation_root, symbol, times[0], now)
        if model["liquidations"].get("note"):
            model["notes"].append(model["liquidations"]["note"])
    if context:
        from src.dashboard.market_context import funding_chart, premium_chart

        for key, part, label in (("funding", funding_chart, "Funding Rate"), ("premium", premium_chart, "Coinbase-Premium")):
            snapshot = context.get(key)
            if not snapshot or snapshot.get("symbol") != symbol:
                continue
            model[key] = part(snapshot, times[0], now)
            if model[key] and model[key]["stale"]:
                model["notes"].append(f"{label}: Stand älter als 3 h, ausgeblendet.")
                model[key] = None
        from src.dashboard.market_context import dominance_chart

        model["dominance"] = dominance_chart(context.get("dominance"), times[0], now)
        if model["dominance"] and model["dominance"]["stale"]:
            model["notes"].append("Dominanz: letzter Tageswert älter als 3 Tage, ausgeblendet.")
            model["dominance"] = None
    model["drawings"] = place_drawings(drawings, times)
    model["fib"] = fib_retracement(candles, timeframe, market=tab_label(symbol))
    model["plans"] = plan_overlays(plan_journals, times) if plan_journals and symbol == "BTCUSDT" else []
    model["market_picture"] = dict(market_picture) if market_picture and symbol == "BTCUSDT" else None
    model["plans_market"] = "spot"  # the paper journals price on Binance spot (KI-Gehirn: perp, its label says so on a spot chart)
    chart_market = "perp" if level_perp else "spot"
    for plan in model["plans"]:  # a plan priced on the other market says so
        if plan["market"] != chart_market:
            plan["label"] = f"{plan['label']} ({'Spot' if plan['market'] == 'spot' else 'Perp'})"
    if symbol == "BTCUSDT":
        from src.dashboard.day_light import day_light

        try:
            model["day_light"] = day_light(cache.get(symbol, "4h", VIEW_LIMIT)[0], now)
        except Exception:  # noqa: BLE001 - a display line must never break the chart
            model["day_light"] = None
    from src.dashboard.macro_calendar import chart_markers, load_calendar, upcoming_markers

    calendar = load_calendar() if macro is None else macro
    model["macro"] = chart_markers(calendar, times, INTERVAL_SECONDS[timeframe], now)
    model["macro_ahead"] = upcoming_markers(calendar, times, INTERVAL_SECONDS[timeframe], now)
    model["tpo"], model["volume_profile"], model["footprint"] = [], [], {"step": None, "bars": [], "note": None}
    model["bubbles"] = {"items": [], "min_usd": None, "max_usd": None, "note": None}
    if intraday:  # profiles per day only make sense on intraday views
        first_time = times[0]
        model["tpo"] = [p for p in tpo_profiles(level_source, now) if _epoch(p["end"]) > first_time]
        from src.dashboard.footprint_data import footprint_bars, volume_bubbles, volume_profiles

        model["markets"] = {"names": MARKETS, "active": active, "available": available}
        if market == "perp" and not perp_trades:
            model["notes"].append("Perp-Trades noch nicht da (Sammler startet mit dem Vortag): Spot gezeigt.")
        trades_shown = perp_trades if active == "perp" else spot_trades
        if trades_shown:
            model["volume_profile"] = [p for p in volume_profiles(trades_shown, now) if _epoch(p["end"]) > first_time]
            model["footprint"] = footprint_bars(trades_shown, times, INTERVAL_SECONDS[timeframe])
            model["bubbles"] = volume_bubbles(trades_shown, times, INTERVAL_SECONDS[timeframe])
            bybit_trades = bybit if active == "perp" and bybit and bybit.get("symbol") == symbol and bybit.get("days") else None
            model["bubbles"] = merge_bubbles(model["bubbles"], volume_bubbles(bybit_trades, times, INTERVAL_SECONDS[timeframe]) if bybit_trades else None,
                                             bybit_trades is not None)
            if symbol == "BTCUSDT":  # thresholds are in BTC (bubble_sum.MIN_BTC)
                from src.dashboard import bubble_sum

                sums = bubble_sum.clusters(bubble_sum.orders_from_store(trades_shown, times[0], times[-1] + INTERVAL_SECONDS[timeframe]))
                model["bubble_sums"] = {"items": sums, "min_btc": bubble_sum.MIN_BTC, "window_s": bubble_sum.WINDOW_S,
                                        "price_pct": bubble_sum.PRICE_PCT}
                model["drawings"] = model["drawings"] + place_drawings(bubble_sum.drawings(sums, now.timestamp()), times)
            model["trade_source"] = trades_shown.get("source")
            model["trades_updated_at"] = trades_shown.get("updated_at")
        if spot_trades or perp_trades:
            from src.dashboard.footprint_data import cvd_lines

            model["cvd"] = cvd_lines(spot_trades, perp_trades, times, INTERVAL_SECONDS[timeframe])
        if perp_trades:
            model["perp_health"] = perp_trades.get("health")
        elif footprint and footprint.get("days"):
            model["footprint"]["note"] = f"Volume Profile und Footprint aus echten Trades gibt es nur für {footprint.get('symbol')}: TIM sammelt nur dort Trades."
        else:
            model["footprint"]["note"] = "Noch keine Trades aus der TIM-Datenbank (Runtime liefert sie alle 2 Minuten)."
    elif timeframe == "1d" and (spot_trades or perp_trades):  # buying minus selling per day, as far back as trades are kept
        from src.dashboard.footprint_data import cvd_lines

        model["cvd"] = cvd_lines(spot_trades, perp_trades, times, INTERVAL_SECONDS[timeframe])
    if not any(d["group"] in ("day", "week") for d in model["drawings"]):
        model["notes"].append("Keine Tages-/Wochenlevel: zu wenige geschlossene 30m- und 1h-Kerzen.")
    from src.dashboard import elliott

    try:
        model["elliott"] = elliott.count(model["candles"]) if timeframe in elliott.TIMEFRAMES else None
    except Exception:  # noqa: BLE001 - a display layer must never break the chart
        model["elliott"] = None
    from src.dashboard.monkey_bands import chart_bands

    try:
        model["monkey"] = chart_bands(monkey, model["candles"], INTERVAL_SECONDS[timeframe], symbol, now)
    except Exception:  # noqa: BLE001 - a display layer must never break the chart
        model["monkey"] = None
    from src.dashboard.overview import overview

    try:
        model["overview"] = overview(model)
    except Exception:  # noqa: BLE001 - a display block must never break the chart
        model["overview"] = None
    return model
