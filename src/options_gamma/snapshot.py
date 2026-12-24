"""Gamma snapshot for TIM's analyses from one Deribit options book summary.

Pure calculation, no network: the caller supplies the rows of Deribit's public
``get_book_summary_by_currency?kind=option`` and the index price (see
``src/dashboard/gamma_data.py`` for the fetch). Output is one JSON-ready dict:

- regime and gamma flip (the spot where estimated dealer gamma changes sign,
  the crossing nearest to the current price),
- call wall / put wall: largest call gamma at or above spot, largest put gamma
  at or below spot (a wall per side, not two walls at the ATM strike),
- open-interest walls, max pain and the expected move of the main expiry
  (the expiry with the most open interest within the next seven days),
- ``levels`` for the chart and the prep, ``analysis_input`` for the orderflow
  scenario input field ``gamma``.

Convention (an assumption, as in gex.py): dealers are long the calls and short
the puts that customers hold. Open interest does not show who is long, so every
value is an estimate. Context only: never a signal, never an order.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from src.options_gamma import levels as level_register
from src.options_gamma.gex import (FLIP_STEPS, FLIP_WINDOW, NEG_TO_POS, SETTLEMENT_WINDOW_SECONDS, FlipSearchIncomplete, OptionQuote, _terms, certified_flips, chain_input_hash,
                                   compute_gex_profile, live_quotes, nearest_flip, search_flips, sign_at)

SOURCE = "DERIBIT_PUBLIC_OPTIONS_BOOK_SUMMARY"
CONVENTION = "Annahme: Händler long Calls, short Puts (Open Interest zeigt nicht, wer long ist)"
STRIKE_WINDOW = 0.35  # strikes within ±35 % of spot (same window as the OpenMarket GEX layout)
MAIN_EXPIRY_DAYS = 7
EXPIRY_HOUR_UTC = 8  # Deribit options settle at 08:00 UTC
_MONTHS = {name: index for index, name in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), start=1)}
OI_DELAY_HOURS = 8  # Deribit reports open interest with an 8-hour delay (API docs, checked 23.12.2026)
# Contract specifications checked on 23.12.2026 against official data: Deribit support "Inverse Options" (1 contract =
# 1 BTC / 1 ETH) and public/get_instruments (all 984 live BTC options: contract_size 1.0, instrument_type "reversed").
# Open interest and volume of options are in base currency (public/get_book_summary_by_currency docs).
# A currency that is not listed here has no known specification: its quotes are left out, never assumed.
VERIFIED_CONTRACTS = {"BTC": {"contract_size": 1.0, "instrument_type": "reversed"},
                      "ETH": {"contract_size": 1.0, "instrument_type": "reversed"}}
_NAME = re.compile(r"^(?P<cur>[A-Z]+)-(?P<day>\d{1,2})(?P<mon>[A-Z]{3})(?P<year>\d{2})-(?P<strike>\d+(?:d\d+)?)-(?P<kind>[CP])$")


def parse_instrument(name: str) -> tuple[str, datetime, float, bool]:
    """``BTC-30OCT26-80000-C`` -> (currency, expiry 08:00 UTC, strike, is_call)."""
    match = _NAME.match(name or "")
    if not match or match["mon"] not in _MONTHS:
        raise ValueError(f"unknown instrument name: {name!r}")
    expiry = datetime(2000 + int(match["year"]), _MONTHS[match["mon"]], int(match["day"]), EXPIRY_HOUR_UTC, tzinfo=timezone.utc)
    return match["cur"], expiry, float(match["strike"].replace("d", ".")), match["kind"] == "C"


def contract_size(name: str, currency: str, specs: Mapping[str, Mapping[str, Any]] | None) -> float | None:
    """Contract size in base currency, or None when unknown.

    With ``specs`` (live ``get_instruments`` rows by instrument name) only those count. Without (replay of stored
    books) the verified table is used. Only inverse ("reversed") options: the exposure formula was checked for them."""
    spec = VERIFIED_CONTRACTS.get(currency) if specs is None else specs.get(name)
    if not spec or spec.get("instrument_type") != "reversed":
        return None
    size = spec.get("contract_size")
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
        return None
    return float(size)


@dataclass(frozen=True, slots=True)
class Position:
    """Observed open interest of one live option, with or without a mark IV."""
    strike: float
    expiry: datetime
    is_call: bool
    open_interest: float  # base currency, as Deribit reports it
    multiplier: float = 1.0


def _number(value: Any) -> Any:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else repr(value)


def _positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


FORWARD_RATIO_LIMITS = (0.5, 2.0)  # an underlying price further from the index than this is not believed


def _read_rows(rows: Sequence[Mapping[str, Any]], currency: str, as_of: datetime,
               specs: Mapping[str, Mapping[str, Any]] | None,
               spot: float | None = None, doubtful: list[datetime] | None = None) -> tuple[list[OptionQuote], list[Position], dict[str, int]]:
    """``spot``: the index the snapshot is built on. With it every quote carries the ratio of its own underlying
    (Deribit ``underlying_price``, the future of its expiry) to that index; a row without a usable underlying price
    is computed on the index itself and counted as ``index_instead_of_forward``.

    ``doubtful`` collects the expiry of every live instrument with open interest that had to be left out although it
    exists (two rows that contradict each other, no contract specification): its position is unknown, not zero."""
    skipped = {"unparsed": 0, "other_currency": 0, "expired": 0, "no_open_interest": 0, "no_iv": 0}
    stated: dict[str, set] = {}
    for row in rows:
        # every field the exposure is computed from: two rows that differ in any of them cannot both be right
        stated.setdefault(str(row.get("instrument_name", "")), set()).add(
            (_number(row.get("open_interest")), _number(row.get("mark_iv")), _number(row.get("underlying_price"))))
    quotes: list[OptionQuote] = []
    positions: list[Position] = []
    seen: set[str] = set()

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for row in rows:
        name = str(row.get("instrument_name", ""))
        try:
            cur, expiry, strike, is_call = parse_instrument(name)
        except ValueError:
            skip("unparsed")
            continue
        if cur != currency:
            skip("other_currency")
            continue
        if expiry <= as_of:
            skip("expired")
            continue
        oi, iv = row.get("open_interest"), row.get("mark_iv")
        if isinstance(oi, bool) or not isinstance(oi, (int, float)) or not math.isfinite(oi):
            skip("open_interest_unreadable")  # not "none": the position of this instrument is unknown
            if doubtful is not None:
                doubtful.append(expiry)
            continue
        if not _positive(oi):
            skip("no_open_interest")
            continue
        if len(stated[name]) > 1:  # two different rows for one instrument: neither can be trusted
            skip("conflicting_duplicate")
            if doubtful is not None and name not in seen:
                doubtful.append(expiry)
            continue
        if name in seen:  # the same instrument twice would count its open interest twice
            skip("duplicate")
            continue
        if contract_size(name, currency, specs) is None:
            skip("no_contract_spec")
            if doubtful is not None:
                doubtful.append(expiry)
            continue
        seen.add(name)
        # Open interest is already in base currency, so the contract size is checked but never multiplied in.
        positions.append(Position(strike, expiry, is_call, float(oi)))
        if not _positive(iv):
            skip("no_iv")
            continue
        ratio = 1.0
        if spot is not None:
            underlying = row.get("underlying_price")
            if _positive(underlying) and FORWARD_RATIO_LIMITS[0] <= underlying / spot <= FORWARD_RATIO_LIMITS[1]:
                ratio = float(underlying) / spot
            else:
                skip("index_instead_of_forward")
        quotes.append(OptionQuote(strike=strike, expiry=expiry, is_call=is_call, open_interest=float(oi),
                                  implied_vol=float(iv) / 100.0, forward_ratio=ratio))
    return quotes, positions, skipped


def quotes_from_book_summary(rows: Sequence[Mapping[str, Any]], currency: str, as_of: datetime,
                             specs: Mapping[str, Mapping[str, Any]] | None = None,
                             spot: float | None = None) -> tuple[list[OptionQuote], dict[str, int]]:
    """Live quotes with open interest and mark IV; the counts say what was left out and why. With ``spot`` (the index)
    every quote carries the ratio of its own underlying to it, as in the snapshot; without, GEX is on the price given."""
    quotes, _, skipped = _read_rows(rows, currency, as_of, specs, spot)
    return quotes, skipped


def max_pain(quotes: Sequence[OptionQuote]) -> float | None:
    """Strike where option holders' payout at expiry is smallest."""
    strikes = sorted({q.strike for q in quotes})
    if not strikes:
        return None

    def payout(price: float) -> float:
        return sum(q.open_interest * (max(price - q.strike, 0.0) if q.is_call else max(q.strike - price, 0.0)) for q in quotes)

    return min(strikes, key=lambda price: (payout(price), price))


