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
            low: float | None, high: float | None, unsettled: Sequence[Sequence[float]] = (),
            sign_low: str | None = None) -> str | None:
    """Sign of model GEX at ``price``: "POSITIVE", "NEGATIVE" or None (unknown).

    Read from the crossing next to the price and its direction, never from "above or below the flip". Outside the
    searched window nothing is known, and neither inside an ``unsettled`` stretch (a piece narrower than the search
    resolution in which the curve touches or crosses zero). Without a crossing the sign is the one the search found
    at the low end of the window (``sign_low``); snapshots from before that field fall back to the net GEX at spot."""
    if low is None or high is None or not low <= price <= high:
        return None
    if any(float(a) <= price <= float(b) for a, b in unsettled):
        return None
    ordered = sorted(flips, key=lambda item: float(item["price"]))
    if not ordered:
        if sign_low in ("POSITIVE", "NEGATIVE"):
            return sign_low
        return None if not net_gex else "POSITIVE" if net_gex > 0 else "NEGATIVE"
    below = [item for item in ordered if float(item["price"]) < price]
    if any(float(item["price"]) == price for item in ordered):
        return None
    if below:
        return "POSITIVE" if below[-1]["direction"] == NEG_TO_POS else "NEGATIVE"
    return "NEGATIVE" if ordered[0]["direction"] == NEG_TO_POS else "POSITIVE"


FLIP_RESOLUTION = 1e-7  # a crossing is pinned down to this fraction of spot (one cent at 100,000)
FLIP_BUDGET = 10_000    # points one search may evaluate (a real chain minutes before an expiry needs about 2,500)
ROUNDING = 1e-11        # a sum smaller than this share of its absolute terms is rounding noise, read as zero
_LOG_ERROR = 1e-14      # absolute float error of a difference of two logarithms of prices (about 4.4e-16 * 12, rounded up)
_SQRT_2PI = math.sqrt(2.0 * math.pi)


class FlipSearchIncomplete(ValueError):
    """The search ran out of its budget before every stretch of the window was settled: the sign is unknown."""


def _terms(live: Sequence[tuple[OptionQuote, float]], rate: float) -> list[tuple[float, float, float, float]]:
    """Per quote (ln strike, width, shift, amount) so that GEX(S) = S * sum(amount * exp(-d*d/2)),
    d = (ln S - ln strike) / width + shift. The same formula as ``_quote_gex``, written out for speed."""
    out = []
    for q, years in live:
        width = q.implied_vol * math.sqrt(years)
        if not q.open_interest or not q.multiplier:
            continue
        # GEX(S) = S * ratio * ...: the underlying of the quote is S * ratio. Divided first, so a tiny open interest
        # with a tiny width does not vanish on the way.
        amount = q.open_interest / width * (q.multiplier * 0.01 / _SQRT_2PI) * q.forward_ratio
        # every factor and the product well inside the normal float range: a subnormal factor or intermediate value
        # is rounded with a large relative error, and no later bound would know about it
        # The same for the volatility: far below anything quoted the float error of the logarithms is as large as the
        # width, above 10,000 % the weights round to one value. Such a quote makes the sign unknown.
        sound = (all(1e-200 < abs(x) < 1e200 for x in (q.open_interest, q.multiplier, q.forward_ratio, width, amount))
                 and 1e-9 <= q.implied_vol <= 100.0)
        if not sound or amount == 0 or not math.isfinite(amount) or width < 1e-300:
            raise FlipSearchIncomplete("a quote is outside what floats can carry: the sign cannot be certified")
        out.append((math.log(q.strike / q.forward_ratio), width, (rate + 0.5 * q.implied_vol * q.implied_vol) * years / width,
                    amount if q.is_call else -amount))
    return out


def _scaled(terms: Sequence[tuple[float, float, float, float]], price: float) -> tuple[float, float]:
    """GEX at ``price`` as (mantissa, exponent): GEX = price * mantissa * exp(exponent).

    The largest term (weight included) is taken out as ``exp(exponent)``, so neither far from every strike nor with
    extreme weights the value underflows to a false zero. A mantissa within rounding noise of zero is returned as exactly 0.0 (sign unknown at this point)."""
    log_price = math.log(price)
    ds = [(log_price - log_strike) / width + shift for log_strike, width, shift, _ in terms]
    # the size of a term is exp(ln|amount| - d*d/2): the weight is part of the exponent, so neither a huge weight nor a
    # tiny bell can vanish or overflow on its own before the two are put together
    sizes = [math.log(abs(amount)) - 0.5 * d * d for (_, _, _, amount), d in zip(terms, ds)]
    top = max(sizes)
    total = gross = noise = 0.0
    for (_, width, _, amount), d, size in zip(terms, ds, sizes):
        part = math.exp(size - top)
        total += part if amount > 0 else -part
        gross += part
        # d carries the float error of the two logarithms divided by the width; with a very small width that is no
        # longer nothing. The term may be wrong by this factor (first order, doubled to be on the safe side).
        slack = _LOG_ERROR / width
        noise += part * min(1.0, 2.0 * (abs(d) * slack + slack * slack))
    if not math.isfinite(total):
        raise ValueError("total GEX is not finite")
    # the mantissa is returned smaller by its own error bound: what is left is certainly there, with this sign
    error = ROUNDING * gross + noise
    return (0.0 if abs(total) <= error else total - math.copysign(error, total)), top


