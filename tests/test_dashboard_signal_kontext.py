"""Signal-Kontext (signal-kontext/1, 08.12.2026): sechs Lernpunkte als Vermerk, Trades unverändert.

Trade = echter Short 5146a1d2 vom 08.12.2026 (Einstieg 47.808,41, Stop 48.216,17, Ziel 1 47.196,77, 12:31 UTC).
Orderbuch, Gamma, Kalender, OI und Footprint sind nachgestellt (synthetisch), nur um die Regeln zu prüfen."""
from datetime import datetime, timedelta, timezone

from src.dashboard import signal_akte as sa
from src.dashboard import signal_kontext as sk
from src.dashboard import zonen_urteil as zu

AT = datetime(2026, 12, 8, 12, 31, tzinfo=timezone.utc)
TRADE = {"id": "5146a1d2d531", "richtung": "SHORT", "einstieg": 47808.41, "stop": 48216.17, "risiko": 407.76,
         "ziele": [47196.77, 46585.14], "eroeffnet": "2026-12-08T12:31:00Z"}


def zonen(*waende, alt=timedelta(minutes=1)):
    return {"status": "OK", "walls_as_of": (AT - alt).isoformat(), "walls": list(waende)}


def w(seite, low, qty):
    return {"side": seite, "low": low, "high": low + 50, "qty": qty, "ratio": 6.0, "since_ms": 0}


def test_wand_stand_nach_dem_einstieg_zaehlt_nicht():
    spaeter = zonen(w("bid", 47300, 50), alt=timedelta(minutes=-2))
    out = sk.wand("SHORT", 47808.41, 48216.17, 47196.77, AT, spaeter)
    assert out["status"] == "FEHLT" and "nach dem Einstieg" in out["grund"]
    assert sk.wand("SHORT", 47808.41, 48216.17, 47196.77, AT, zonen(w("bid", 47300, 50), alt=timedelta(0)))["lage"] == "vor_ziel"


def gamma(put=45000.0, call=50000.0, em_low=43528.0, em_high=50655.0, alt=timedelta(minutes=2)):
    return {"as_of": (AT - alt).isoformat(), "analysis_input": {"as_of": (AT - alt).isoformat(), "put_wall": put, "call_wall": call,
                                                                "expected_move_low": em_low, "expected_move_high": em_high}}


def footprint(verkauf=10.0, kauf=5.0, gross=(), stunden=1):
    """5-Minuten-Fenster der letzten Stunde, gleichmäßig; ``gross`` = Blasen (Minuten vor AT, BTC, Seite)."""
    tag = AT.date().isoformat()
    rows = [[(AT - timedelta(minutes=5 * (i + 1))).timestamp(), 47800.0, verkauf, kauf] for i in range(12 * stunden)]
    blasen = [[(AT - timedelta(minutes=m)).timestamp() * 1000, 47900.0, btc, seite] for m, btc, seite in gross]
    return {"bucket_seconds": 300, "days": {tag: rows}, "bubbles": {tag: blasen}}


def test_wand_vor_ziel_und_schutz():
    assert sk.wand("SHORT", 47808.41, 48216.17, 47196.77, AT, zonen(w("bid", 47300, 50)))["lage"] == "vor_ziel"
    assert sk.wand("SHORT", 47808.41, 48216.17, 47196.77, AT, zonen(w("ask", 48000, 70)))["lage"] == "schuetzt_stop"
    assert sk.wand("SHORT", 47808.41, 48216.17, 47196.77, AT, zonen(w("bid", 46000, 77)))["lage"] == "frei"
    assert sk.wand("SHORT", 47808.41, 48216.17, 47196.77, AT, zonen(w("bid", 47300, 50), alt=timedelta(minutes=30)))["status"] == "FEHLT"
    assert sk.wand("LONG", 47000, 46700, 47500, AT, zonen(w("ask", 47200, 40)))["lage"] == "vor_ziel"


def test_gamma():
    assert sk.gamma("SHORT", 47196.77, AT, gamma())["lage"] == "frei"
    assert sk.gamma("SHORT", 44500, AT, gamma())["lage"] == "ziel_hinter_wand"
    assert sk.gamma("SHORT", 44500, AT, gamma(put=44000.0))["lage"] == "frei"
    assert sk.gamma("SHORT", 43000, AT, gamma(put=42000.0))["lage"] == "ziel_ausserhalb_spanne"
    assert sk.gamma("LONG", 50500, AT, gamma())["lage"] == "ziel_hinter_wand"
    assert sk.gamma("SHORT", 47196.77, AT, gamma(alt=timedelta(hours=2)))["status"] == "FEHLT"
    assert sk.gamma("SHORT", 47196.77, AT, None)["status"] == "FEHLT"


