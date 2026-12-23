"""Gamma exposure (GEX) per strike from one options-chain snapshot.

Convention (an assumption, not a fact about real positioning): dealers are
long the calls and short the puts that customers hold. Call GEX counts
positive, put GEX negative. Open interest does not reveal who is long or
short, so every number here is an estimate.

Unit: USD change of dealer delta per 1 % move of the underlying,
GEX = gamma * open_interest * multiplier * spot**2 * 0.01.
"""

from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Sequence

from src.options_gamma.greeks import bs_gamma

SECONDS_PER_YEAR = 365.0 * 24 * 3600
FLIP_WINDOW = 0.15  # the flip is searched within ±15 % of spot
FLIP_STEPS = 300


@dataclass(frozen=True, slots=True)
class OptionQuote:
    strike: float
    expiry: datetime
    is_call: bool
    open_interest: float
    implied_vol: float
    multiplier: float = 1.0

    def __post_init__(self) -> None:
        if self.expiry.tzinfo is None:
            raise ValueError("expiry must be timezone-aware")
        # NaN passes every comparison below; NaN and +/-inf must never reach gamma, GEX or flip (P21-1-06).
        if not all(math.isfinite(value) for value in (self.strike, self.open_interest, self.implied_vol, self.multiplier)):
            raise ValueError("strike, open_interest, implied_vol and multiplier must be finite")
        if self.open_interest < 0:
            raise ValueError("open interest must not be negative")
        if self.strike <= 0 or self.implied_vol <= 0 or self.multiplier <= 0:
            raise ValueError("strike, implied_vol and multiplier must be positive")


@dataclass(frozen=True, slots=True)
class StrikeExposure:
    strike: float
    call_gex: float
    put_gex: float

    @property
    def net_gex(self) -> float:
        return self.call_gex + self.put_gex


@dataclass(frozen=True, slots=True)
class GexProfile:
    symbol: str
    spot: float
    as_of: datetime
    strikes: tuple[StrikeExposure, ...]
    net_gex: float
    call_wall: float | None
    put_wall: float | None
    gamma_flip: float | None
    skipped_expired: int
    input_hash: str

    @property
    def regime(self) -> str:
        if self.net_gex > 0:
            return "POSITIVE_GAMMA"
        if self.net_gex < 0:
            return "NEGATIVE_GAMMA"
        return "NEUTRAL_GAMMA"


def chain_input_hash(symbol: str, spot: float, as_of: datetime, chain: Sequence[OptionQuote], rate: float) -> str:
    rows = sorted(
        [q.strike, q.expiry.isoformat(), q.is_call, q.open_interest, q.implied_vol, q.multiplier] for q in chain
    )
    payload = {"symbol": symbol, "spot": spot, "as_of": as_of.isoformat(), "rate": rate, "chain": rows}
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def _years(as_of: datetime, expiry: datetime) -> float:
    return (expiry - as_of).total_seconds() / SECONDS_PER_YEAR


def _finite(value: float, what: str) -> float:
    """P31-K1 (critique of B6): finite but extreme inputs can overflow to inf (or inf - inf = nan). Such a result is
    rejected like an invalid input instead of being passed on as a number."""
    if not math.isfinite(value):
        raise ValueError(f"{what} is not finite (overflow from extreme open interest or multiplier)")
    return value


def _quote_gex(quote: OptionQuote, spot: float, years: float, rate: float) -> float:
    gamma = bs_gamma(spot, quote.strike, years, quote.implied_vol, rate)
    value = _finite(gamma * quote.open_interest * quote.multiplier * spot * spot * 0.01, "quote GEX")
    return value if quote.is_call else -value


def _total_gex(live: Sequence[tuple[OptionQuote, float]], spot: float, rate: float) -> float:
    return _finite(sum(_quote_gex(q, spot, years, rate) for q, years in live), "total GEX")


def _check_spot_rate(spot: float, rate: float) -> None:
    """P21-1-06 (critique): NaN passes ``spot <= 0`` and rate was never checked; both feed every GEX number."""
    if not math.isfinite(spot) or spot <= 0:
        raise ValueError("spot must be a finite positive number")
    if not math.isfinite(rate):
        raise ValueError("rate must be a finite number")