def _certified(terms: Sequence[tuple[float, float, float, float]], a: float, b: float,
               fa: tuple[float, float], fb: tuple[float, float]) -> bool:
    """True when the curve provably keeps one sign on [a, b]. Two independent proofs, either is enough:

    * slope: both ends on one side of zero and further from it than the steepest possible slope can cover. One term
      has the slope amount * exp(-d*d/2) * (1 - d / width) and d rises with the price, so both factors are bounded
      from the two ends of the stretch;
    * dominance: the smallest the terms of one sign can be on the stretch exceeds the largest the others can be.

    Everything is compared on the scale of the largest term of the stretch, so tiny values far from every strike are
    judged like any other (no cut-off below which the curve is simply called zero)."""
    if fa[0] == 0 or fb[0] == 0 or (fa[0] > 0) != (fb[0] > 0):
        return False
    log_low, log_high = math.log(a), math.log(b)
    rows = []
    for log_strike, width, shift, amount in terms:
        slack = _LOG_ERROR / width  # float error of d: the stretch is taken that much wider, so the bounds still hold
        d_low, d_high = (log_low - log_strike) / width + shift - slack, (log_high - log_strike) / width + shift + slack
        nearest = 0.0 if d_low <= 0.0 <= d_high else min(abs(d_low), abs(d_high))
        weight = math.log(abs(amount))
        rows.append((amount, weight - 0.5 * nearest * nearest, weight - 0.5 * max(d_low * d_low, d_high * d_high),
                     max(abs(1.0 - d_low / width), abs(1.0 - d_high / width))))
    top = max(row[1] for row in rows)
    reach = sum(math.exp(most - top) * steep for _, most, _, steep in rows) * (b - a)
    ends = a * abs(fa[0]) * math.exp(fa[1] - top) + b * abs(fb[0]) * math.exp(fb[1] - top)
    if ends > reach * (1.0 + 1e-9):
        return True
    positive = fa[0] > 0
    least = sum(math.exp(fewest - top) for amount, _, fewest, _ in rows if (amount > 0) == positive)
    most = sum(math.exp(most - top) for amount, most, _, _ in rows if (amount > 0) != positive)
    return least > most * (1.0 + 1e-9)


def search_flips(chain: Sequence[OptionQuote], spot: float, as_of: datetime, rate: float = 0.0,
                 window: float = FLIP_WINDOW, steps: int = FLIP_STEPS) -> list[dict[str, Any]]:
    """Every sign change of model GEX within ±window of ``spot``, lowest price first, each with its direction.

    Not a sampling guess: a stretch between two points is left alone only when the curve provably keeps its sign
    there (``_certified``) or when it is narrower than ``FLIP_RESOLUTION``; the latter stretches are the unsettled
    ones ``certified_flips`` names. Every other stretch is halved. Raises ``FlipSearchIncomplete`` when that takes
    more than ``FLIP_BUDGET`` evaluations; the caller then reports the sign as unknown."""
    return flips_of_terms(_terms(live_quotes(chain, as_of), rate), spot, window, steps)


def flips_of_terms(terms: Sequence[tuple[float, float, float, float]], spot: float, window: float = FLIP_WINDOW,
                   steps: int = FLIP_STEPS) -> list[dict[str, Any]]:
    """The sign changes of the certified search for any signed set of terms (see ``_terms``)."""
    return certified_flips(terms, spot, window, steps)["flips"]


def certified_flips(terms: Sequence[tuple[float, float, float, float]], spot: float, window: float = FLIP_WINDOW,
                    steps: int = FLIP_STEPS) -> dict[str, Any]:
    """The certified search itself: ``flips`` (price, direction), ``unsettled`` ([low, high] stretches no wider than
    the resolution in which the curve touches or crosses zero; the sign inside them is unknown, outside them it is
    proven) and ``sign_low``, the sign at the low end of the window ("POSITIVE", "NEGATIVE" or None)."""
    if not terms:
        return {"flips": [], "unsettled": [], "sign_low": None}
    low, high = spot * (1 - window), spot * (1 + window)
    resolution = spot * FLIP_RESOLUTION
    prices = [low + (high - low) * i / steps for i in range(steps)] + [high]
    points = {price: _scaled(terms, price) for price in prices}
    spent = len(points)
    open_stretches = list(zip(prices, prices[1:]))
    unsettled: list[tuple[float, float]] = []
    while open_stretches:
        a, b = open_stretches.pop()
        if _certified(terms, a, b, points[a], points[b]):
            continue
        if b - a <= resolution:
            unsettled.append((a, b))
            continue
        spent += 1
        if spent > FLIP_BUDGET:
            raise FlipSearchIncomplete("flip search not settled within its budget")
        middle = (a + b) / 2
        points[middle] = _scaled(terms, middle)
        open_stretches += [(a, middle), (middle, b)]
    flips: list[dict[str, Any]] = []
    last: tuple[float, float, float] | None = None  # last point whose sign is known: price, mantissa, exponent
    sign_low = None
    for price in sorted(points):
        mantissa, exponent = points[price]
        if mantissa == 0:
            continue
        if last is None:
            sign_low = "POSITIVE" if mantissa > 0 else "NEGATIVE"
        elif (last[1] > 0) != (mantissa > 0):
            top = max(last[2], exponent)
            before, here = last[0] * last[1] * math.exp(last[2] - top), price * mantissa * math.exp(exponent - top)
            flips.append({"price": last[0] + (price - last[0]) * (-before) / (here - before),
                          "direction": NEG_TO_POS if mantissa > 0 else POS_TO_NEG})
        last = (price, mantissa, exponent)
    merged: list[list[float]] = []
    for a, b in sorted(unsettled):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return {"flips": flips, "unsettled": merged, "sign_low": sign_low}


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
                forward_ratio=float(row.get("forward_ratio", 1.0)),  # underlying of the expiry / spot, when stored
            )
        )
    spot = float(data["spot"])
    if not math.isfinite(spot):
        raise ValueError("spot must be a finite number")
    return str(data["symbol"]), spot, datetime.fromisoformat(data["as_of"]), chain