def test_termin():
    fomc = {"kind": "FOMC", "label": "FOMC", "time": datetime(2026, 12, 9, 19, tzinfo=timezone.utc)}
    assert sk.termin(AT, [fomc])["lage"] == "ruhig"
    assert sk.termin(datetime(2026, 12, 9, 15, tzinfo=timezone.utc), [fomc]) == {"status": "GEMESSEN", "lage": "vor_termin", "termin": "FOMC", "stunden": 4.0}
    assert sk.termin(datetime(2026, 12, 9, 20, tzinfo=timezone.utc), [fomc])["lage"] == "nach_termin"
    assert sk.termin(AT, None)["status"] == "FEHLT"


def test_delta():
    assert sk.delta("SHORT", AT, footprint(verkauf=10, kauf=5))["lage"] == "mit"
    assert sk.delta("LONG", AT, footprint(verkauf=10, kauf=5))["lage"] == "gegen"
    assert sk.delta("SHORT", AT, footprint(verkauf=10, kauf=10))["lage"] == "neutral"
    luecke = footprint()
    luecke["days"][AT.date().isoformat()] = luecke["days"][AT.date().isoformat()][:5]
    assert sk.delta("SHORT", AT, luecke)["status"] == "FEHLT"


def test_hebel():
    t = AT.timestamp()
    oi = {"points": [[t - 3600 * h, 100.0 + (4 - h) * 0.5] for h in range(6, -1, -1)]}
    out = sk.hebel(AT, oi, {"points": [[t - 3600, 0.00255]]})
    assert out["lage"] == "neue_hebel" and out["funding"] == 0.00255  # +2 % in 4 Stunden
    flach = {"points": [[t - 3600 * h, 100.0] for h in range(6, -1, -1)]}
    assert sk.hebel(AT, flach, None)["lage"] == "flach"
    assert sk.hebel(AT, {"points": [[t - 86400, 100.0]]}, None)["status"] == "FEHLT"


def test_erschoepfung_wie_short_nachanalyse():
    # Käufer drückten 13:00–13:15 (Ortszeit) mit großen Orders, danach versiegt, Delta kippt zu den Verkäufern
    fp = footprint(verkauf=10, kauf=5, gross=[(25, 60.0, 1), (20, 34.0, 1), (5, 10.0, 1)])
    assert sk.erschoepfung("SHORT", AT, fp)["lage"] == "ja"
    fp = footprint(verkauf=10, kauf=5, gross=[(25, 30.0, 1), (5, 30.0, 1)])
    assert sk.erschoepfung("SHORT", AT, fp)["lage"] == "nein"
    assert sk.erschoepfung("SHORT", AT, {"bucket_seconds": 300, "days": {}})["status"] == "FEHLT"


def test_vermerk_aendert_keinen_trade_und_fehler_bleiben_im_punkt():
    vorher = dict(TRADE)
    out = sk.vermerk(TRADE, TRADE["eroeffnet"], {"gamma_zones": zonen(w("bid", 47300, 50)), "gamma": gamma(), "calendar": []},
                     footprint())
    assert TRADE == vorher
    assert out["ruleset"] == sk.RULESET and set(sk.PUNKTE) <= set(out)
    assert out["wand"]["lage"] == "vor_ziel" and out["hebel"]["status"] == "FEHLT"
    kaputt = sk.vermerk(TRADE, TRADE["eroeffnet"], {"gamma_zones": {"walls_as_of": "kein Datum"}}, None)
    assert kaputt["wand"]["status"] == "FEHLT" and kaputt["termin"]["status"] == "FEHLT"
    assert sk.vermerk({"richtung": "SHORT"}, AT, None)["wand"]["grund"] == "Trade unlesbar"
    assert sa.KONTEXT_PUNKTE == sk.PUNKTE


def test_auswertung_zaehlt_kontext_getrennt():
    akte = {"warnungen": [], "footprint": {}, "trend": {}, "kontext": {"wand": {"lage": "vor_ziel"}, "termin": {"lage": "ruhig"}}}
    stand = {"trades": [{"status": "GESCHLOSSEN", "netto_r": 1.5, "akte": akte, "eroeffnet": "2026-12-08T12:31:00Z", "zone": {}}]}
    gruppen = sa.auswertung(stand)["gruppen"]
    assert gruppen["kontext_wand:vor_ziel"]["n"] == 1
    assert gruppen["kontext_gamma:unbekannt"]["n"] == 1
    assert any("Orderbuch-Wand vor Ziel 1" in z for z in sa.text_de({**akte, "aggressiv": {}, "einstieg": {}, "daten": {}}))


def test_zonen_urteil_haengt_vermerk_an(monkeypatch):
    trade = dict(TRADE)
    monkeypatch.setattr(sa, "anlegen", lambda *a, **k: {"ruleset": sa.RULESET})
    zu._akte(trade, {}, None, footprint(), {}, 1.0, None, {"gamma": gamma()})
    assert trade["akte"]["kontext"]["gamma"]["lage"] == "frei"
    ohne = dict(TRADE)
    zu._akte(ohne, {}, None, None, {}, 1.0, None, None)
    assert "kontext" not in ohne["akte"]