def flips_in_window(quotes: Sequence[OptionQuote], spot: float, as_of: datetime, window: float = FLIP_WINDOW,
                    steps: int = FLIP_STEPS) -> list[dict[str, Any]]:
    """Every sign change of model GEX within ±window of ``spot`` (the one search shared with the GEX profile)."""
    return search_flips(quotes, spot, as_of, window=window, steps=steps)


def flip_nearest(quotes: Sequence[OptionQuote], spot: float, as_of: datetime, window: float = FLIP_WINDOW, steps: int = FLIP_STEPS) -> float | None:
    """Price where total estimated GEX changes sign, nearest to ``spot`` within ±window."""
    return nearest_flip(flips_in_window(quotes, spot, as_of, window, steps), spot)


def flip_note(flips: Sequence[Mapping[str, Any]], price: float) -> str:
    """What the shown flip means, from the direction of its own sign change."""
    direction = next(item["direction"] for item in flips if round(item["price"], 2) == price)
    sides = "darunter negativ, darüber positiv" if direction == NEG_TO_POS else "darunter positiv, darüber negativ"
    more = "" if len(flips) == 1 else f", nächste von {len(flips)} Nullstellen"
    return f"Modell-GEX wechselt hier das Vorzeichen: {sides} (bis zur nächsten Nullstelle{more}; Annahme, keine Messung)"


