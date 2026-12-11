"""setup-schatten/1: FAV und AAR auf künstlichen Perp-Kerzen und künstlicher Perp-Mitschrift."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.dashboard import setup_schatten as ss

HEUTE = datetime(2026, 12, 10, tzinfo=timezone.utc)
M15 = timedelta(minutes=15)


def _row(t: datetime, o: float, h: float, l: float, c: float) -> dict:
    return {"open_time": t.isoformat(), "open": o, "high": h, "low": l, "close": c, "closed": True}


def _flach(von: datetime, bis: datetime, preis: float = 100.0) -> list[dict]:
    out, t = [], von
    while t < bis:
        out.append(_row(t, preis, preis + 0.5, preis - 0.5, preis))
        t += M15
    return out


def _store(rows15: list[dict], extra: dict[datetime, tuple[float, float, float]] | None = None, bis: datetime | None = None) -> dict:
    """Jeder 5-Minuten-Topf: 10 Kauf / 10 Verkauf am Schluss; ``extra`` ersetzt Töpfe einer 15m-Kerze."""
    days: dict[str, list] = {}
    for r in rows15:
        t = datetime.fromisoformat(r["open_time"])
        for n in range(3):
            b = t + timedelta(minutes=5 * n)
            stufe, verkauf, kauf = (extra or {}).get(t, (r["close"], 10.0, 10.0))
            days.setdefault(b.date().isoformat(), []).append([b.timestamp(), stufe, verkauf / 3, kauf / 3])
    return {"updated_at": (bis or HEUTE + timedelta(days=1)).isoformat(), "days": days}


def _tage(hochs: dict[datetime, float]) -> list[dict]:
    return [_row(t, 100, h, 99, 100) for t, h in hochs.items()]


def _fav_lage(kauf: float = 200.0):
    rows = _flach(HEUTE - timedelta(days=2), HEUTE + timedelta(hours=10))
    i = len(rows) - 2
    t_i = datetime.fromisoformat(rows[i]["open_time"])
    rows[i] = _row(t_i, 100, 102, 99.8, 101.5)  # Stich über das Vortageshoch 101
    rows[i + 1] = _row(t_i + M15, 101.5, 101.6, 100.2, 100.5)  # erste Rückkehr darunter
    store = _store(rows, {t_i: (101.8, 50.0, kauf)})
    tage = _tage({HEUTE - timedelta(days=2): 100.5, HEUTE - timedelta(days=1): 101.0})
    at = t_i + 2 * M15 + timedelta(minutes=1)
    return rows, tage, store, at


def test_fav_short_mit_gegenspieler() -> None:
    rows, tage, store, at = _fav_lage()
    stand = ss.schritt(ss._leer(), rows, [], tage, store, at)
    (t,) = stand["trades"]
    assert t["familie"] == "FAV" and t["richtung"] == "SHORT" and t["status"] == "OFFEN"
    assert t["einstieg"] == 100.5 and t["stop"] > 102.0 and t["gegenspieler"] is True
    assert t["ziel"] == round(100.5 - 2 * t["risiko"], 2)
    # derselbe Rand am selben Tag löst nicht noch einmal aus
    again = ss.schritt(stand, rows, [], tage, store, at)
    assert len(again["trades"]) == 1


def test_fav_ohne_kaeufer_kein_signal_und_kleine_kaeufe_ohne_gegenspieler() -> None:
    rows, tage, store, at = _fav_lage(kauf=40.0)  # Käuferanteil 40/90 < 0,55
    assert ss.schritt(ss._leer(), rows, [], tage, store, at)["trades"] == []
    rows, tage, store, at = _fav_lage(kauf=120.0)  # Anteil 0,7, aber nur 120 BTC über dem Rand
    (t,) = ss.schritt(ss._leer(), rows, [], tage, store, at)["trades"]
    assert t["gegenspieler"] is False


def test_kein_einstieg_auf_altem_kurs_und_ohne_footprint() -> None:
    rows, tage, store, at = _fav_lage()
    assert ss.schritt(ss._leer(), rows, [], tage, store, at + timedelta(minutes=5))["trades"] == []
    leer = {"updated_at": store["updated_at"], "days": {}}
    stand = ss.schritt(ss._leer(), rows, [], tage, leer, at)
    assert stand["trades"] == [] and stand["zaehler"].get("kein_footprint") == 1


def test_aar_long_beim_ersten_ruecktest() -> None:
    rows = _flach(HEUTE - timedelta(days=2), HEUTE + timedelta(hours=8))
    block = HEUTE + timedelta(hours=4)
    ende = block + timedelta(hours=4)
    for k, r in enumerate(rows):
        t = datetime.fromisoformat(r["open_time"])
        if block <= t < ende:
            rows[k] = _row(t, 101.5, 102.5, 101.2, 102.0)
    rows.append(_row(ende, 102.0, 102.2, 101.5, 101.9))  # berührt die Decke 101 (+0,1 %) noch nicht
    rows.append(_row(ende + M15, 101.9, 101.95, 101.05, 101.5))  # erster Rücktest, Schluss darüber
    store = _store(rows, {datetime.fromisoformat(r["open_time"]): (102.0, 5.0, 20.0) for r in rows
                          if block <= datetime.fromisoformat(r["open_time"]) < ende})
    store["days"][(ende + M15).date().isoformat()].append([(ende + M15).timestamp(), 101.05, 160.0, 1.0])
    h4 = [_row(block, 101.5, 102.5, 101.2, 102.0)]
    tage = _tage({HEUTE - timedelta(days=2): 100.8, HEUTE - timedelta(days=1): 101.0})
    stand = ss.schritt(ss._leer(), rows, h4, tage, store, ende + 2 * M15 + timedelta(minutes=1))
    (t,) = stand["trades"]
    assert t["familie"] == "AAR" and t["richtung"] == "LONG" and t["einstieg"] == 101.5
    assert t["stop"] < 101.05 and t["gegenspieler"] is True and t["block_delta"] > 0


def test_folgen_ziel_kosten_und_stop_zuerst() -> None:
    rows, tage, store, at = _fav_lage()
    stand = ss.schritt(ss._leer(), rows, [], tage, store, at)
    t = stand["trades"][0]
    start = datetime.fromisoformat(rows[-1]["open_time"]) + M15
    beides = rows + [_row(start, 100.5, t["stop"] + 1, t["ziel"] - 1, 100)]
    s2 = ss.schritt({**stand, "trades": [dict(t)]}, beides, [], tage, store, start + M15 + timedelta(minutes=1))
    assert s2["trades"][0]["grund"] == "STOP" and s2["trades"][0]["netto_r"] < -1
    ziel = rows + [_row(start, 100.5, 100.6, t["ziel"] - 0.1, t["ziel"])]
    s3 = ss.schritt({**stand, "trades": [dict(t)]}, ziel, [], tage, store, start + M15 + timedelta(minutes=1))
    z = s3["trades"][0]
    assert z["grund"] == "ZIEL" and z["brutto_r"] == 2.0 and 1.5 < z["netto_r"] < 2.0


def test_abbruchregel_nach_40_verlusten_mit_gegenspieler(tmp_path: Path) -> None:
    stand = ss._leer()
    stand["trades"] = [{"familie": "FAV", "gegenspieler": True, "status": "GESCHLOSSEN", "netto_r": -1.0}] * ss.URTEIL_AB
    rows, tage, store, at = _fav_lage()
    neu = ss.schritt(stand, rows, [], tage, store, at)
    assert "FAV" in neu["beendet"] and neu["trades"][-1]["status"] == "NUR_GEZAEHLT"
    b = ss.bilanz(neu)
    assert b["FAV"]["mit_gegenspieler"]["n"] == ss.URTEIL_AB and b["AAR"]["alle"]["n"] == 0


def test_update_schreibt_eigene_datei(tmp_path: Path) -> None:
    rows, tage, store, at = _fav_lage()
    holen = {"15m": rows, "4h": [], "1d": tage}
    pfad = tmp_path / "tim_setup_schatten.json"
    stand = ss.update(pfad, store, now=at, holen=lambda iv, lim: holen[iv])
    assert pfad.is_file() and stand["trades"] and ss.laden(pfad)["schema"] == ss.SCHEMA
    assert ss.update(pfad, None, now=at) is None


def _fav_zwei_kerzen(mitschrift_mitte: bool = True):
    """Stich, eine Kerze bleibt über dem Rand, dann erst die Rückkehr."""
    rows = _flach(HEUTE - timedelta(days=2), HEUTE + timedelta(hours=10))
    i = len(rows) - 3
    t_i = datetime.fromisoformat(rows[i]["open_time"])
    rows[i] = _row(t_i, 100, 102, 99.8, 101.5)
    rows[i + 1] = _row(t_i + M15, 101.5, 101.7, 101.1, 101.3)
    rows[i + 2] = _row(t_i + 2 * M15, 101.3, 101.4, 100.2, 100.5)
    store = _store(rows, {t_i: (101.8, 50.0, 200.0)})
    if not mitschrift_mitte:  # Mitschrift fehlt für die mittlere Kerze
        mitte = (t_i + M15).timestamp()
        tag = (t_i + M15).date().isoformat()
        store["days"][tag] = [z for z in store["days"][tag] if not (mitte <= z[0] < mitte + 900)]
    tage = _tage({HEUTE - timedelta(days=2): 100.5, HEUTE - timedelta(days=1): 101.0})
    return rows, tage, store, t_i + 3 * M15 + timedelta(minutes=1)


def test_gegenspieler_unbekannt_wenn_mitschrift_luecke() -> None:
    rows, tage, store, at = _fav_zwei_kerzen(mitschrift_mitte=False)
    (t,) = ss.schritt(ss._leer(), rows, [], tage, store, at)["trades"]
    assert t["gegenspieler"] is None and t["gegen_btc"] is None
    assert ss.bilanz({"trades": [{**t, "status": "GESCHLOSSEN", "netto_r": 1.0}], "beendet": []})["FAV"]["mit_gegenspieler"]["n"] == 0
    rows, tage, store, at = _fav_zwei_kerzen()
    (t,) = ss.schritt(ss._leer(), rows, [], tage, store, at)["trades"]
    assert t["gegenspieler"] is True


def test_kein_footprint_nur_einmal_und_luecke() -> None:
    rows, tage, store, at = _fav_lage()
    leer = {"updated_at": store["updated_at"], "days": {}}
    stand = ss.schritt(ss._leer(), rows, [], tage, leer, at)
    stand = ss.schritt(stand, rows, [], tage, leer, at)
    assert stand["zaehler"].get("kein_footprint") == 1
    loch = rows[:-5] + rows[-4:]  # eine 15m-Kerze fehlt
    s2 = ss.schritt(ss._leer(), loch, [], tage, store, at)
    assert s2["trades"] == [] and s2["zaehler"].get("luecke") == 1
