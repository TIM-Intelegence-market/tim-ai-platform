"""S49 Rückblick: früher Einstieg bei Erschöpfung (``zonen-frueh/1``) gegen den späten Einstieg des Zonen-Urteils.

Regeln: ``docs/research_lab/studien/S49_ERSCHOEPFUNG_FRUEH_PRAEREGISTRIERUNG.md``. Liest nur: die Besuche aus
``tim_level_watch.json``, 1-Minuten- und Tageskerzen und aggTrades-Aggregate aus der eigenen Datenbank (dieselben
Abfragen wie der Chart-Footprint). Schreibt nur die Ergebnisdatei.

    python -m src.research_lab.zonen_frueh_rueckblick --watch ~/TIM-live/data/journal/tim_level_watch.json \\
        --out analysen/s49/ergebnis.json [--perp-dir ~/TIM-live/data/perp_flow] [--diagnose 2026-12-08T12:16]

``--perp-dir`` (S50): Orderflow (Druck, Erschöpfung) aus dem eigenen Futures-Mitschnitt statt Spot, große Orders ab
der einheitlichen Untergrenze ``perp_untergrenze``; der späte Vergleich S bleibt Spot wie das Zonen-Urteil.

``rechnen`` ist rein und getestet; ``laden_db`` ist die einzige Stelle mit Datenbank.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.dashboard import zonen_frueh as zf
from src.dashboard import zonen_urteil as zu

VORLAUF = timedelta(minutes=35)  # Erschöpfung schaut 30 Minuten vor den Prüfpunkt
NACHLAUF = timedelta(hours=zu.MAX_STUNDEN + 1)
BOOT = 10_000
SEED = 49
ALPHA = 0.025 / 2  # einseitig, zwei Gruppen (Bonferroni)
URTEIL_AB = 30
BLASEN_ALLE = 1_000_000  # Rückblick: alle großen Orders >= 100.000 USD, keine Tages-Top-Liste (die kennt die Zukunft)
PROTOKOLL_KOSTEN = (0.0005 + 0.0003, 0.0005)  # protocol.BASE_COSTS: Gebühr + Schlupf je Seite, Stop-Schlupf
AUSGESCHLOSSEN_TAGE = ("2026-12-08",)  # Referenzfall-Tag: Regel stammt daher, nur getrennt berichtet


def besuche(watch: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for v in watch.get("visits") or []:
        try:
            zf._zeit(v["opened_at"]), zf._zeit(v["closed_at"]), float(v["low"]), float(v["high"])
        except (KeyError, TypeError, ValueError):
            continue
        if v.get("from") in ("oben", "unten"):
            out.append(dict(v))
    return sorted(out, key=lambda v: zf._zeit(v["opened_at"]))


def _ausschnitt(store: Mapping[str, Any], a: datetime, b: datetime) -> dict[str, Any]:
    """Nur Footprint-Zeilen und große Orders im Zeitfenster (macht jeden Prüfpunkt billig)."""
    t0, t1 = a.timestamp(), b.timestamp()
    tage: dict[str, list] = defaultdict(list)
    blasen: dict[str, list] = defaultdict(list)
    for tag, rows in (store.get("days") or {}).items():
        for row in rows:
            if t0 <= float(row[0]) <= t1:
                tage[tag].append(row)
    for tag, rows in (store.get("bubbles") or {}).items():
        for row in rows:
            if t0 <= float(row[0]) / 1000 <= t1:
                blasen[tag].append(row)
    return {"bucket_seconds": store.get("bucket_seconds") or 300, "days": dict(tage), "bubbles": dict(blasen)}


def _kerzen_fenster(liste: Sequence[tuple], a: datetime, b: datetime) -> list[tuple]:
    return [k for k in liste if a <= k[0] <= b]


def _trend_bei(tages: Sequence[Mapping[str, Any]], at: datetime) -> dict[str, Any]:
    from src.dashboard.signal_akte import trend

    fertig = [k for k in tages if zf._zeit(k["close_time"]) <= at]
    return trend({"1d": fertig})


def _verfolgen(trade: dict[str, Any], liste: Sequence[tuple]) -> None:
    start = zf._zeit(trade["eroeffnet"])
    fenster = _kerzen_fenster(liste, start, start + NACHLAUF)
    zf.folgen(trade, fenster, start + NACHLAUF)
    if trade["status"] in zu.LAEUFT and fenster:  # Daten zu Ende: zum letzten Kurs schließen, gekennzeichnet
        zu._schliessen(trade, fenster[-1][3], "DATENENDE", fenster[-1][0] + zu.MINUTE)


def _frei(offen: list[dict[str, Any]], richtung: str, at: datetime) -> bool:
    """Höchstens ein offener Trade je Richtung (wie live)."""
    for t in offen:
        if t["richtung"] == richtung and zf._zeit(t["eroeffnet"]) <= at < zf._zeit(t.get("geschlossen") or "9999-01-01T00:00:00Z"):
            return False
    return True


def rechnen(vs: Sequence[Mapping[str, Any]], store: Mapping[str, Any], kerzen_1m: Sequence[Mapping[str, Any]],
            tages: Sequence[Mapping[str, Any]], spot: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """F (früh) und S (spät) für jeden Besuch, nur Daten bis zum jeweiligen Einstieg für die Entscheidung.

    ``store``: Orderflow für F (Spot oder, S50, Futures). ``spot``: Orderflow für S (Zonen-Urteil liest Spot);
    fehlt er, gilt ``store``."""
    spot = store if spot is None else spot
    liste = zu._kerzen(kerzen_1m)
    frueh: list[dict[str, Any]] = []
    spaet: list[dict[str, Any]] = []
    zeilen = []
    from src.dashboard.level_overview import reaction

    kandidaten: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for v in vs:
        auf, ende = zf._zeit(v["opened_at"]), zf._zeit(v["closed_at"])
        teil = _ausschnitt(store, auf - VORLAUF, ende + timedelta(minutes=5))
        teil_s = teil if spot is store else _ausschnitt(spot, auf - VORLAUF, ende + timedelta(minutes=5))
        kz = _kerzen_fenster(liste, auf - timedelta(minutes=5), ende + timedelta(minutes=5))
        zeile: dict[str, Any] = {"besuch": zf.besuch_kennung(v), "von": v["from"], "ausgang": v.get("outcome"),
                                 "frueh": None, "spaet": None}
        # F: erster Treffer an einem Prüfpunkt, dessen Entscheidzeit noch im Besuch liegt
        for t in zf.pruefpunkte(auf, ende):
            neu = zf.signal(v, t, kz, teil)
            if not neu:
                continue
            neu["trend_tag"] = zf.trend_lage(_trend_bei(tages, zf._zeit(neu["eroeffnet"])), neu["richtung"])
            kandidaten.append(("frueh", neu, zeile))
            break
        # S: Zonen-Urteil in Rohform (gescheitert über den ganzen Besuch, Einstieg beim Besuchsende)
        flow = reaction(teil_s, float(v["low"]), float(v["high"]), v["opened_at"], v["closed_at"])
        fertig_kz = [k for k in kz if k[0] + zu.MINUTE <= ende]  # nur Kerzen, die beim Besuchsende geschlossen waren
        besuch_s = {**zu.mit_dochten({**v, "hoch": v.get("hoch", v["high"]), "tief": v.get("tief", v["low"])}, fertig_kz)}
        if flow:
            besuch_s["orderflow"] = flow
        kurs = zu.letzter_kurs(kz, ende)  # wie live: letzte geschlossene Kerze beim Schritt, der den Besuch beendet
        if zu.urteil(besuch_s) == "gescheitert" and kurs:
            neu_s = zu.eroeffnen({**besuch_s, "exit_price": kurs[1]})
            if neu_s:
                neu_s.update(eroeffnet=zf._iso(kurs[0]), geprueft_bis=zf._iso(kurs[0]))
                neu_s["trend_tag"] = zf.trend_lage(_trend_bei(tages, kurs[0]), neu_s["richtung"])
                kandidaten.append(("spaet", neu_s, zeile))
        zeilen.append(zeile)
    # erst nach Einstiegszeit ordnen, dann "ein offener je Richtung" anwenden (sonst zählt dieselbe Bewegung doppelt)
    for art, trade, zeile in sorted(kandidaten, key=lambda x: zf._zeit(x[1]["eroeffnet"])):
        ziel = frueh if art == "frueh" else spaet
        if _frei(ziel, trade["richtung"], zf._zeit(trade["eroeffnet"])):
            _verfolgen(trade, liste)
            ziel.append(trade)
            zeile[art] = trade["id"]
    return {"frueh": frueh, "spaet": spaet, "besuche": zeilen}


def _tag(t: Mapping[str, Any]) -> str:
    return zf._zeit(t["eroeffnet"]).date().isoformat()


def bootstrap_untergrenze(trades: Sequence[Mapping[str, Any]], alpha: float = ALPHA, n: int = BOOT, seed: int = SEED) -> float | None:
    """Untere Schranke des Mittels netto R, Tage als Ziehungseinheit (Trades eines Tages hängen zusammen)."""
    je_tag: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        je_tag[_tag(t)].append(float(t["netto_r"]))
    tage = list(je_tag.values())
    if len(tage) < 2:
        return None
    rng = random.Random(seed)
    mittel = []
    for _ in range(n):
        zug = [x for _ in tage for x in rng.choice(tage)]
        mittel.append(sum(zug) / len(zug))
    mittel.sort()
    return round(mittel[int(alpha * n)], 4)


def netto_protokoll(t: Mapping[str, Any], faktor: float = 1.0) -> float:
    """Netto R mit den Protokoll-Kosten (Gebühr + Schlupf je Seite, Stop-Schlupf auf Stop-Ausstiegen); faktor 2 = Stress."""
    je_seite, stop_schlupf = PROTOKOLL_KOSTEN
    kosten = 2 * je_seite * faktor
    if t.get("grund") in ("STOP", "EINSTAND"):
        kosten += stop_schlupf * faktor * (0.5 if t.get("ziel_1") else 1.0)
    return float(t["brutto_r"]) - kosten * float(t["einstieg"]) / float(t["risiko"])


def gruppe(trades: Sequence[Mapping[str, Any]], zeilen: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    zu_ende = [t for t in trades if t.get("status") in ("GESCHLOSSEN", "BEOBACHTET") and t.get("grund") != "DATENENDE"]
    netto = [float(t["netto_r"]) for t in zu_ende]
    brutto = [float(t["brutto_r"]) for t in zu_ende]
    out: dict[str, Any] = {
        "n": len(netto), "tage": len({_tag(t) for t in zu_ende}), "summe_netto_r": round(sum(netto), 2),
        "mittel_netto_r": round(sum(netto) / len(netto), 3) if netto else None,
        "summe_brutto_r": round(sum(brutto), 2),
        "kosten_r_mittel": round(sum(zu._kosten_r(t) for t in zu_ende) / len(zu_ende), 3) if zu_ende else None,
        "treffer": round(sum(1 for x in netto if x > 0) / len(netto), 3) if netto else None,
        "gruende": dict(sorted({g: sum(1 for t in zu_ende if t.get("grund") == g) for g in {t.get("grund") for t in zu_ende}}.items(),
                               key=lambda kv: str(kv[0]))),
        "short": sum(1 for t in zu_ende if t["richtung"] == "SHORT"),
        "untergrenze": bootstrap_untergrenze(zu_ende),
        "summe_protokoll_r": round(sum(netto_protokoll(t) for t in zu_ende), 2),
        "untergrenze_protokoll": bootstrap_untergrenze([{**t, "netto_r": netto_protokoll(t)} for t in zu_ende]),
        "summe_stress_r": round(sum(netto_protokoll(t, 2.0) for t in zu_ende), 2),
        "datenende": sum(1 for t in trades if t.get("grund") == "DATENENDE"),
    }
    if zeilen is not None:
        ids = {t["id"] for t in zu_ende}
        drin = [z for z in zeilen if z.get("frueh") in ids]
        out["in_durchbrochenen_zonen"] = round(sum(1 for z in drin if z.get("ausgang") == "akzeptiert") / len(drin), 3) if drin else None
    return out


def auswerten(ergebnis: Mapping[str, Any]) -> dict[str, Any]:
    alle_f, alle_s, zeilen = ergebnis["frueh"], ergebnis["spaet"], ergebnis["besuche"]
    # Referenzfall-Tag gehört nicht in das Urteil (die Regel stammt von dort), nur getrennt berichtet
    frueh = [t for t in alle_f if _tag(t) not in AUSGESCHLOSSEN_TAGE]
    spaet = [t for t in alle_s if _tag(t) not in AUSGESCHLOSSEN_TAGE]
    f_t = [t for t in frueh if t.get("trend_tag") == "mit"]
    g = {"F": gruppe(frueh, zeilen), "F_T": gruppe(f_t, zeilen), "S": gruppe(spaet),
         "S_T": gruppe([t for t in spaet if t.get("trend_tag") == "mit"]),
         "referenztag": {"F": gruppe([t for t in alle_f if _tag(t) in AUSGESCHLOSSEN_TAGE]),
                         "S": gruppe([t for t in alle_s if _tag(t) in AUSGESCHLOSSEN_TAGE])}}
    for name in ("F", "F_T"):  # präregistriert: beide gegen S (S_T nur zusätzlich berichtet)
        a = g[name]
        a["kandidat"] = bool(a["n"] >= URTEIL_AB and a["untergrenze"] is not None and a["untergrenze"] > 0
                             and a["untergrenze_protokoll"] is not None and a["untergrenze_protokoll"] > 0
                             and a["summe_netto_r"] > g["S"]["summe_netto_r"])
    # gepaart: Besuche mit Früh-Trade, was hätte der späte Einstieg dort gebracht (kein Trade = 0)
    nach_id = {t["id"]: t for t in frueh + spaet}
    paare = [(float(nach_id[z["frueh"]].get("netto_r") or 0), float((nach_id.get(z["spaet"]) or {}).get("netto_r") or 0))
             for z in zeilen if z.get("frueh") in nach_id and nach_id[z["frueh"]].get("netto_r") is not None]
    g["gepaart"] = {"n": len(paare), "frueh_summe_r": round(sum(a for a, _ in paare), 2),
                    "spaet_summe_r": round(sum(b for _, b in paare), 2)}
    g["besuche"] = len(zeilen)
    g["zeitraum"] = [zeilen and min(z["besuch"].split("|")[0] for z in zeilen), zeilen and max(z["besuch"].split("|")[0] for z in zeilen)]
    return g


PERP_TOP = 2000  # perp_flow.BUBBLES_PER_DAY: so viele größte Orders hält ein gekürzter Tag sicher


def perp_untergrenze(blasen: Mapping[str, Sequence[Sequence[float]]], boden: float = 100_000.0) -> float:
    """Einheitliche USD-Untergrenze F (S50): größter Wert über alle Tage der 2.000.-größten Order des Tages.

    Der Sammler kürzt laufend auf die größten 2.000; jede Order ab der 2.000.-größten des ganzen Tages wurde nie
    gekürzt. Über alle Tage das Maximum genommen, gilt die Untergrenze an jedem Tag gleich (kein Tageswissen)."""
    f = boden
    for rows in blasen.values():
        werte = sorted((float(r[1]) * float(r[2]) for r in rows), reverse=True)
        if len(werte) >= PERP_TOP:
            f = max(f, werte[PERP_TOP - 1])
    return f


def perp_store(ordner: Path | str, von: datetime, bis: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    """Futures-Footprint im Format des Spot-Stores aus ``perp-<Tag>.json.gz`` (Ordner und ``archive/``). Nur lesen."""
    import gzip

    basis = Path(ordner).expanduser()
    tage, blasen = {}, {}
    for pfad in sorted(list(basis.glob("perp-*.json.gz")) + list((basis / "archive").glob("perp-*.json.gz"))):
        tag = pfad.name[5:15]
        if not (von.date().isoformat() <= tag <= bis.date().isoformat()):
            continue
        try:
            daten = json.loads(gzip.decompress(pfad.read_bytes()))
        except (OSError, ValueError):
            continue
        tage[tag] = [list(map(float, r)) for r in daten.get("rows") or []]
        blasen[tag] = [list(map(float, r)) for r in daten.get("bubbles") or []]
    f = perp_untergrenze(blasen)
    gefiltert = {k: [r for r in v if r[1] * r[2] >= f] for k, v in blasen.items()}
    luecken = []
    try:
        zustand = json.loads((basis / "state.json").read_text(encoding="utf-8"))
        luecken = [g for g in zustand.get("gaps") or [] if von.isoformat() <= str(g.get("at")) <= bis.isoformat()]
    except (OSError, ValueError):
        pass
    info = {"tage": len(tage), "untergrenze_usd": round(f), "blasen": sum(len(v) for v in gefiltert.values()),
            "luecken_im_zeitraum": len(luecken), "fehlende_tage": sorted(
                d for d in ((von + timedelta(days=i)).date().isoformat() for i in range((bis - von).days + 1)) if d not in tage)}
    return {"bucket_seconds": 300, "days": tage, "bubbles": gefiltert}, info


def diagnose(v: Mapping[str, Any], store: Mapping[str, Any], kerzen_1m: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Je Prüfpunkt die drei Bedingungen einzeln, dazu große Orders und Delta je 5 Minuten (nur Anschauung)."""
    from src.dashboard import signal_kontext
    from src.dashboard.level_overview import reaction

    auf, ende = zf._zeit(v["opened_at"]), zf._zeit(v["closed_at"])
    liste = zu._kerzen(kerzen_1m)
    short = v.get("from") == "unten"
    punkte = []
    for t in zf.pruefpunkte(auf, ende + timedelta(minutes=10)):
        flow = reaction(store, float(v["low"]), float(v["high"]), v["opened_at"], t) or {}
        kurs = zu.letzter_kurs(liste, t + zf.ENTSCHEID)
        pad = float(v.get("pad") or 0)
        punkte.append({"t": zf._iso(t), "druck_kauf": flow.get("kaeufe_gross_btc"), "druck_verkauf": flow.get("verkaeufe_gross_btc"),
                       "erschoepfung": signal_kontext.erschoepfung("SHORT" if short else "LONG", t, store),
                       "kurs_t3": kurs and kurs[1],
                       "am_rand": bool(kurs and float(v["low"]) - pad <= kurs[1] <= float(v["high"]) + pad),
                       "signal": bool(zf.signal(v, t, liste, store))})
    fenster = []
    t = auf.replace(minute=auf.minute - auf.minute % 5, second=0, microsecond=0) - timedelta(minutes=20)
    while t < ende + timedelta(minutes=10):
        a, b = t.timestamp(), (t + timedelta(minutes=5)).timestamp()
        kauf = verkauf = gk = gv = 0.0
        for rows in (store.get("days") or {}).values():
            for r in rows:
                if a <= r[0] < b:
                    verkauf += r[2]
                    kauf += r[3]
        for rows in (store.get("bubbles") or {}).values():
            for r in rows:
                if a <= r[0] / 1000 < b:
                    if r[3] > 0:
                        gk += r[2]
                    else:
                        gv += r[2]
        fenster.append({"von": zf._iso(t), "delta_btc": round(kauf - verkauf, 1), "gross_kauf_btc": round(gk, 1),
                        "gross_verkauf_btc": round(gv, 1)})
        t += timedelta(minutes=5)
    return {"besuch": zf.besuch_kennung(v), "pruefpunkte": punkte, "je_5_minuten": fenster}


