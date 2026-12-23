"""Gamma exposure (GEX) per strike from one options-chain snapshot.

Convention (an assumption, not a fact about real positioning): dealers are
long the calls and short the puts that customers hold. Call GEX counts
positive, put GEX negative. Open interest does not reveal who is long or
short, so every number here is an estimate.

Unit: USD change of dealer delta per 1 % move of the underlying,
GEX = gamma * open_interest * multiplier * underlying**2 * 0.01.

The underlying of one option is the price its exchange prices that expiry on (``spot * forward_ratio``; Deribit:
``underlying_price``, the future of the expiry). With ratio 1 it is the spot or index itself.

Options inside the settlement window are left out of GEX: Deribit's delivery price is the time-weighted average of
the index over the last 30 minutes (07:30 to 08:00 UTC), so their value no longer follows the last price the way
the Black-Scholes gamma assumes, and that gamma would grow without bound in the last seconds.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Sequence

from src.options_gamma.greeks import bs_gamma

SECONDS_PER_YEAR = 365.0 * 24 * 3600
FLIP_WINDOW = 0.15  # the flip is searched within ±15 % of spot
FLIP_STEPS = 300
SETTLEMENT_WINDOW_SECONDS = 30 * 60  # Deribit: delivery price = average of the index over the last 30 minutes


@dataclass(frozen=True, slots=True)
class OptionQuote:
    strike: float
    expiry: datetime
    is_call: bool
    open_interest: float
    implied_vol: float
    multiplier: float = 1.0
    forward_ratio: float = 1.0  # underlying of this expiry / spot at the time of the snapshot

    def __post_init__(self) -> None:
        if self.expiry.tzinfo is None:
            raise ValueError("expiry must be timezone-aware")
        # NaN passes every comparison below; NaN and +/-inf must never reach gamma, GEX or flip (P21-1-06).
        if not all(math.isfinite(value) for value in (self.strike, self.open_interest, self.implied_vol, self.multiplier, self.forward_ratio)):
            raise ValueError("strike, open_interest, implied_vol, multiplier and forward_ratio must be finite")
        if self.open_interest < 0:
            raise ValueError("open interest must not be negative")
        if self.strike <= 0 or self.implied_vol <= 0 or self.multiplier <= 0 or self.forward_ratio <= 0:
            raise ValueError("strike, implied_vol, multiplier and forward_ratio must be positive")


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
    rows = sorted(  # the ratio is listed only where it differs from 1, so hashes of spot-based chains stay as they were
        [q.strike, q.expiry.isoformat(), q.is_call, q.open_interest, q.implied_vol, q.multiplier]
        + ([q.forward_ratio] if q.forward_ratio != 1.0 else []) for q in chain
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


def live_quotes(chain: Sequence[OptionQuote], as_of: datetime) -> list[tuple[OptionQuote, float]]:
    """Quotes that still follow the price, each with its years to expiry: neither expired nor being settled."""
    limit = SETTLEMENT_WINDOW_SECONDS / SECONDS_PER_YEAR
    return [(q, years) for q, years in ((q, _years(as_of, q.expiry)) for q in chain) if years > limit]


def _quote_gex(quote: OptionQuote, spot: float, years: float, rate: float) -> float:
    underlying = spot * quote.forward_ratio
    gamma = bs_gamma(underlying, quote.strike, years, quote.implied_vol, rate)
    value = _finite(gamma * quote.open_interest * quote.multiplier * underlying * underlying * 0.01, "quote GEX")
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
    """Total estimated GEX if spot traded at ``price``; expired quotes and those being settled are left out."""
    if not (math.isfinite(price) and math.isfinite(rate)):  # sign of price unchanged (grids may reach 0)
        raise ValueError("price and rate must be finite numbers")
    return _total_gex(live_quotes(chain, as_of), price, rate)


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


FLIP_RESOLUTION = 1e-7  # a crossing is pinned down to this fraction of spot (one cent at 100,000)
FLIP_BUDGET = 10_000    # points one search may evaluate (a real chain minutes before an expiry needs about 2,500)
NEGLIGIBLE_GEX = 1e-9   # USD per 1 %: below this the curve is zero for every purpose
_SQRT_2PI = math.sqrt(2.0 * math.pi)


class FlipSearchIncomplete(ValueError):
    """The search ran out of its budget before every stretch of the window was settled: the sign is unknown."""


def _terms(live: Sequence[tuple[OptionQuote, float]], rate: float) -> list[tuple[float, float, float, float]]:
    """Per quote (ln strike, width, shift, amount) so that GEX(S) = S * sum(amount * exp(-d*d/2)),
    d = (ln S - ln strike) / width + shift. The same formula as ``_quote_gex``, written out for speed."""
    out = []
    for q, years in live:
        width = q.implied_vol * math.sqrt(years)
        amount = q.open_interest * q.multiplier * 0.01 / (width * _SQRT_2PI)
        if amount:
            amount *= q.forward_ratio  # GEX(S) = S * ratio * ...: the underlying of the quote is S * ratio
            out.append((math.log(q.strike / q.forward_ratio), width, (rate + 0.5 * q.implied_vol * q.implied_vol) * years / width,
                        amount if q.is_call else -amount))
    return out


def _value(terms: Sequence[tuple[float, float, float, float]], price: float) -> float:
    log_price, total = math.log(price), 0.0
    for log_strike, width, shift, amount in terms:
        d = (log_price - log_strike) / width + shift
        total += amount * math.exp(-0.5 * d * d)
    return _finite(total * price, "total GEX")


def _slope_bound(terms: Sequence[tuple[float, float, float, float]], low: float, high: float) -> float:
    """Upper bound of |dGEX/dS| on [low, high]. One term has the slope amount * exp(-d*d/2) * (1 - d / width) and d
    rises with the price, so both factors are bounded from the two ends of the stretch."""
    log_low, log_high, total = math.log(low), math.log(high), 0.0
    for log_strike, width, shift, amount in terms:
        d_low, d_high = (log_low - log_strike) / width + shift, (log_high - log_strike) / width + shift
        nearest = 0.0 if d_low <= 0.0 <= d_high else min(abs(d_low), abs(d_high))
        total += abs(amount) * math.exp(-0.5 * nearest * nearest) * max(abs(1.0 - d_low / width), abs(1.0 - d_high / width))
    return total


def search_flips(chain: Sequence[OptionQuote], spot: float, as_of: datetime, rate: float = 0.0,
                 window: float = FLIP_WINDOW, steps: int = FLIP_STEPS) -> list[dict[str, Any]]:
    """Every sign change of model GEX within ±window of ``spot``, lowest price first, each with its direction.

    Not a sampling guess: a stretch between two points is left alone only when the curve provably cannot reach zero
    there (both ends on one side and further from zero than the steepest possible slope could cover) or when it is
    narrower than ``FLIP_RESOLUTION``. Every other stretch is halved. Raises ``FlipSearchIncomplete`` when that takes
    more than ``FLIP_BUDGET`` evaluations; the caller then reports the sign as unknown."""
    return flips_of_terms(_terms(live_quotes(chain, as_of), rate), spot, window, steps)


def flips_of_terms(terms: Sequence[tuple[float, float, float, float]], spot: float, window: float = FLIP_WINDOW,
                   steps: int = FLIP_STEPS) -> list[dict[str, Any]]:
    """The certified search itself, for any signed set of terms (see ``_terms``)."""
    if not terms:
        return []
    low, high = spot * (1 - window), spot * (1 + window)
    resolution = spot * FLIP_RESOLUTION
    prices = [low + (high - low) * i / steps for i in range(steps)] + [high]
    points = {price: _value(terms, price) for price in prices}
    spent = len(points)
    open_stretches = list(zip(prices, prices[1:]))
    while open_stretches:
        a, b = open_stretches.pop()
        fa, fb = points[a], points[b]
        if b - a <= resolution:
            continue
        reach = _slope_bound(terms, a, b) * (b - a)
        if (fa > 0) == (fb > 0) and fa != 0 and fb != 0 and abs(fa) + abs(fb) > reach:
            continue  # the curve cannot get to zero between a and b
        if max(abs(fa), abs(fb)) + reach / 2 < NEGLIGIBLE_GEX:
            continue
        spent += 1
        if spent > FLIP_BUDGET:
            raise FlipSearchIncomplete("flip search not settled within its budget")
        middle = (a + b) / 2
        points[middle] = _value(terms, middle)
        open_stretches += [(a, middle), (middle, b)]
    ordered = sorted(points)
    return zero_crossings(ordered, [points[price] for price in ordered])


def _flip_or_none(chain: Sequence[OptionQuote], spot: float, as_of: datetime, rate: float) -> float | None:
    try:
        return nearest_flip(search_flips(chain, spot, as_of, rate), spot)
    except FlipSearchIncomplete:
        return None


def nearest_flip(flips: Sequence[Mapping[str, Any]], spot: float) -> float | None:
    return min((item["price"] for item in flips), key=lambda price: (abs(price - spot), price)) if flips else None


def compute_gex_profile(
    symbol: str, spot: float, as_of: datetime, chain: Sequence[OptionQuote], rate: float = 0.0,
    with_flip: bool = True,
) -> GexProfile:
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    _check_spot_rate(spot, rate)
    live = live_quotes(chain, as_of)
    skipped = sum(1 for quote in chain if quote.expiry <= as_of)  # quotes being settled are neither expired nor live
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
        gamma_flip=_flip_or_none(chain, spot, as_of, rate) if with_flip else None,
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
