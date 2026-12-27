"""Dollar side for the BTC read (Uzi 17.12.2026): USDT dominance, the dollar index and the US stock market.

Uzi 17.12.2026: "diese ganze USD-Index, USD-Dominance ... das muss auch unbedingt in die Analysen einfließen ... sowie
Nasdaq und S&P 500". An experienced trader in the group reads BTC against these ("reclaim and send again on usdt
dominance or it dumps"). Three plain rules, first estimates, untested:

- USDT dominance (Tether share of the crypto market) rising = money parks in stablecoins = pressure on BTC.
- Dollar index (DXY) rising = stronger dollar = headwind for BTC.
- US stocks (Nasdaq 100 and S&P 500) rising = risk appetite = tailwind for BTC.

Sources, all without a key: USDT dominance from TIM's own 5-minute CoinGecko recording (``usdt_dominance``),
Nasdaq 100 and S&P 500 from the Binance perps QQQUSDT / SPYUSDT (trade around the clock, thin outside US hours),
DXY from Yahoo's public chart endpoint (unofficial, may fail; then the row is left out, never guessed).
The November influence study found that none of these runs ahead of BTC, they move together: a context line, not a
signal. No orders.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

FAPI_KLINES = "https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=1h&limit=30"
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1h&range=5d"
STOCKS = (("QQQUSDT", "Nasdaq 100"), ("SPYUSDT", "S&P 500"))
DXY = "DX-Y.NYB"
# a move counts from these 24h changes (relative %); below that the market is "flat"
MOVE = {"usdt_d": 0.8, "dxy": 0.2, "stocks": 0.5}
STALE = 3 * 86400  # older points: no 24h change (weekend for DXY is fine, a dead source is not)
MAX_AGE = 3600.0   # a build that keeps failing: after this the last good values are no longer handed out
TTL = 240.0        # one fetch per 4 minutes at most; the desk loop may ask every minute

Fetch = Callable[[str], bytes]


def _http(url: str) -> bytes:
    from urllib.request import Request, urlopen

    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (TIM-dashboard)", "Accept": "application/json"})
    with urlopen(request, timeout=8) as response:  # noqa: S310 - fixed public https endpoints above
        return response.read(2_000_001)


def parse_klines(raw: bytes | str) -> list[tuple[float, float]]:
    """(open time in s, close) from Binance klines."""
    return [(row[0] / 1000, float(row[4])) for row in json.loads(raw)]


def parse_yahoo(raw: bytes | str) -> list[tuple[float, float]]:
    """(time in s, close) from Yahoo's chart endpoint; empty hours are skipped."""
    res = json.loads(raw)["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    return [(float(t), float(c)) for t, c in zip(res.get("timestamp") or [], closes) if c is not None]


def _change(points: Sequence[tuple[float, float]], hours: float, now: float) -> float | None:
    """Relative change in % from the last point at least ``hours`` before the newest one."""
    if len(points) < 2 or now - points[-1][0] > STALE:
        return None
    last_t, last = points[-1]
    back = [v for t, v in points if t <= last_t - hours * 3600 + 60]
    return (last / back[-1] - 1) * 100 if back and back[-1] else None


def _row(key: str, name: str, points: Sequence[tuple[float, float]], now: float, sign: int) -> dict[str, Any] | None:
    """One market: last value, 4h/24h change, its direction and what that means for BTC (+1 tailwind, -1 pressure)."""
    if not points:
        return None
    ch24 = _change(points, 24, now)
    if ch24 is None:
        return None
    day = [v for t, v in points if t >= points[-1][0] - 24 * 3600]
    direction = 1 if ch24 >= MOVE[key] else -1 if ch24 <= -MOVE[key] else 0
    return {"key": key, "name": name, "last": points[-1][1], "change_4h": _change(points, 4, now), "change_24h": ch24,
            "high_24h": max(day), "low_24h": min(day), "direction": direction, "btc": direction * sign,
            "as_of": points[-1][0]}


def build(fetch: Fetch = _http, usdt_samples: Sequence[Mapping[str, Any]] | None = None,
          now: datetime | None = None, record: bool = True) -> dict[str, Any]:
    """The dollar side as rows plus one vote for BTC (-1 pressure, 0 none, +1 tailwind). One missing source drops
    its row only."""
    now_s = (now or datetime.now(timezone.utc)).timestamp()
    rows: list[dict[str, Any]] = []
    if usdt_samples is None:
        from src.dashboard import usdt_dominance as ud

        if record:  # the server keeps the 5-minute recording running; the CLI only reads
            ud.RECORDER.start()
        usdt_samples = ud.load_samples()
    row = _row("usdt_d", "USDT.D", [(float(s["t"]), float(s["usdt"])) for s in usdt_samples], now_s, -1)
    if row:
        rows.append(row)
    try:
        row = _row("dxy", "DXY", parse_yahoo(fetch(YAHOO_CHART.format(symbol=DXY))), now_s, -1)
        if row:
            rows.append(row)
    except Exception:  # noqa: BLE001 - unofficial source: leave the row out
        pass
    stocks = []
    for symbol, name in STOCKS:
        try:
            row = _row("stocks", name, parse_klines(fetch(FAPI_KLINES.format(symbol=symbol))), now_s, 1)
        except Exception:  # noqa: BLE001
            row = None
        if row:
            stocks.append(row)
    if stocks:  # Nasdaq and S&P count as ONE voice (they move together)
        avg = sum(r["change_24h"] for r in stocks) / len(stocks)
        d = 1 if avg >= MOVE["stocks"] else -1 if avg <= -MOVE["stocks"] else 0
        for r in stocks:
            r["direction"], r["btc"] = d, d
        rows.extend(stocks)
    voices = {r["key"]: r["btc"] for r in rows}
    total = sum(voices.values())
    usdt = voices.get("usdt_d", 0)
    # two voices agree, or USDT.D alone speaks and nobody disagrees (USDT.D is read first)
    vote = (1 if total > 0 else -1) if abs(total) >= 2 else usdt if usdt and total == usdt else 0
    return {"status": "OK" if rows else "EMPTY", "rows": rows, "voices": voices, "vote": vote,
            "generated_at": datetime.fromtimestamp(now_s, timezone.utc).isoformat()}


class Cache:
    """At most one fetch per TTL; a failed build keeps the last good one for ``MAX_AGE``, then there is no value."""

    def __init__(self, build_fn: Callable[[], dict[str, Any]] = build, ttl: float = TTL) -> None:
        self.build_fn, self.ttl = build_fn, ttl
        self.value: dict[str, Any] | None = None
        self.at = self.good_at = 0.0
        self.lock = threading.Lock()

    def get(self) -> dict[str, Any] | None:
        if os.environ.get("TIM_RUNTIME_ENV") == "test" and self.build_fn is build:  # tests never go online
            return None
        with self.lock:
            if self.value is None or time.time() - self.at >= self.ttl:
                try:
                    fresh = self.build_fn()
                except Exception:  # noqa: BLE001
                    fresh = None
                if fresh and (fresh.get("status") == "OK" or self.value is None):
                    self.value, self.good_at = fresh, time.time()
                self.at = time.time()
                if self.at - self.good_at > MAX_AGE:
                    self.value = None
            return self.value


CACHE = Cache()


def _num(row: Mapping[str, Any]) -> str:
    v = row["last"]
    return f"{v:.2f}" if row["key"] in ("usdt_d", "dxy") else f"{v:,.0f}"


def text(usd: Mapping[str, Any] | None, lang: str = "en") -> str:
    """One line for people: each market, its 24h move and what it means for BTC, then the USDT.D if-then."""
    if not usd or usd.get("status") != "OK":
        return ""
    de = lang == "de"
    effect = {1: "Rückenwind" if de else "tailwind", -1: "Druck" if de else "pressure", 0: "neutral"}
    parts = []
    for r in usd["rows"]:
        ch = r["change_24h"]
        word = ("steigt" if de else "rising") if r["direction"] > 0 else ("fällt" if de else "falling") if r["direction"] < 0 \
            else ("seitwärts" if de else "flat")
        name = ("USDT-Dominanz" if de else "USDT dominance") if r["key"] == "usdt_d" else \
            ("Dollar-Index" if de else "Dollar index") if r["key"] == "dxy" else r["name"]
        num, chg = _num(r), f"{ch:+.1f}"
        if de:
            num, chg = num.replace(",", ".") if r["key"] == "stocks" else num.replace(".", ","), chg.replace(".", ",")
        parts.append(f"{name} {num} {word} ({chg} % 24h) → {effect[r['btc']]}")
    out = "; ".join(parts) + "."
    u = next((r for r in usd["rows"] if r["key"] == "usdt_d"), None)
    if u:
        hi, lo = f"{u['high_24h']:.2f}".replace(".", ","), f"{u['low_24h']:.2f}".replace(".", ",")
        out += (f" Wenn USDT.D über {hi} steigt, gerät BTC unter Druck; fällt sie unter {lo}, hat BTC Luft nach oben."
                if de else f" If USDT.D rises above {u['high_24h']:.2f}, BTC comes under pressure; if it drops below {u['low_24h']:.2f}, BTC has room to rise.")
    return out


if __name__ == "__main__":  # for the Mac morning card: python -m src.dashboard.usd_context [de]
    import sys

    data = build(record=False)
    print(json.dumps({**data, "text": text(data, sys.argv[1] if len(sys.argv) > 1 else "en")}, ensure_ascii=False))
