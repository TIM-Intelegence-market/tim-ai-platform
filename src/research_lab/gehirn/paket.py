"""Lage-Paket: alles, was der Chart an einem Moment zeigt, als ein kleines JSON für das Modell.

Quelle sind die Antworten des Control Centers (``/api/chart/live`` je Zeitrahmen, ``/api/chart/depth``), also genau
das, was Uzi im Chart sieht. Jede Linie und jedes Band aller Ebenen (Tag/Woche/Monat, VWAP, nPOC, Struktur, Gamma,
Gamma mit Orderbuch-Mauer, Liquidations-Bänder, Großorder-Summen), dazu stehende Orderbuch-Wände und Häufungen großer
Market Orders, kommen auf eine Preisachse. Was eng beieinander liegt, wird eine Zone mit Beweisliste. Die Zahl
verschiedener Familien (``n_arten``) sagt, wie viele verschiedene Dinge an der Zone zusammenkommen. Es gibt keine
Gewichte und kein Urteil: werten soll das Modell. Rein und ohne Netz; nur Kerzen, die geschlossen sind.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

SCHEMA = "tim_gehirn_paket/1"
ZONE_PCT = 0.0015      # Linien näher als 0,15 % vom Kurs gehören zur selben Zone
ZONE_MAX_PCT = 0.006   # eine Zone wird nie breiter (Kette von Linien darf den Chart nicht schlucken)
UMKREIS_PCT = 0.05     # nur Zonen bis 5 % um den Kurs
MAX_ZONEN = 14
MAX_BELEGE = 8
MAX_LIQ_BAENDER = 8    # so viele offene Bänder der Liquidations-Heatmap (nach Größe) zählen als Linien
BUBBLE_FENSTER_S = 4 * 3600
MAX_ALTER_S = 180      # letzte geschlossene 1-Minuten-Kerze darf höchstens so alt sein, sonst gilt der Kurs als veraltet
# Ebene des Charts -> Familie. Gezählt werden Familien, nicht Linien: Tag, Woche und Monat am selben Preis sind eine
# Familie, Gamma mit und ohne Orderbuch-Mauer ebenso, damit dieselbe Sache nicht mehrfach als Beleg zählt.
ARTEN = {**dict.fromkeys(("day", "week", "month", "quarter", "year", "running", "tpo", "tpo_month", "vp_range"), "Zeitrahmen-Level"),
         **dict.fromkeys(("vwap", "vwap_bands"), "VWAP"), "naked": "nPOC", **dict.fromkeys(("session", "ib"), "Session"),
         **dict.fromkeys(("structure", "trend", "fib"), "Struktur"), **dict.fromkeys(("gamma", "gamma_ob"), "Gamma"),
         "liq": "Liquidations-Band", **dict.fromkeys(("absorb", "tape"), "Große Orders")}


def _zahl(wert: Any) -> float | None:
    try:
        zahl = float(wert)
    except (TypeError, ValueError):
        return None
    return zahl if math.isfinite(zahl) and zahl > 0 else None


def linien(charts: Mapping[str, Mapping[str, Any]], depth: Mapping[str, Any] | None = None,
           kurs: float | None = None) -> list[dict[str, Any]]:
    """Jede aktuelle Linie aller Zeitrahmen-Antworten plus Orderbuch-Wände und Bubble-Häufungen, ohne Doppelte."""
    out: dict[tuple[str, float], dict[str, Any]] = {}

    def dazu(label: str, art: str, tief: float | None, hoch: float | None) -> None:
        if tief is None or hoch is None:
            return
        out.setdefault((label, round(tief, 1)), {"label": label, "art": art, "low": min(tief, hoch), "high": max(tief, hoch)})

    for model in charts.values():
        for item in model.get("drawings") or []:
            art = ARTEN.get(str(item.get("group")))
            if not art or item.get("past") or item.get("finished") or item.get("broken"):
                continue
            band = item.get("band") or [item.get("price"), item.get("price")]
            dazu(str(item.get("label") or item.get("name") or art), art, _zahl(band[0]), _zahl(band[-1]))
        # die Heatmap selbst: nur offene Bänder (noch nicht abgeholt) im Umkreis des Kurses, davon die größten.
        # Erst die Nähe, dann die Größe: sonst verdrängen ferne Riesenbänder die nahen (erster Lauf am Mac, 15.12.2026).
        heat = model.get("liquidation") or {}
        offen = [c for c in heat.get("cells") or [] if c.get("end") is None and _zahl(c.get("price")) and _zahl(c.get("usd"))
                 and (kurs is None or abs(float(c["price"]) - kurs) <= UMKREIS_PCT * kurs)]
        for zelle in sorted(offen, key=lambda c: -float(c["usd"]))[:MAX_LIQ_BAENDER]:
            preis = float(zelle["price"])
            dazu(f"Liquidations-Band {zelle.get('side') or ''} {float(zelle['usd']) / 1e6:.1f} Mio $ (Modell)".replace("  ", " "),
                 "Liquidations-Band", preis, preis + (_zahl(heat.get("step")) or 0.0))
    for wand in (depth or {}).get("walls") or []:
        preis, menge = _zahl(wand.get("price")), _zahl(wand.get("qty"))
        if preis and menge:
            seite = "Kauf" if str(wand.get("side")).startswith("bid") else "Verkauf"
            dazu(f"Orderbuch-Wand {seite} {menge:.0f} BTC", "Orderbuch-Wand", preis, preis)
    return sorted(out.values(), key=lambda linie: linie["low"])


def zonen(alle: Sequence[Mapping[str, Any]], kurs: float) -> list[dict[str, Any]]:
    """Linien zu Zonen bündeln; je Zone Beweisliste, Arten und Abstand zum Kurs (Prozent, + = über dem Kurs)."""
    roh: list[dict[str, Any]] = []
    for linie in alle:
        if abs(linie["low"] - kurs) > UMKREIS_PCT * kurs and abs(linie["high"] - kurs) > UMKREIS_PCT * kurs:
            continue
        letzte = roh[-1] if roh else None
        if letzte and linie["low"] - letzte["high"] <= ZONE_PCT * kurs and linie["high"] - letzte["low"] <= ZONE_MAX_PCT * kurs:
            letzte["high"] = max(letzte["high"], linie["high"])
            letzte["linien"].append(linie)
        else:
            roh.append({"low": linie["low"], "high": linie["high"], "linien": [linie]})
    out = []
    for zone in roh:
        arten = sorted({linie["art"] for linie in zone["linien"]})
        mitte = (zone["low"] + zone["high"]) / 2
        lage = "hier" if zone["low"] <= kurs <= zone["high"] else "ueber" if zone["low"] > kurs else "unter"
        out.append({"low": round(zone["low"], 1), "high": round(zone["high"], 1), "lage": lage,
                    "abstand_pct": 0.0 if lage == "hier" else round((mitte - kurs) / kurs * 100, 2),
                    "n_arten": len(arten), "arten": arten,
                    "belege": [linie["label"] for linie in zone["linien"]][:MAX_BELEGE]})
    out.sort(key=lambda zone: (-zone["n_arten"], abs(zone["abstand_pct"])))
    return sorted(out[:MAX_ZONEN], key=lambda zone: zone["low"])


def _geschlossen(model: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [k for k in model.get("candles") or [] if k.get("closed") and _zahl(k.get("close"))]


def frisch(model: Mapping[str, Any], jetzt_s: float) -> bool:
    """Endete die letzte geschlossene Kerze vor höchstens ``MAX_ALTER_S``? (Bei Börsenausfall behält der Chart alte Zeilen.)"""
    kerzen = _geschlossen(model)
    sek = model.get("interval_seconds") or 60
    return bool(kerzen) and 0 <= jetzt_s - (float(kerzen[-1]["time"]) + sek) <= MAX_ALTER_S


def _ema(werte: Sequence[float], laenge: int) -> float | None:
    if len(werte) < laenge:
        return None
    k, ema = 2 / (laenge + 1), sum(werte[:laenge]) / laenge
    for wert in werte[laenge:]:
        ema += k * (wert - ema)
    return ema


def verlauf(model: Mapping[str, Any], ema: int = 50) -> dict[str, Any] | None:
    """Kurzer Kerzen-Überblick eines Zeitrahmens: Veränderung, Spanne, Lage zum gleitenden Schnitt."""
    kerzen = _geschlossen(model)
    if len(kerzen) < 3:
        return None
    schluss = [float(k["close"]) for k in kerzen]
    fenster = kerzen[-20:]
    schnitt = _ema(schluss, ema)

    def weg(n: int) -> float | None:
        return round((schluss[-1] / schluss[-1 - n] - 1) * 100, 2) if len(schluss) > n else None

    return {"schluss": schluss[-1], "veraenderung_pct": {"1": weg(1), "6": weg(6), "24": weg(24)},
            "hoch_20": max(float(k["high"]) for k in fenster), "tief_20": min(float(k["low"]) for k in fenster),
            f"ema{ema}": round(schnitt, 1) if schnitt else None,
            "trend": None if schnitt is None else "AUF" if schluss[-1] > schnitt else "AB",
            "letzte_5": [[float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"])] for k in kerzen[-5:]]}


def grosse_orders(model: Mapping[str, Any], jetzt_s: float) -> dict[str, Any] | None:
    """Große Market Orders der letzten Stunden, soweit der Chart sie zeigt (nur die größten, nicht alle): je Seite und einzeln."""
    posten = [b for b in (model.get("bubbles") or {}).get("items") or [] if jetzt_s - float(b.get("time", 0)) <= BUBBLE_FENSTER_S]
    if not posten:
        return None
    kauf = sum(float(b["quantity"]) for b in posten if int(b.get("side", 0)) > 0)
    verkauf = sum(float(b["quantity"]) for b in posten if int(b.get("side", 0)) < 0)
    top = sorted(posten, key=lambda b: -float(b["quantity"]))[:6]
    return {"stunden": BUBBLE_FENSTER_S // 3600, "kauf_btc": round(kauf, 1), "verkauf_btc": round(verkauf, 1),
            "groesste": [{"preis": float(b["price"]), "btc": round(float(b["quantity"]), 1),
                          "seite": "Kauf" if int(b.get("side", 0)) > 0 else "Verkauf",
                          "vor_min": round((jetzt_s - float(b["time"])) / 60)} for b in top]}


def _cvd(model: Mapping[str, Any], schritte: int = 12) -> dict[str, float] | None:
    out = {}
    for markt in ("spot", "perp"):
        reihe = [p.get("value") if isinstance(p, Mapping) else p[-1] for p in (model.get("cvd") or {}).get(markt) or []]
        reihe = [float(w) for w in reihe if isinstance(w, (int, float))]
        if len(reihe) > schritte:
            out[markt] = round(reihe[-1] - reihe[-1 - schritte], 1)
    return out or None


def bauen(charts: Mapping[str, Mapping[str, Any]], depth: Mapping[str, Any] | None, jetzt_s: float,
          extra: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Das Paket. ``charts`` = Zeitrahmen -> Antwort von ``/api/chart/live``; ``extra`` = freie Zusätze (Lagebild, Gruppe)."""
    fein = min(charts, key=lambda tf: charts[tf].get("interval_seconds") or 10**9, default=None)
    kurs = _zahl(charts[fein].get("last")) if fein else None
    if not kurs or not frisch(charts[fein], jetzt_s):
        return None
    return {"schema": SCHEMA, "zeit_s": round(jetzt_s), "kurs": kurs,
            "verlauf": {tf: v for tf in charts if (v := verlauf(charts[tf]))},
            "zonen": zonen(linien(charts, depth, kurs), kurs),
            "grosse_orders": grosse_orders(charts[fein], jetzt_s),
            "cvd_veraenderung_btc": _cvd(charts[fein]),
            "hinweise": [str(n)[:200] for n in (charts[fein].get("notes") or [])[:6]],
            **({"extra": dict(extra)} if extra else {})}


def anlass(paket: Mapping[str, Any], min_arten: int = 3, naehe_pct: float = 0.1) -> dict[str, Any] | None:
    """Die Zone, wegen der gefragt wird: der Kurs steht in oder dicht an einer Zone mit mehreren Arten von Belegen."""
    nah = [z for z in paket.get("zonen") or [] if z["n_arten"] >= min_arten and abs(z["abstand_pct"]) <= naehe_pct]
    return max(nah, key=lambda z: (z["n_arten"], -abs(z["abstand_pct"]))) if nah else None