def _expected_move(quotes: Sequence[OptionQuote], spot: float, as_of: datetime, expiry: datetime) -> dict[str, Any] | None:
    same = [q for q in quotes if q.expiry == expiry]
    if not same:
        return None
    atm = min(same, key=lambda q: (abs(q.strike - spot), q.strike, q.is_call))
    years = (expiry - as_of).total_seconds() / (365.0 * 24 * 3600)
    move = spot * atm.implied_vol * math.sqrt(years)
    return {"expiry": expiry.isoformat(), "atm_iv": round(atm.implied_vol, 4), "move": round(move, 2),
            "low": round(spot - move, 2), "high": round(spot + move, 2)}


def _oi_walls(quotes: Sequence[OptionQuote], spot: float, count: int = 3) -> dict[str, list[list[float]]]:
    calls: dict[float, float] = {}
    puts: dict[float, float] = {}
    for q in quotes:
        book = calls if q.is_call else puts
        book[q.strike] = book.get(q.strike, 0.0) + q.open_interest
    top_calls = sorted(((k, v) for k, v in calls.items() if k >= spot), key=lambda item: (-item[1], item[0]))[:count]
    top_puts = sorted(((k, v) for k, v in puts.items() if k <= spot), key=lambda item: (-item[1], -item[0]))[:count]
    return {"calls": [[k, round(v, 1)] for k, v in top_calls], "puts": [[k, round(v, 1)] for k, v in top_puts]}


def _cents(search: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[list[float]]]:
    """Flips and unsettled stretches at cent precision.

    A stretch is widened outwards to whole cents and stretches that then touch are joined, so every true crossing
    still lies inside one. Two flips on the same cent cancel: outside their joined stretch the sign is the same on
    both sides, inside it the sign is unknown (``sign_at`` says so), never taken from the value at one point."""
    stretches: list[list[float]] = []
    for low, high in search["unsettled"]:
        low, high = math.floor(low * 100) / 100, math.ceil(high * 100) / 100
        if stretches and low <= stretches[-1][1]:
            stretches[-1][1] = max(stretches[-1][1], high)
        else:
            stretches.append([low, high])
    flips: list[dict[str, Any]] = []
    for item in search["flips"]:
        price = round(item["price"], 2)
        if flips and flips[-1]["price"] == price:
            flips.pop()
        else:
            flips.append({"price": price, "direction": item["direction"]})
    return flips, stretches


