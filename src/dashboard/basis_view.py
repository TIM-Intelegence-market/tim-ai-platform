"""The hourly BTC picture (``research_lab.kontext.basis``) for the pages and the morning card.

Uzi 26.12.2026 ("basis seiten"): Market read, the Bitcoin page and the morning picture show the same summary of all
recorded data. This module only words the stored row: five questions, one line each, every number in a fold below.
It computes nothing new, takes no side and has no influence on the lean of the market read.

    python -m src.dashboard.basis_view [en|de]     one line for the morning card; empty while there is no fresh row
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Mapping
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
OLD_AFTER_S = 2 * 3600    # a row is written ten minutes after every full hour, so two hours mean one is missing
GONE_AFTER_S = 24 * 3600  # an older picture is not shown at all
WORDS = {"sehr niedrig": ("sehr niedrig", "very low"), "niedrig": ("niedrig", "low"), "normal": ("normal", "normal"),
         "hoch": ("hoch", "high"), "sehr hoch": ("sehr hoch", "very high")}
MOVE = {"sehr niedrig": ("sehr ruhig", "very calm"), "niedrig": ("ruhig", "calm"), "normal": ("normal", "normal"),
        "hoch": ("lebhaft", "lively"), "sehr hoch": ("sehr stark", "very strong")}
QUESTIONS = {"bewegung": ("Wie stark bewegt es sich?", "How much does it move?"), "umsatz": ("Wie viel wird gehandelt?", "How much is traded?"),
             "druck": ("Wer drückt?", "Who is pressing?"), "positionen": ("Wer sitzt drin?", "Who is positioned?"),
             "hindernisse": ("Wo sind Hindernisse?", "Where are obstacles?")}
# key -> German name, English name, how the number is written
NUMBERS = {
    "schwankung_24h": ("Schwankung 24 h", "Volatility 24h", "pct"), "spanne_24h": ("Spanne 24 h", "Range 24h", "pct"),
    "dvol": ("Erwartete Schwankung im Jahr (Optionen)", "Expected yearly volatility (options)", "pct"),
    "spot_24h": ("Umsatz Spot 24 h", "Spot volume 24h", "usd"), "perp_24h": ("Umsatz Perp 24 h", "Perp volume 24h", "usd"),
    "optionen_24h": ("Umsatz Optionen 24 h", "Options premium 24h", "usd"),
    "spot_delta_24h": ("Käufer minus Verkäufer, Spot 24 h", "Buyers minus sellers, spot 24h", "signed"),
    "perp_delta_24h": ("Käufer minus Verkäufer, Perp 24 h", "Buyers minus sellers, perp 24h", "signed"),
    "optionen_delta_24h": ("Options-Wetten auf hoch minus runter 24 h", "Options bets on up minus down 24h", "signed"),
    "coinbase_aufschlag": ("Aufschlag auf Coinbase", "Coinbase premium", "spct"),
    "oi_binance": ("Offene Positionen Binance", "Open interest Binance", "btc"), "oi_binance_24h": ("Änderung Binance 24 h", "Change Binance 24h", "spct"),
    "oi_bybit": ("Offene Positionen Bybit", "Open interest Bybit", "btc"), "oi_bybit_24h": ("Änderung Bybit 24 h", "Change Bybit 24h", "spct"),
    "funding": ("Funding je 8 h", "Funding per 8h", "fpct"),
    "liq_long_24h": ("Liquidierte Longs 24 h (mindestens)", "Longs liquidated 24h (at least)", "usd"),
    "liq_short_24h": ("Liquidierte Shorts 24 h (mindestens)", "Shorts liquidated 24h (at least)", "usd"),
    "mauer_oben": ("Nächste Verkaufsmauer", "Nearest sell wall", "wall"), "mauer_unten": ("Nächste Kaufmauer", "Nearest buy wall", "wall"),
    "volumen_profil": ("Meistgehandelte Spanne 24 h", "Most traded range 24h", "profile"),
    "tiefe_kauf": ("Kauforders bis 1 % darunter (mindestens)", "Buy orders within 1% below (at least)", "usd"),
    "tiefe_verkauf": ("Verkaufsorders bis 1 % darüber (mindestens)", "Sell orders within 1% above (at least)", "usd"),
    "tiefe_ueberhang": ("Kauf- minus Verkaufsorders", "Buy minus sell orders", "signed"),
    "gamma": ("Gamma-Wände unten / oben (Optionen)", "Gamma walls below / above (options)", "gamma"),
}


def folder() -> Path:
    return Path(os.environ.get("TIM_KONTEXT_DIR", "~/Documents/TIM/marktdaten/kontext")).expanduser() / "basis"


def load(directory: Path | None = None, now: float | None = None) -> dict[str, Any] | None:
    """The newest complete row up to ``now``; None when there is none or it is older than a day."""
    now = time.time() if now is None else now
    try:
        files = sorted((directory or folder()).glob("????-??-??.jsonl"))[-2:]
        lines = [line for path in files for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, UnicodeDecodeError):
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
            hour = datetime.fromisoformat(row["stunde"]).timestamp()
            if all(isinstance(row["fragen"][q], dict) for q in QUESTIONS) and hour <= now:
                return {**row, "hour": hour} if now - hour <= GONE_AFTER_S else None
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _figure(value: float, digits: int, de: bool, sign: bool = False) -> str:
    text = f"{value:{'+' if sign else ''},.{digits}f}"
    return (text.translate(str.maketrans(",.", ".,")) if de else text).replace("-", "−")


def _usd(value: float, de: bool, sign: bool = False) -> str:
    for size, unit in ((1e9, ("Mrd. $", "bn")), (1e6, ("Mio. $", "m")), (1e3, ("Tsd. $", "k"))):
        if abs(value) >= (1e5 if size == 1e6 else size) or size == 1e3:
            number = _figure(value / size, 2 if size == 1e9 else 1 if size == 1e6 and abs(value) < 1e7 else 0, de, sign)
            return f"{number} {unit[0]}" if de else f"{number.replace('−', '−$').replace('+', '+$') if sign else '$' + number}{unit[1]}"
    raise AssertionError("unreachable")


def value(key: str, item: Mapping[str, Any] | None, de: bool) -> str | None:
    """One number as the page writes it; None when the row has none."""
    if not item:
        return None
    if item.get("keine"):
        return "keine, die 30 Minuten steht" if de else "none standing for 30 minutes"
    number, kind = item.get("wert"), NUMBERS[key][2]
    if not isinstance(number, (int, float)):
        return None
    pct = " %" if de else "%"
    if kind == "wall":
        return f"{_figure(item['von'], 0, de)}–{_figure(item['bis'], 0, de)} ({_usd(number, de)})"
    if kind == "profile":
        return f"{_figure(item['unten'], 0, de)}–{_figure(item['oben'], 0, de)}"
    if kind == "gamma":
        ends = [_figure(x, 0, de) if isinstance(x, (int, float)) else "–" for x in (item.get("zone_unten"), item.get("zone_oben"))]
        return " / ".join(ends)
    if kind in ("usd", "signed"):
        return _usd(number, de, kind == "signed")
    if kind == "btc":
        return f"{_figure(number, 0, de)} BTC"
    return _figure(number, {"pct": 1, "spct": 2, "fpct": 4}[kind], de, kind != "pct") + pct


def _summary(row: Mapping[str, Any], de: bool) -> dict[str, tuple[str, str]]:
    """Question -> (short answer, the numbers behind it). Words come from the stored ranks only."""
    n = 0 if de else 1
    q = row["fragen"]
    none, unranked = ("fehlt", "noch kein Vergleich") if de else ("missing", "no comparison yet")

    def shown(question: str, key: str) -> str:
        return value(key, q[question].get(key), de) or none

    def ranked(question: str, key: str, words: Mapping[str, tuple[str, str]] = WORDS) -> str:
        item = q[question].get(key) or {}
        if item.get("wert") is None:
            return none
        word = words.get(item.get("wort") or "")
        return word[n] + ((" (kurze Historie)" if de else " (short history)") if item.get("kurz") else "") if word else unranked

    def side(key: str) -> str | None:
        number = (q["druck"].get(key) or {}).get("wert")
        if not isinstance(number, (int, float)) or number == 0:
            return None
        return ("Käufer" if number > 0 else "Verkäufer") if de else ("buyers" if number > 0 else "sellers")

    perp, spot = side("perp_delta_24h"), side("spot_delta_24h")
    if not perp or not spot:
        push = none
    elif perp == spot:
        push = f"{perp} führen bei Spot und Perp" if de else f"{perp} lead in spot and perp"
    else:
        push = f"uneinig: {perp} führen bei Perp, {spot} bei Spot" if de else f"split: {perp} lead in perp, {spot} in spot"
    if push != none:
        # the rank is of the signed number: buying is strong at the top of the month, selling at the bottom
        pairs = [(name, q["druck"][key]) for name, key in (("Perp", "perp_delta_24h"), ("Spot", "spot_delta_24h"))]
        loud = [name for name, item in pairs if item.get("wort") == ("sehr hoch" if item["wert"] > 0 else "sehr niedrig")]
        if loud:
            push += (f", ungewöhnlich stark bei {' und '.join(loud)}" if de else f", unusually strong in {' and '.join(loud).lower()}")
        elif not all(item.get("wort") for _, item in pairs):
            push += f", {unranked}"
        else:
            push += ", nicht ungewöhnlich stark" if de else ", not unusually strong"
    return {
        "bewegung": (ranked("bewegung", "schwankung_24h", MOVE),
                     f"{shown('bewegung', 'schwankung_24h')} " + ("Schwankung in 24 h" if de else "volatility in 24h")),
        "umsatz": (ranked("umsatz", "perp_24h"), f"Perp {shown('umsatz', 'perp_24h')}, Spot {shown('umsatz', 'spot_24h')} " + ("in 24 h" if de else "in 24h")),
        "druck": (push, f"Perp {shown('druck', 'perp_delta_24h')}, Spot {shown('druck', 'spot_delta_24h')} " + ("in 24 h" if de else "in 24h")),
        "positionen": (("offene Positionen: " if de else "open interest: ") + ranked("positionen", "oi_binance"),
                       f"Binance {shown('positionen', 'oi_binance')}, " + (f"liquidiert mindestens {shown('positionen', 'liq_long_24h')} Longs, {shown('positionen', 'liq_short_24h')} Shorts" if de else
                                                                           f"liquidated at least {shown('positionen', 'liq_long_24h')} longs, {shown('positionen', 'liq_short_24h')} shorts")),
        "hindernisse": ((f"Kaufmauer: {shown('hindernisse', 'mauer_unten')}" if de else f"buy wall: {shown('hindernisse', 'mauer_unten')}"),
                        (f"Verkaufsmauer: {shown('hindernisse', 'mauer_oben')}" if de else f"sell wall: {shown('hindernisse', 'mauer_oben')}")),
    }


def _track(rank: float) -> str:
    """Where the number sits in the last 30 days: the dark part is the middle half."""
    x = 5 + rank * 1.1
    return (f"<svg class='bs-track' viewBox='0 0 120 12' width='120' height='12' role='img' aria-label='{rank:.0f} / 100'>"
            "<rect x='5' y='4.5' width='110' height='3' rx='1.5' class='bs-all'></rect><rect x='32.5' y='4.5' width='55' height='3' class='bs-mid'></rect>"
            f"<circle cx='{x:.1f}' cy='6' r='4.5' class='bs-dot'></circle></svg>")


def _empty(de: bool) -> str:
    title, text = (("Lagebild aus allen Aufnahmen", "Gerade kein aktuelles Lagebild.") if de else
                   ("Market picture from all recorded data", "No current picture right now."))
    return f"<section class='bs'><h2>{title}</h2><p class='bs-note'>{text}</p></section>"


def block(lang: str = "en", row: Mapping[str, Any] | None = None, now: float | None = None) -> str:
    """The picture as one section for a page. A missing or odd row never costs the page: the section then says so."""
    row = load(now=now) if row is None else row
    if row is None:
        return _empty(lang == "de")
    try:
        return _block(lang, row, time.time() if now is None else now)
    except (AttributeError, KeyError, TypeError, ValueError):
        return _empty(lang == "de")


def _block(lang: str, row: Mapping[str, Any], now: float) -> str:
    de = lang == "de"
    n = 0 if de else 1
    title = "Lagebild aus allen Aufnahmen" if de else "Market picture from all recorded data"
    stamp = datetime.fromtimestamp(row["hour"], BERLIN).strftime("%d.%m. %H:%M")
    old = now - row["hour"] > OLD_AFTER_S
    lines = "".join(f"<li><span class='bs-q'>{QUESTIONS[q][n]}</span><span class='bs-a'><b>{escape(a)}</b><small>{escape(b)}</small></span></li>"
                    for q, (a, b) in _summary(row, de).items())
    body = ""
    for question, names in QUESTIONS.items():
        body += f"<tr><th colspan='3'>{names[n]}</th></tr>"
        for key, item in row["fragen"][question].items():
            if key not in NUMBERS:
                continue
            own = NUMBERS[key][2] in ("wall", "profile", "gamma")  # price levels: a rank would not be about them
            text, rank = value(key, item, de), None if own else item.get("rang")
            if text is None:
                place = "–"
            elif isinstance(rank, (int, float)):
                word = WORDS.get(item.get("wort") or "", ("", ""))[n]
                place = _track(rank) + f"<span>{word}{(' (kurze Historie)' if de else ' (short history)') if item.get('kurz') else ''}</span>"
            else:
                place = "" if own else f"<span>{'noch kein Vergleich' if de else 'no comparison yet'}</span>"
            body += f"<tr><td>{NUMBERS[key][n]}</td><td class='bs-v'>{escape(text or ('fehlt' if de else 'missing'))}</td><td class='bs-r'>{place}</td></tr>"
    note = ("Beschreibung, keine Richtung und kein Signal; TIMs Stand oben rechnet nicht damit. Verglichen mit den letzten 30 Tagen. Mauern können jederzeit verschwinden." if de else
            "A description, not a direction and not a signal; TIM's stand above does not use it. Compared with the last 30 days. Walls can vanish at any time.")
    return (f"<section class='bs'><h2>{title}</h2><p class='bs-note'>" + (f"Stand {stamp} Berlin, jede Stunde neu" if de else f"As of {stamp} Berlin, new every hour")
            + ((" · <b class='bs-old'>ALT, seitdem kein neues Lagebild</b>" if de else " · <b class='bs-old'>OLD, no new picture since</b>") if old else "")
            + f"</p><ul class='bs-list'>{lines}</ul><details><summary>{'Alle Zahlen' if de else 'All numbers'}</summary><table class='bs-table'><tbody>{body}</tbody></table></details>"
            f"<p class='bs-note'>{note}</p></section>")


def sentence(lang: str = "en", row: Mapping[str, Any] | None = None, now: float | None = None) -> str:
    """One line for the morning card; empty when the picture is missing or old."""
    de, now = lang == "de", time.time() if now is None else now
    row = load(now=now) if row is None else row
    if row is None or now - row["hour"] > OLD_AFTER_S:
        return ""
    try:
        s = _summary(row, de)
    except (AttributeError, KeyError, TypeError, ValueError):
        return ""
    return ((f"Bewegung {s['bewegung'][0]}, Umsatz {s['umsatz'][0]}, {s['positionen'][0]}; {s['druck'][0]}") if de else
            (f"movement {s['bewegung'][0]}, volume {s['umsatz'][0]}, {s['positionen'][0]}; {s['druck'][0]}"))


if __name__ == "__main__":
    print(sentence("de" if "de" in sys.argv[1:] else "en"))
