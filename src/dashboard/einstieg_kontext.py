"""Lage des Einstiegs beim Planen (Volltreffer-Akte, Uzi 07.12.2026): nur mitschreiben, nie entscheiden.

Hält am Plan fest, wo der Einstieg zu den Tagesmarken (Vortageshoch, -tief, -schluss (= Tagesöffnung im 24/7-Markt), 7-Tage-Spanne)
und zu den Optionen-Wänden (neuester Gamma-Schnappschuss bis zum Planzeitpunkt) liegt. Orderflow beim Planen steht
schon im Schatten-Score (``score_schatten``) und wird hier nicht doppelt gerechnet.

Nur geschlossene Tageskerzen bis ``at`` (kein Blick nach vorn), höchstens acht Kerzen, keine Datei und keine
Datenbank: der Schritt kostet den Mac praktisch nichts. Einstieg, Stop, Ziele, Zählung und laufende Tests bleiben
unverändert; fehlt etwas, fehlt nur das Feld.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

VERSION = "einstieg-kontext/1"
WOCHE_TAGE = 7


def _zahl(wert: Any) -> float | None:
    try:
        x = float(wert)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _abstand(preis: float | None, einstieg: float) -> float | None:
    return None if preis is None else round((einstieg - preis) / preis * 100, 3)


def _tage(series: Mapping[str, Sequence[Mapping[str, Any]]], at: datetime) -> list[Mapping[str, Any]]:
    from src.dashboard.chart_model import clean_candles
    roh = list(series.get("1d") or [])[-(WOCHE_TAGE + 2):]
    # geschlossen heißt: der ganze Tag liegt vor ``at`` (close_time kann bei fehlender Angabe gleich open_time sein)
    return [k for k in clean_candles(roh, "1d") if k["open_time"] + timedelta(days=1) <= at]


def kontext(plan: Mapping[str, Any], series: Mapping[str, Sequence[Mapping[str, Any]]], at: datetime,
            gamma: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    einstieg = _zahl(plan.get("entry"))
    if einstieg is None or einstieg <= 0:
        return None
    tage = _tage(series, at)
    out: dict[str, Any] = {"version": VERSION}
    heute = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if tage and tage[-1]["open_time"] != heute - timedelta(days=1):
        tage = []  # die Kerze von gestern fehlt noch (kurz nach Mitternacht): lieber kein Feld als ein falscher Vortag
    if tage:
        vortag = tage[-1]
        hoch, tief, schluss = (float(vortag[k]) for k in ("high", "low", "close"))
        lage = "ueber_vortageshoch" if einstieg > hoch else ("unter_vortagestief" if einstieg < tief else "im_vortag")
        woche = tage[-WOCHE_TAGE:]
        out.update({
            "vortag_lage": lage,
            "vortageshoch_pct": _abstand(hoch, einstieg), "vortagestief_pct": _abstand(tief, einstieg),
            "vortagesschluss_pct": _abstand(schluss, einstieg),
            "woche_hoch_pct": _abstand(max(float(k["high"]) for k in woche), einstieg),
            "woche_tief_pct": _abstand(min(float(k["low"]) for k in woche), einstieg),
        })
        abst = [abs(v) for v in (out["vortageshoch_pct"], out["vortagestief_pct"], out["vortagesschluss_pct"]) if v is not None]
        out["naechste_tagesmarke_pct"] = round(min(abst), 3) if abst else None
    if gamma:
        try:
            from src.dashboard.vp_plans import gex_context
            gex = gex_context(gamma, einstieg, at)
        except Exception:  # noqa: BLE001 - ein Gamma-Fehler darf keinen Plan kosten
            gex = None
        if gex:
            out["gamma"] = {k: gex.get(k) for k in ("usable", "reason", "regime", "call_wall_dist_pct", "put_wall_dist_pct",
                                                    "gamma_flip_dist_pct", "wall_at_level") if k in gex}
    return out if len(out) > 1 else None


def mit_kontext(plans: Sequence[Mapping[str, Any]], series: Mapping[str, Sequence[Mapping[str, Any]]], at: datetime,
                gamma: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Hängt ``einstieg_kontext`` an jeden Plan; ein Fehler hier lässt den Plan unverändert."""
    out = []
    for plan in plans:
        try:
            feld = kontext(plan, series, at, gamma)
        except Exception:  # noqa: BLE001 - nur Mitschrift, nie ein Grund für einen fehlenden Plan
            feld = None
        out.append({**plan, "einstieg_kontext": feld} if feld else dict(plan))
    return out