async def laden_db(vs: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Footprint-Store (wie ``footprint_data.refresh``), 1-Minuten- und Tageskerzen. Nur lesend."""
    from config.settings import settings
    from src.dashboard import footprint_data as fd
    from src.database.connection import Database
    from src.database.repository import MarketRepository

    erster = min(zf._zeit(v["opened_at"]) for v in vs) - timedelta(hours=1)
    letzter = max(zf._zeit(v["closed_at"]) for v in vs) + NACHLAUF
    letzter = min(letzter, datetime.now(timezone.utc))
    db = Database(settings.database_url)
    await db.connect()
    try:
        repo = MarketRepository(db)
        tage, blasen = {}, {}
        tag = erster.replace(hour=0, minute=0, second=0, microsecond=0)
        while tag < letzter:
            ende = min(tag + timedelta(days=1), letzter)
            key = tag.date().isoformat()
            tage[key] = fd._rows(await repo.agg_trade_levels(settings.symbol, tag, ende, fd.tick_for(settings.symbol), fd.BUCKET_SECONDS))
            blasen[key] = fd._bubble_rows(await repo.agg_trade_bubbles(settings.symbol, tag, ende, fd.BUBBLE_MIN_USD, BLASEN_ALLE))
            tag += timedelta(days=1)
        def form(c: Any) -> dict[str, Any]:
            return {"open_time": c.open_time.isoformat(), "close_time": c.close_time.isoformat(), "open": float(c.open),
                    "high": float(c.high), "low": float(c.low), "close": float(c.close), "closed": bool(c.closed)}
        k1 = [form(c) for c in await repo.candles_between(settings.symbol, "1m", erster, letzter)]
        kd = [form(c) for c in await repo.candles_between(settings.symbol, "1d", erster - timedelta(days=60), letzter)]
    finally:
        await db.close()
    store = {"bucket_seconds": fd.BUCKET_SECONDS, "days": tage, "bubbles": blasen}
    return store, k1, kd


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="S49 Rückblick (nur lesen)")
    p.add_argument("--watch", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--perp-dir", help="S50: Orderflow aus dem Futures-Mitschnitt (data/perp_flow)")
    p.add_argument("--diagnose", help="opened_at-Anfang eines Besuchs (z. B. 2026-12-08T12:16): nur Diagnose")
    a = p.parse_args(argv)
    vs = besuche(json.loads(Path(a.watch).expanduser().read_text(encoding="utf-8")))
    if not vs:
        print("keine Besuche")
        return 1
    store, k1, kd = asyncio.run(laden_db(vs))
    spot = store
    perp_info = None
    if a.perp_dir:
        von = min(zf._zeit(v["opened_at"]) for v in vs) - timedelta(days=1)
        bis = max(zf._zeit(v["closed_at"]) for v in vs) + timedelta(days=1)
        store, perp_info = perp_store(a.perp_dir, von, bis)
    if a.diagnose:
        treffer = [v for v in vs if str(v["opened_at"]).startswith(a.diagnose)]
        out = {"quelle": "perp" if a.perp_dir else "spot", "perp": perp_info,
               "besuche": [diagnose(v, store, k1) for v in treffer]}
        Path(a.out).expanduser().write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
        return 0
    ergebnis = rechnen(vs, store, k1, kd, spot)
    bericht = {"ruleset": zf.RULESET, "quelle": "perp" if a.perp_dir else "spot", "perp": perp_info, "abdeckung": {"besuche": len(vs), "kerzen_1m": len(k1), "tageskerzen": len(kd),
                                                  "footprint_tage": len(store["days"]),
                                                  "erster_besuch": vs[0]["opened_at"], "letzter_besuch": vs[-1]["opened_at"],
                                                  "blasen": sum(len(x) for x in store["bubbles"].values())},
               "auswertung": auswerten(ergebnis), "trades": ergebnis}
    out = Path(a.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bericht, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"abdeckung": bericht["abdeckung"], "auswertung": bericht["auswertung"]}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
