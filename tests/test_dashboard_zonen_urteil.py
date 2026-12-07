from datetime import datetime, timedelta, timezone

from src.dashboard import level_overview as lo
from src.dashboard import zonen_urteil as zu

T0 = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


def besuch(von="unten", kauf=30.0, verkauf=5.0, outcome="abgelehnt", exit_price=47950.0, hoch=48100.0, tief=47900.0):
    return {"opened_at": "2026-12-07T14:30:00Z", "closed_at": "2026-12-07T15:00:00Z", "low": 47990.0, "high": 48020.0,
            "labels": ["1D High", "IB High"], "weight": 6, "strength": "stark", "from": von, "outcome": outcome,
            "exit_price": exit_price, "hoch": hoch, "tief": tief,
            "orderflow": {"kaeufe_gross_btc": kauf, "verkaeufe_gross_btc": verkauf}}


def test_urteil():
    assert zu.urteil(besuch()) == "gescheitert"  # Käufer drückten von unten, Zone hielt
    assert zu.urteil(besuch(kauf=5, verkauf=5)) == "gehalten"
    assert zu.urteil(besuch(outcome="akzeptiert")) == "durchbrochen"
    assert zu.urteil(besuch(von="oben", kauf=1, verkauf=20)) == "gescheitert"
    assert zu.urteil({**besuch(), "orderflow": None}) == "gehalten"


def test_short_nach_gescheiterten_kaeufern_wie_uzis_beispiel():
    t = zu.eroeffnen(besuch())
    assert t["richtung"] == "SHORT" and t["einstieg"] == 47950.0
    assert t["stop"] == round(48100.0 * 1.001, 2)  # hinter dem Hoch des Besuchs plus Puffer
    risk = t["stop"] - 47950.0
    assert t["ziele"] == [round(47950.0 - 1.5 * risk, 2), round(47950.0 - 3 * risk, 2)]
    assert t["zone"]["htf"] is True and t["gescheitert"] == "Käufer"
    assert zu.eroeffnen(besuch(kauf=5, verkauf=5)) is None


def test_mindest_stop():
    t = zu.eroeffnen(besuch(hoch=47951.0))
    assert t["risiko"] == round(47950.0 * zu.MIN_STOP, 2)


def test_ziele_einstand_und_kosten():
    stand = zu.schritt(zu.laden("/nicht/da"), [besuch()], 47950.0, None, T0)
    t = stand["trades"][0]
    z1, z2 = t["ziele"]
    zu.schritt(stand, [], z1, {"high": 47950.0, "low": z1}, T0 + timedelta(minutes=5))
    assert t["ziel_1"] and t["stop_aktiv"] == t["einstieg"]
    zu.schritt(stand, [], z2, {"high": z1, "low": z2}, T0 + timedelta(minutes=9))
    assert t["status"] == "GESCHLOSSEN" and t["grund"] == "ZIEL_2" and t["brutto_r"] == 2.25
    assert t["netto_r"] < 2.25
    b = zu.bilanz(stand)
    assert b["geschlossen"] == 1 and b["urteile"] == {"gescheitert": 1}
    assert any("erst ab 30" in z for z in zu.render(b))


def test_stop_vor_ziel_und_nur_ein_trade_je_richtung():
    stand = zu.schritt(zu.laden("/nicht/da"), [besuch()], 47950.0, None, T0)
    zweiter = {**besuch(), "closed_at": "2026-12-07T15:01:00Z"}
    zu.schritt(stand, [zweiter], 47950.0, None, T0 + timedelta(minutes=1))
    assert stand["trades"][1]["status"] == "UEBERSPRUNGEN"
    t = stand["trades"][0]
    zu.schritt(stand, [], 47950.0, {"high": t["stop"] + 1, "low": t["ziele"][0] - 1}, T0 + timedelta(minutes=2))
    assert t["grund"] == "STOP" and t["netto_r"] < -1


def test_zeitablauf():
    stand = zu.schritt(zu.laden("/nicht/da"), [besuch()], 47950.0, None, T0)
    zu.schritt(stand, [], 47900.0, None, T0 + timedelta(hours=24))
    assert stand["trades"][0]["grund"] == "ZEIT"


def test_track_merkt_hoch_und_tief_des_besuchs():
    zone = {"low": 100.0, "high": 101.0, "labels": ["1D High"], "weight": 3, "strength": "mittel"}
    view = lambda p, here=None: {"price": p, "as_of": "2026-11-12T12:00:00+00:00", "here": here, "pad": 0.5,
                                 "bias": "gemischt"}
    state = lo.track(lo.track(None, view(99.0)), view(100.2, zone))
    state = lo.track(state, view(101.3))
    state = lo.track(state, view(100.1))
    assert state["open"][0]["hoch"] == 101.3 and state["open"][0]["tief"] == 100.1


def test_update_schreibt_neben_das_besuchsprotokoll(tmp_path, monkeypatch):
    watch = tmp_path / "tim_level_watch.json"
    monkeypatch.setattr(lo, "build", lambda *a, **k: {"price": 47950.0, "as_of": "2026-12-07T15:00:00+00:00",
                                                      "here": None, "pad": 10.0, "bias": "gemischt"})
    monkeypatch.setattr(lo, "track", lambda before, view, trades=None: {"visits": [besuch()], "open": []})
    lo.update(watch, {"1m": [{"high": 47960.0, "low": 47940.0}]})
    stand = zu.laden(tmp_path / "tim_zonen_urteil.json")
    assert stand["trades"][0]["richtung"] == "SHORT"