def gex_at(chain: Sequence[OptionQuote], price: float, as_of: datetime, rate: float = 0.0) -> float:
    """Total estimated GEX if the underlying traded at ``price``; expired quotes are left out."""
    if not (math.isfinite(price) and math.isfinite(rate)):  # sign of price unchanged (grids may reach 0)
        raise ValueError("price and rate must be finite numbers")
    live = [(q, _years(as_of, q.expiry)) for q in chain]
    return _total_gex([(q, years) for q, years in live if years > 0], price, rate)


NEG_TO_POS = "NEG_TO_POS"  # as the price rises, model GEX turns from negative to positive
POS_TO_NEG = "POS_TO_NEG"


def zero_crossings(prices: Sequence[float], values: Sequence[float]) -> list[dict[str, Any]]:
    """Every sign change of ``values`` over rising ``prices``, each with its direction (linear interpolation).

    A grid point that is exactly zero counts once, and only if the signs on both sides differ (a touch is no flip)."""
    out: list[dict[str, Any]] = []
    last: tuple[float, float] | None = None  # last point with a non-zero value
    zero_at: float | None = None
    for price, value in zip(prices, values):
        if value == 0:
            zero_at = price if zero_at is None else zero_at
            continue
        if last is not None and (last[1] < 0) != (value < 0):
            cross = zero_at if zero_at is not None else last[0] + (price - last[0]) * (-last[1]) / (value - last[1])
            out.append({"price": cross, "direction": NEG_TO_POS if value > 0 else POS_TO_NEG})
        last, zero_at = (price, value), None
    return out


def sign_at(price: float, flips: Sequence[Mapping[str, Any]], net_gex: float | None,
            low: float | None, high: float | None) -> str | None:
    """Sign of model GEX at ``price``: "POSITIVE", "NEGATIVE" or None (unknown).

    Read from the crossing next to the price and its direction, never from "above or below the flip". Without a
    crossing the sign of the net GEX holds across the searched window. Outside the window nothing is known."""
    if low is None or high is None or not low <= price <= high:
        return None
    ordered = sorted(flips, key=lambda item: float(item["price"]))
    if not ordered:
        return None if not net_gex else "POSITIVE" if net_gex > 0 else "NEGATIVE"
    below = [item for item in ordered if float(item["price"]) < price]
    if any(float(item["price"]) == price for item in ordered):
        return None
    if below:
        return "POSITIVE" if below[-1]["direction"] == NEG_TO_POS else "NEGATIVE"
    return "NEGATIVE" if ordered[0]["direction"] == NEG_TO_POS else "POSITIVE"


def _search_grid(live: Sequence[tuple[OptionQuote, float]], spot: float, window: float, steps: int) -> list[float]:
    """Even grid over ±window of spot, refined around every quote whose gamma peak is narrower than a few steps.

    Gamma of one option is concentrated within about strike * iv * sqrt(years) of its strike. Close to expiry that
    is far less than one grid step, so there the grid gets points a quarter of that width apart, six widths out.
    Where several options overlap, points closer together than the finest of them asks for are dropped."""
    low, high = spot * (1 - window), spot * (1 + window)
    step = (high - low) / steps
    wanted: list[tuple[float, float]] = []
    for strike, width in {(q.strike, q.implied_vol * math.sqrt(years)) for q, years in live}:
        if strike * width < 5 * step:
            wanted.extend((p, strike * width / 4) for p in (strike * math.exp(k / 4 * width) for k in range(-24, 25))
                          if low <= p <= high)
    grid = [low + step * i for i in range(steps + 1)]
    last, last_gap = -math.inf, math.inf
    for price, gap in sorted(wanted):
        if price - last >= 0.99 * min(gap, last_gap):
            grid.append(price)
            last, last_gap = price, gap
    return sorted(set(grid))


def _hidden_points(prices: Sequence[float], values: Sequence[float], at) -> list[tuple[float, float]]:
    """Points of the other sign between grid points: where the curve dips towards zero and may cross it twice."""
    found = []
    for i in range(1, len(prices) - 1):
        left, mid, right = values[i - 1], values[i], values[i + 1]
        if mid == 0 or (left < 0) != (mid < 0) or (right < 0) != (mid < 0):
            continue
        sign = 1 if mid > 0 else -1
        if not (sign * mid <= sign * left and sign * mid <= sign * right) or abs(mid) > 2 * max(abs(left - mid), abs(right - mid)):
            continue
        a, b = prices[i - 1], prices[i + 1]
        for _ in range(60):  # ternary search for the lowest point towards zero
            x, y = a + (b - a) / 3, b - (b - a) / 3
            vx, vy = at(x), at(y)
            if sign * vx < 0 or sign * vy < 0:
                found.append((x, vx) if sign * vx < 0 else (y, vy))
                break
            a, b = (a, y) if sign * vx < sign * vy else (x, b)
    return found


