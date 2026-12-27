"""Geschlossene Kerzen eines Coins (Perpetual) aus öffentlichen Quellen: Binance, sonst Hyperliquid."""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable, Sequence
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BINANCE = "https://fapi.binance.com/fapi/v1/klines"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"
SECONDS = {"15m": 900, "1h": 3600}
BINANCE_LIMIT = 1500
TIMEOUT_SECONDS = 15
MAX_ALTER = 2 * 3600  # so alt darf das Ende der letzten Kerze höchstens sein
MAX_FILLED = 0.05  # höchstens dieser Anteil darf aus Lücken ohne Handel aufgefüllt sein

Row = tuple[int, float, float, float, float]  # Beginn (Unix-Sekunden), Open, High, Low, Close
Request_ = Callable[[str, bytes | None], Any]


class KerzenFehler(Exception):
    """Für diesen Coin gibt es keine brauchbaren Kerzen; der Text ist für den Nutzer."""


def request_json(url: str, body: bytes | None = None) -> Any:
    request = Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": "TIM/1.0"})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def _binance(coin: str, tf: str, start: int, end: int, request: Request_) -> list[Row]:
    rows: list[Row] = []
    cursor = start
    while cursor < end:
        query = urlencode({"symbol": f"{coin}USDT", "interval": tf, "startTime": cursor * 1000,
                           "endTime": end * 1000 - 1, "limit": BINANCE_LIMIT})
        page = request(f"{BINANCE}?{query}", None)
        rows += [(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in page]
        if len(page) < BINANCE_LIMIT:
            break
        cursor = rows[-1][0] + SECONDS[tf]
    return rows


def _hyperliquid(coin: str, tf: str, start: int, end: int, request: Request_) -> list[Row]:
    body = {"type": "candleSnapshot", "req": {"coin": coin, "interval": tf, "startTime": start * 1000, "endTime": end * 1000 - 1}}
    page = request(HYPERLIQUID, json.dumps(body).encode())
    return [(int(r["t"]) // 1000, float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"])) for r in page or []]


def lueckenlos(rows: Sequence[Row], step: int, end: int) -> list[Row]:
    """Sortierte, geschlossene Kerzen ohne Lücke; Zeiten ohne Handel werden mit dem letzten Schlusskurs gefüllt."""
    closed = {r[0]: r for r in rows if r[0] % step == 0 and r[0] + step <= end}
    if not closed:
        raise KerzenFehler("keine geschlossenen Kerzen erhalten")
    if any(not all(math.isfinite(v) and v > 0 for v in r[1:]) or r[3] > min(r[1], r[4]) or r[2] < max(r[1], r[4])
           for r in closed.values()):
        raise KerzenFehler("unmögliche Kurse in den Kerzen")
    first, last = min(closed), max(closed)
    if last + step < end - MAX_ALTER:
        raise KerzenFehler(f"letzte Kerze ist {(end - last - step) / 3600:.0f} Stunden alt")
    out: list[Row] = []
    filled = 0
    for t in range(first, last + 1, step):
        row = closed.get(t)
        if row is None:
            filled += 1
            row = (t, *[out[-1][4]] * 4)
        out.append(row)
    if filled > MAX_FILLED * len(out):
        raise KerzenFehler(f"zu viele fehlende Kerzen ({filled} von {len(out)})")
    return out


def lade(coin: str, tf: str, tage: int, min_tage: int, now: float | None = None,
         request: Request_ = request_json) -> tuple[list[Row], str]:
    """``(Kerzen [Zeit, O, H, L, C], Quelle)`` der letzten ``tage`` Tage aus der ersten Quelle mit ``min_tage`` Tagen."""
    if not re.fullmatch(r"[A-Za-z0-9]{1,20}", coin):
        raise KerzenFehler(f"{coin!r} ist kein Coin-Kürzel")
    step = SECONDS[tf]
    end = int(now if now is not None else time.time()) // step * step
    start = end - tage * 86400
    gruende = []
    for name, load in (("Binance", _binance), ("Hyperliquid", _hyperliquid)):
        try:
            kerzen = lueckenlos(load(coin, tf, start, end, request), step, end)
            if len(kerzen) * step >= min_tage * 86400:
                return kerzen, name
            gruende.append(f"{name}: nur {len(kerzen) * step // 86400} Tage Kerzen, nötig sind {min_tage}")
        except KerzenFehler as error:
            gruende.append(f"{name}: {error}")
        except HTTPError as error:
            gruende.append(f"{name}: HTTP {error.code}")
        except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError) as error:
            gruende.append(f"{name}: {type(error).__name__} {getattr(error, 'reason', '')}".rstrip())
    raise KerzenFehler(f"keine Kerzen für {coin} ({'; '.join(gruende)})")