def _summary(quotes: Sequence[OptionQuote], positions: Sequence[Position], spot: float, as_of: datetime,
             strike_window: float | None = None, doubtful: int = 0) -> dict[str, Any]:
    """Figures of one set of options. Net and gross GEX, regime, scenarios, sign changes, open interest and max pain
    are statements about the whole set and are computed from all of it. Only the walls are "the largest strike near
    the price" by their registered definition and look at strikes within ``strike_window`` of spot."""
    def near(items: Sequence[Any]) -> list[Any]:
        # a hair wider than the window: a strike exactly on its edge must not fall out by float rounding
        return list(items) if strike_window is None else [q for q in items if abs(q.strike / spot - 1) <= strike_window + 1e-9]

    profile = compute_gex_profile("X", spot, as_of, quotes, with_flip=False)  # the flips are searched once, below
    walls = compute_gex_profile("X", spot, as_of, near(quotes), with_flip=False)
    gross = sum(abs(s.call_gex) + abs(s.put_gex) for s in profile.strikes)
    limit = timedelta(seconds=SETTLEMENT_WINDOW_SECONDS)
    settling = [q for q in positions if timedelta(0) < q.expiry - as_of <= limit]  # with or without a mark IV
    priced = [q for q in quotes if q.expiry - as_of > limit]
    with_iv = {(q.strike, q.expiry, q.is_call) for q in quotes}
    missing_oi = sum(q.open_interest for q in positions if (q.strike, q.expiry, q.is_call) not in with_iv and q.expiry - as_of > limit)
    # Options without IV are not in the sum, and neither are instruments whose rows contradict each other or have no
    # contract specification (``doubtful``). Their gamma has no upper limit that would hold at every price (near the
    # strike it is unbounded as the volatility falls), so with any of them the sign of the net GEX is unknown: the
    # partial sum is shown as a number, never as a regime or a sign.
    complete = bool(priced) and missing_oi == 0 and doubtful == 0
    flips: list[dict[str, Any]] = []
    unsettled: list[list[float]] = []
    sign_low, searched = None, False
    if complete:
        try:
            search = certified_flips(_terms(live_quotes(quotes, as_of), 0.0), spot, FLIP_WINDOW, FLIP_STEPS)
        except FlipSearchIncomplete:  # unknown, never "no sign change"
            pass
        else:
            (flips, unsettled), sign_low, searched = _cents(search), search["sign_low"], True
    flip = min((item["price"] for item in flips), key=lambda price: (abs(price - spot), price)) if flips else None
    # A gamma wall is "the largest gamma strike near the price". With a position near the price that could not be
    # priced (or rows nobody could place) the largest is not known: no wall is named, the open-interest walls stay.
    unpriced_near = doubtful > 0 or any((q.strike, q.expiry, q.is_call) not in with_iv and q.expiry - as_of > limit for q in near(positions))
    regime = profile.regime if complete else "UNKNOWN_GAMMA"
    if complete and profile.net_gex == 0:
        # the direct sum can fall below what floats carry (far strikes shortly before expiry) while the scaled search
        # still knows the sign: the regime follows the search, and without a certified sign it is unknown, not neutral
        sign = sign_at(spot, flips, None, spot * (1 - FLIP_WINDOW), spot * (1 + FLIP_WINDOW), unsettled, sign_low) if searched else None
        regime = {"POSITIVE": "POSITIVE_GAMMA", "NEGATIVE": "NEGATIVE_GAMMA"}.get(sign, "UNKNOWN_GAMMA")
    top = sorted(walls.strikes, key=lambda s: (-abs(s.net_gex), s.strike))[:8]
    return {
        # Nobody sees the dealers' side. The same open interest gives every net GEX between -gross and +gross,
        # depending on who is long: the standard assumption is one point in that range, not a measurement.
        # With positions that could not be priced every total is only a part: it is named as such, never as the figure.
        "partial_net_gex_usd_per_1pct": round(profile.net_gex, 2) if priced and not complete else None,
        "gross_gex_usd_per_1pct": round(gross, 2) if complete else None,
        "scenarios": None if not complete else {
            "M0_standard": round(profile.net_gex, 2), "M1_all_short": round(-gross, 2), "M2_all_long": round(gross, 2),
            "M3_taker_flow": None, "M4_oi_change_side": None},  # these two need recorded trade flow
        "sign_depends_on_assumption": complete and gross > 0,
        "settling": {"contracts": len(settling), "open_interest": round(sum(q.open_interest for q in settling), 1),
                     "window_minutes": SETTLEMENT_WINDOW_SECONDS // 60},
        "missing_iv": {"open_interest": missing_oi, "doubtful_rows": doubtful, "sign_of_net_gex_certain": complete},
        "contracts": len(quotes),
        "open_interest": round(sum(q.open_interest for q in positions), 1),
        "net_gex_usd_per_1pct": round(profile.net_gex, 2) if complete else None,  # unknown, not zero
        "net_gex_exact": profile.net_gex if complete else None,  # unrounded, so a tiny net keeps the sign its regime has
        "regime": regime,
        "gamma_flip": flip,
        "flips": flips,
        "flip_unsettled": unsettled,
        "flip_sign_low": sign_low,
        # rounded inwards: a cent beyond the searched stretch nothing was certified
        "flip_search": [math.ceil(spot * (1 - FLIP_WINDOW) * 100) / 100, math.floor(spot * (1 + FLIP_WINDOW) * 100) / 100] if searched else None,
        "price_vs_flip": None if flip is None else ("ABOVE_FLIP" if spot > flip else "BELOW_FLIP" if spot < flip else "AT_FLIP"),
        "call_wall": None if unpriced_near else walls.call_wall,
        "put_wall": None if unpriced_near else walls.put_wall,
        "walls_known": not unpriced_near,
        "max_pain": max_pain(positions),
        "oi_walls": _oi_walls(near(positions), spot),
        "top_strikes": [{"strike": s.strike, "net": round(s.net_gex, 2), "call": round(s.call_gex, 2), "put": round(s.put_gex, 2)} for s in top],
    }


GEX_VIEW_WINDOW = 0.20  # strikes within ±20 % of spot go into the chart profile (the chart never shows further out)
PROFILE_COLUMNS = ["strike", "call_gex", "put_gex", "call_oi", "put_oi", "call_volume", "put_volume"]


def _gex_profile(quotes: Sequence[OptionQuote], positions: Sequence[Position], spot: float, as_of: datetime, rows: Sequence[Mapping[str, Any]] = (),
                 currency: str = "BTC", specs: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Per strike (all expiries), three separate quantities for the chart, never mixed:

    modelled gamma exposure (USD per 1 %, put side negative), open interest (base currency, 8 h old) and traded
    24 h option volume (base currency). Volume says nothing about opening or closing positions, so it is not turned
    into an exposure."""
    gex = {x.strike: (x.call_gex, x.put_gex) for x in compute_gex_profile("X", spot, as_of, quotes, with_flip=False).strikes} if quotes else {}
    oi: dict[float, list[float]] = {}
    for q in positions:
        oi.setdefault(q.strike, [0.0, 0.0])[0 if q.is_call else 1] += q.open_interest
    volume: dict[float, list[float]] = {}
    seen: set[str] = set()
    stated: dict[str, set] = {}
    for row in rows:
        stated.setdefault(str(row.get("instrument_name", "")), set()).add(_number(row.get("volume")))
    for row in rows:
        name, traded = str(row.get("instrument_name", "")), row.get("volume")
        if isinstance(traded, bool) or not isinstance(traded, (int, float)) or not math.isfinite(traded) or traded <= 0:
            continue
        try:
            cur, expiry, strike, is_call = parse_instrument(name)
        except ValueError:
            continue
        size = contract_size(name, cur, specs)
        if cur != currency or expiry <= as_of or size is None or name in seen or len(stated[name]) > 1:
            continue
        seen.add(name)
        volume.setdefault(strike, [0.0, 0.0])[0 if is_call else 1] += float(traded)  # Deribit: already base currency
    strikes = sorted(k for k in set(gex) | set(oi) | set(volume) if abs(k / spot - 1) <= GEX_VIEW_WINDOW)
    out = [[k, round(gex.get(k, (0.0, 0.0))[0], 2), round(gex.get(k, (0.0, 0.0))[1], 2),
            *(round(v, 1) for v in oi.get(k, (0.0, 0.0))), *(round(v, 1) for v in volume.get(k, (0.0, 0.0)))]
           for k in strikes]
    return {"columns": PROFILE_COLUMNS, "units": {"gex": "USD je 1 % Preisbewegung", "open_interest": currency, "volume": currency},
            "strikes": out, "has_volume": any(r[5] or r[6] for r in out)}


def _contract_sizes(positions: Sequence[Position], rows: Sequence[Mapping[str, Any]], currency: str,
                    specs: Mapping[str, Mapping[str, Any]] | None) -> dict[str, Any]:
    """The contract sizes actually read for the instruments used; None when they differ."""
    used = {(q.strike, q.expiry, q.is_call) for q in positions}
    sizes = set()
    for row in rows:
        name = str(row.get("instrument_name", ""))
        try:
            cur, expiry, strike, is_call = parse_instrument(name)
        except ValueError:
            continue
        if cur == currency and (strike, expiry, is_call) in used:
            sizes.add(contract_size(name, currency, specs))
    sizes.discard(None)
    size = sizes.pop() if len(sizes) == 1 else None
    return {"contract_size": size, "unit": f"1 contract = {'varying' if size is None else f'{size:g}'} {currency}, inverse option"}


def _perp_basis(index: float, perp: Mapping[str, Any] | None) -> dict[str, Any]:
    price = (perp or {}).get("price")
    if not _positive(price):
        return {"status": "UNKNOWN", "index": index, "note": "kein frischer Perp-Preis zum Zeitpunkt des Abrufs"}
    return {"status": "OK", "index": index, "perp": float(price), "basis_usd": round(price - index, 2),
            "basis_pct": round((price / index - 1) * 100, 4), "perp_as_of": perp.get("as_of"), "source": perp.get("source"),
            # the perpetual's price is the mid of the last book scan and can be up to two minutes older than the index
            "note": "Perp-Preis bis zu 2 Minuten älter als der Index: Abstand in schnellen Märkten ungenau"}


def build_gamma_snapshot(rows: Sequence[Mapping[str, Any]], spot: float, as_of: datetime, currency: str = "BTC",
                         strike_window: float = STRIKE_WINDOW,
                         specs: Mapping[str, Mapping[str, Any]] | None = None,
                         perp: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Everything TIM's analyses read about options gamma, from one book summary.

    ``perp``: price, time and source of the perpetual the chart shows, if a fresh one is known. Every level here is a
    price of the Deribit index; the snapshot states how far the perpetual stood from it."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    if not isinstance(spot, (int, float)) or not math.isfinite(spot) or spot <= 0:
        raise ValueError("spot must be a positive number")
    doubtful: list[datetime] = []
    quotes, all_positions, skipped = _read_rows(rows, currency, as_of, specs, spot, doubtful)
    inside = [q for q in quotes if abs(q.strike / spot - 1) <= strike_window]
    positions = [q for q in all_positions if abs(q.strike / spot - 1) <= strike_window]
    skipped["outside_strike_window"] = len(quotes) - len(inside)
    if not all_positions:  # the window only limits walls and profile; it never decides whether there is a snapshot
        raise ValueError("no live option with open interest")
    # Statements about the chain (main expiry, its share, max pain, net GEX, sign changes) use every live option.
    # The window only says which strikes the walls and the chart profile look at.
    total_oi = sum(q.open_interest for q in all_positions)
    by_expiry: dict[datetime, float] = {}
    for q in all_positions:
        by_expiry[q.expiry] = by_expiry.get(q.expiry, 0.0) + q.open_interest
    soon = {expiry: oi for expiry, oi in by_expiry.items() if expiry - as_of <= timedelta(days=MAIN_EXPIRY_DAYS)}
    main_expiry = max(soon, key=lambda expiry: (soon[expiry], -expiry.timestamp())) if soon else min(by_expiry)
    main_quotes = [q for q in quotes if q.expiry == main_expiry]
    main_positions = [q for q in all_positions if q.expiry == main_expiry]
    overall = _summary(quotes, all_positions, spot, as_of, strike_window, len(doubtful))
    overall["max_pain_mixed"] = overall.pop("max_pain")
    main = _summary(main_quotes, main_positions, spot, as_of, strike_window, sum(1 for expiry in doubtful if expiry == main_expiry))
    main["expiry"] = main_expiry.isoformat()
    main["share_of_open_interest"] = round(by_expiry[main_expiry] / total_oi, 4)
    move = _expected_move(quotes, spot, as_of, main_expiry)

    levels: list[dict[str, Any]] = []

    def level(key: str, name: str, price: float | None, note: str) -> None:
        if price is not None:
            levels.append({"key": key, "name": name, "price": float(price), "note": note})

    level("flip", "Gamma Flip", overall["gamma_flip"],
          "" if overall["gamma_flip"] is None else flip_note(overall["flips"], overall["gamma_flip"]))
    level("call_wall", "Call Gamma Wall", overall["call_wall"], "größtes Call-Gamma über dem Preis, wandert mit dem Preis")
    level("put_wall", "Put Gamma Wall", overall["put_wall"], "größtes Put-Gamma unter dem Preis, wandert mit dem Preis")
    expiry_label = main_expiry.strftime("%d.%m.")
    level("max_pain", f"Max Pain {expiry_label}", main["max_pain"], f"Hauptverfall {expiry_label} ({main['share_of_open_interest'] * 100:.0f} % des OI)")
    if move is not None:
        level("em_high", f"EM hoch {expiry_label}", move["high"], f"erwartete Bewegung bis Verfall, ATM-IV {move['atm_iv'] * 100:.1f} %")
        level("em_low", f"EM tief {expiry_label}", move["low"], f"erwartete Bewegung bis Verfall, ATM-IV {move['atm_iv'] * 100:.1f} %")

    # Open-interest walls: the strike with the most open contracts per side. They change far less often than the
    # gamma walls, which sit near the price by construction (gamma peaks at the money).
    for key, kind, side, where in (("oi_call", "Call", "calls", "über"), ("oi_put", "Put", "puts", "unter")):
        top = overall["oi_walls"][side]
        if top:
            level(key, f"{kind}-OI-Wand", top[0][0], f"größter offener {kind}-Bestand {where} dem Preis ({top[0][1]:.0f} {currency})")

    for item in levels:
        scope = "ALL_EXPIRIES" if item["key"] in ("flip", "call_wall", "put_wall", "oi_call", "oi_put") else main_expiry.isoformat()
        item.update(level_register.describe(item["key"], as_of.isoformat(), scope, SOURCE, strike_window))
        if item["key"] == "flip":
            item["direction"] = next(f["direction"] for f in overall["flips"] if f["price"] == item["price"])

    basis = _perp_basis(spot, perp)
    input_hash = chain_input_hash(currency, spot, as_of, quotes, 0.0)
    unpriced = sorted([q.strike, q.expiry.isoformat(), q.is_call, q.open_interest] for q in all_positions if (q.strike, q.expiry, q.is_call) not in
                      {(x.strike, x.expiry, x.is_call) for x in quotes})
    if unpriced or doubtful:  # what the result depends on besides the priced quotes; hashes of complete chains stay as they were
        input_hash = hashlib.sha256(json.dumps([input_hash, unpriced, sorted(e.isoformat() for e in doubtful)]).encode()).hexdigest()
    analysis_input = {
        "as_of": as_of.isoformat(), "source": SOURCE, "spot": spot,
        "gamma_flip": overall["gamma_flip"], "call_wall": overall["call_wall"], "put_wall": overall["put_wall"],
        "gamma_flips": overall["flips"], "flip_unsettled": overall["flip_unsettled"], "flip_sign_low": overall["flip_sign_low"],
        "flip_search_low": (overall["flip_search"] or [None, None])[0], "flip_search_high": (overall["flip_search"] or [None, None])[1],
        "assumption": level_register.ASSUMPTION,
        # an uncertain partial sum is not passed on as the net GEX: a reader would turn it into a regime again
        # a sum that underflowed to exactly zero is not "neutral": its amount is unknown (the regime is from the search)
        "net_gex": overall["net_gex_exact"] or None, "net_gex_partial": overall["partial_net_gex_usd_per_1pct"],
        "perp_ratio": basis["perp"] / spot if basis["status"] == "OK" else None,  # perpetual / index at this moment
        "max_pain": main["max_pain"],
        "expected_move_low": None if move is None else move["low"], "expected_move_high": None if move is None else move["high"],
        "main_expiry": main_expiry.isoformat(),
    }
    return {
        "source": SOURCE,
        "currency": currency,
        "spot": spot,
        "as_of": as_of.isoformat(),
        "convention": CONVENTION,
        "open_interest_delay_hours": OI_DELAY_HOURS,
        "contract_spec": {"source": "public/get_instruments" if specs is not None else "VERIFIED_CONTRACTS (23.12.2026)",
                          **_contract_sizes(positions, rows, currency, specs)},
        "strike_window": strike_window,
        "perp_basis": basis,
        "mode": "OBSERVE",
        "skipped": skipped,
        "all_expiries": overall,
        "main_expiry": main,
        "expected_move": move,
        "levels": levels,
        "gex_profile": _gex_profile(inside, positions, spot, as_of, rows, currency, specs),
        "analysis_input": analysis_input,
        "input_hash": input_hash,
    }