def search_flips(chain: Sequence[OptionQuote], spot: float, as_of: datetime, rate: float = 0.0,
                 window: float = FLIP_WINDOW, steps: int = FLIP_STEPS) -> list[dict[str, Any]]:
    """Every sign change of model GEX within ±window of ``spot``, lowest price first, each with its direction."""
    live = [(q, years) for q, years in ((q, _years(as_of, q.expiry)) for q in chain) if years > 0]
    if not live:
        return []

    def at(price: float) -> float:
        return _total_gex(live, price, rate)

    grid = _search_grid(live, spot, window, steps)
    points = {price: at(price) for price in grid}
    points.update(_hidden_points(grid, [points[price] for price in grid], at))
    prices = sorted(points)
    flips = zero_crossings(prices, [points[price] for price in prices])
    for flip in flips:  # pin each crossing down on the curve itself, a straight line between grid points is not enough
        i = bisect_left(prices, flip["price"])
        a, b = prices[max(i - 1, 0)], prices[min(i, len(prices) - 1)]
        if a < b and points[a] * points[b] < 0:
            negative_below = points[a] < 0
            for _ in range(40):
                m = (a + b) / 2
                a, b = (m, b) if (at(m) < 0) == negative_below else (a, m)
            flip["price"] = (a + b) / 2
    return flips


def nearest_flip(flips: Sequence[Mapping[str, Any]], spot: float) -> float | None:
    return min((item["price"] for item in flips), key=lambda price: (abs(price - spot), price)) if flips else None


def compute_gex_profile(
    symbol: str, spot: float, as_of: datetime, chain: Sequence[OptionQuote], rate: float = 0.0,
    with_flip: bool = True,
) -> GexProfile:
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    _check_spot_rate(spot, rate)
    live: list[tuple[OptionQuote, float]] = []
    skipped = 0
    for quote in chain:
        years = _years(as_of, quote.expiry)
        if years <= 0:
            skipped += 1
            continue
        live.append((quote, years))
    per_strike: dict[float, list[float]] = {}
    for quote, years in live:
        bucket = per_strike.setdefault(quote.strike, [0.0, 0.0])
        side = 0 if quote.is_call else 1
        bucket[side] = _finite(bucket[side] + _quote_gex(quote, spot, years, rate), "strike GEX")
    strikes = tuple(StrikeExposure(k, v[0], v[1]) for k, v in sorted(per_strike.items()))
    # One definition per wall (level register): calls at or above the price, puts at or below.
    calls = [s for s in strikes if s.call_gex > 0 and s.strike >= spot]
    puts = [s for s in strikes if s.put_gex < 0 and s.strike <= spot]
    call_wall = max(calls, key=lambda s: (s.call_gex, -s.strike)).strike if calls else None
    put_wall = min(puts, key=lambda s: (s.put_gex, -s.strike)).strike if puts else None
    return GexProfile(
        symbol=symbol,
        spot=spot,
        as_of=as_of,
        strikes=strikes,
        net_gex=_finite(sum(s.net_gex for s in strikes), "net GEX"),
        call_wall=call_wall,
        put_wall=put_wall,
        gamma_flip=nearest_flip(search_flips(chain, spot, as_of, rate), spot) if with_flip else None,
        skipped_expired=skipped,
        input_hash=chain_input_hash(symbol, spot, as_of, chain, rate),
    )


def load_chain_snapshot(data: dict[str, Any]) -> tuple[str, float, datetime, list[OptionQuote]]:
    """Read a snapshot dict (see tests/fixtures/options_gamma/btc_chain_sample.json)."""
    multiplier = float(data.get("multiplier", 1.0))
    chain = []
    for row in data["chain"]:
        if row["type"] not in ("call", "put"):
            raise ValueError(f"unknown option type: {row['type']!r}")
        chain.append(
            OptionQuote(
                strike=float(row["strike"]),
                expiry=datetime.fromisoformat(row["expiry"]),
                is_call=row["type"] == "call",
                open_interest=float(row["open_interest"]),
                implied_vol=float(row["implied_vol"]),
                multiplier=multiplier,
            )
        )
    spot = float(data["spot"])
    if not math.isfinite(spot):
        raise ValueError("spot must be a finite number")
    return str(data["symbol"]), spot, datetime.fromisoformat(data["as_of"]), chain
