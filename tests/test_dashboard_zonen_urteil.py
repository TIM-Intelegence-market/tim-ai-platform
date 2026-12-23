from datetime import datetime, timedelta, timezone

from src.dashboard import level_overview as lo
from src.dashboard import zonen_urteil as zu

T0 = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


def besuch(von="unten", kauf=400.0, verkauf=5.0, outcome="abgelehnt", exit_price=47950.0, hoch=48100.0, tief=47900.0):
    return {"opened_at": "2026-12-07T14:30:00Z", "closed_at": "2026-12-07T15:00:00Z", "low": 47990.0, "high": 48020.0,
            "labels": ["1D High", "IB High"], "weight": 6, "strength": "stark", "from": von, "outcome": outcome,
            "exit_price": exit_price, "hoch": hoch, "tief": tief,
            "orderflow": {"kaeufe_gross_btc": kauf, "verkaeufe_gross_btc": verkauf}}


def test_urteil():
    assert zu.urteil(besuch()) == "gescheitert"  # Käufer drückten von unten, Zone hielt
    assert zu.urteil(besuch(kauf=5, verkauf=5)) == "gehalten"
    assert zu.urteil(besuch(outcome="akzeptiert")) == "durchbrochen"
    assert zu.urteil(besuch(von="oben", kauf=1, verkauf=20)) == "gescheitert"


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


def kerze(minuten, hoch, tief, schluss=None):
    return {"open_time": T0 + timedelta(minutes=minuten), "high": hoch, "low": tief,
            "close": schluss if schluss is not None else (hoch + tief) / 2}


EINSTIEG = [kerze(-1, 47955.0, 47945.0, 47950.0)]  # letzte geschlossene Minute vor dem Schritt


def offen(b=None):
    return zu.schritt(zu.laden("/nicht/da"), [b or besuch()], 47950.0, EINSTIEG, T0)


def test_ziele_einstand_und_kosten():
    stand = offen()
    t = stand["trades"][0]
    z1, z2 = t["ziele"]
    zu.schritt(stand, [], z1, [kerze(1, 47950.0, z1)], T0 + timedelta(minutes=5))
    assert t["ziel_1"] and t["stop_aktiv"] == t["einstieg"]
    zu.schritt(stand, [], z2, [kerze(1, 47950.0, z1), kerze(5, z1, z2)], T0 + timedelta(minutes=9))
    assert t["status"] == "GESCHLOSSEN" and t["grund"] == "ZIEL_2" and t["brutto_r"] == 2.25
    assert t["netto_r"] < 2.25
    b = zu.bilanz(stand)
    assert b["geschlossen"] == 1 and b["urteile"] == {"gescheitert": 1}
    assert any("erst ab 30" in z for z in zu.render(b))


def test_einstand_nach_ziel_1():
    stand = offen()
    t = stand["trades"][0]
    zu.schritt(stand, [], t["ziele"][0], [kerze(1, 47950.0, t["ziele"][0])], T0 + timedelta(minutes=3))
    zu.schritt(stand, [], 47960.0, [kerze(3, 47960.0, 47900.0)], T0 + timedelta(minutes=5))
    assert t["grund"] == "EINSTAND" and t["brutto_r"] == 0.75


def test_zeitablauf_nach_ziel_1():
    stand = offen()
    t = stand["trades"][0]
    zu.schritt(stand, [], t["ziele"][0], [kerze(1, 47950.0, t["ziele"][0])], T0 + timedelta(minutes=3))
    spaet = kerze(24 * 60, t["ziele"][0], t["ziele"][0] - 2, t["ziele"][0] - 1)
    zu.schritt(stand, [], 0.0, [spaet], T0 + timedelta(hours=24, minutes=1))
    assert t["grund"] == "ZEIT" and t["brutto_r"] > 1.5


def test_long_von_oben():
    t = zu.eroeffnen(besuch(von="oben", kauf=1, verkauf=20, exit_price=48050.0, tief=47900.0))
    assert t["richtung"] == "LONG" and t["stop"] == round(47900.0 * 0.999, 2)
    assert t["ziele"][0] > 48050.0 and t["gescheitert"] == "Verkäufer"


def test_kerze_vor_dem_einstieg_zaehlt_nicht():
    stand = offen()
    t = stand["trades"][0]
    # Docht über dem Stop, aber die Kerze begann vor dem Einstieg: kein Blick zurück
    zu.schritt(stand, [], 47950.0, [kerze(-1, t["stop"] + 50, 47940.0)], T0 + timedelta(minutes=2))
    assert t["status"] == "OFFEN"
    # noch laufende Kerze zählt erst, wenn sie geschlossen ist
    zu.schritt(stand, [], 47950.0, [kerze(2, t["stop"] + 50, 47940.0)], T0 + timedelta(minutes=2, seconds=30))
    assert t["status"] == "OFFEN"
    zu.schritt(stand, [], 47950.0, [kerze(2, t["stop"] + 50, 47940.0)], T0 + timedelta(minutes=3, seconds=5))
    assert t["grund"] == "STOP"


def test_luecke_zwischen_schritten_wird_nachgeholt():
    stand = offen()
    t = stand["trades"][0]
    kerzen = [kerze(m, 47960.0, 47940.0) for m in range(1, 10)]
    kerzen[4] = kerze(5, t["stop"] + 1, 47940.0)  # Stop nur zwischen zwei Schritten berührt
    zu.schritt(stand, [], 47950.0, kerzen, T0 + timedelta(minutes=10))
    assert t["grund"] == "STOP"


def test_docht_im_besuch_setzt_den_stop():
    lst = zu._kerzen([{"open_time": "2026-12-07T14:40:00Z", "high": 48300.0, "low": 47990.0, "close": 48000.0}])
    t = zu.eroeffnen(zu.mit_dochten(besuch(), lst))
    assert t["stop"] == round(48300.0 * 1.001, 2)


def test_stop_vor_ziel_und_nur_ein_trade_je_richtung():
    stand = offen()
    zweiter = {**besuch(), "closed_at": "2026-12-07T15:01:00Z"}
    zu.schritt(stand, [zweiter], 47950.0, [kerze(0, 47955.0, 47945.0, 47950.0)], T0 + timedelta(minutes=1))
    assert stand["trades"][1]["status"] == "UEBERSPRUNGEN"
    t = stand["trades"][0]
    zu.schritt(stand, [], 47950.0, [kerze(1, t["stop"] + 1, t["ziele"][0] - 1)], T0 + timedelta(minutes=2))
    assert t["grund"] == "STOP" and t["netto_r"] < -1


def test_derselbe_besuch_zaehlt_nur_einmal():
    stand = offen()
    zu.schritt(stand, [besuch()], 47950.0, EINSTIEG, T0 + timedelta(minutes=1))
    assert stand["urteile"] == {"gescheitert": 1} and len(stand["trades"]) == 1


def test_ohne_orderflow_kein_trade():
    assert zu.urteil({**besuch(), "orderflow": None}) == "ohne_daten"
    assert zu.eroeffnen({**besuch(), "orderflow": None}) is None


def test_zeitablauf():
    stand = offen()
    zu.schritt(stand, [], 47900.0, [kerze(24 * 60, 47960.0, 47890.0, 47900.0)], T0 + timedelta(hours=24, minutes=1))
    assert stand["trades"][0]["grund"] == "ZEIT" and stand["trades"][0]["ausstieg"] == 47900.0


def test_ohne_kerzen_schliesst_erst_nach_der_frist():
    stand = offen()
    zu.schritt(stand, [], 47900.0, None, T0 + timedelta(hours=24))
    assert stand["trades"][0]["status"] == "OFFEN"
    zu.schritt(stand, [], 47900.0, None, T0 + timedelta(hours=25))
    assert stand["trades"][0]["grund"] == "ZEIT"


def test_einstieg_zum_frischen_minutenkurs_nicht_zum_alten_30m_schluss():
    # 30m-Kerze schloss bei 47 950, bis zum Schritt lief der Kurs auf 47 990: gebucht wird 47 990
    kerzen = [kerze(-2, 47960.0, 47940.0, 47950.0), kerze(-1, 47995.0, 47950.0, 47990.0)]
    stand = zu.schritt(zu.laden("/nicht/da"), [besuch()], 47950.0, kerzen, T0)
    t = stand["trades"][0]
    assert t["einstieg"] == 47990.0 and t["eroeffnet"] == "2026-12-07T15:00:00Z" and t["signal_kurs"] == 47950.0


def test_ohne_frischen_minutenkurs_kein_trade():
    alt = [kerze(-10, 47955.0, 47945.0, 47950.0)]
    stand = zu.schritt(zu.laden("/nicht/da"), [besuch()], 47950.0, alt, T0)
    assert stand["trades"][0]["status"] == "UEBERSPRUNGEN" and zu.bilanz(stand)["offen"] == 0


def test_kaputte_datei_wird_gesichert(tmp_path):
    ziel = tmp_path / "tim_zonen_urteil.json"
    ziel.write_text("{kaputt", encoding="utf-8")
    assert zu.laden(ziel)["trades"] == []
    assert list(tmp_path.glob("tim_zonen_urteil.json.*.bak"))
    ziel.write_text('{"schema": "x"}', encoding="utf-8")
    assert zu.laden(ziel)["verarbeitet"] == []


def test_track_merkt_hoch_und_tief_des_besuchs():
    zone = {"low": 100.0, "high": 101.0, "labels": ["1D High"], "weight": 3, "strength": "mittel"}
    view = lambda p, here=None: {"price": p, "as_of": "2026-11-12T12:00:00+00:00", "here": here, "pad": 0.5,
                                 "bias": "gemischt"}
    state = lo.track(lo.track(None, view(99.0)), view(100.2, zone))
    state = lo.track(state, view(101.3))
    state = lo.track(state, view(100.1))
    assert state["open"][0]["hoch"] == 101.3 and state["open"][0]["tief"] == 100.1


def _update(tmp_path, monkeypatch, as_of, visits, fail=False):
    watch = tmp_path / "tim_level_watch.json"
    monkeypatch.setattr(lo, "build", lambda *a, **k: {"price": 47950.0, "as_of": as_of, "here": None, "pad": 10.0,
                                                      "bias": "gemischt"})
    monkeypatch.setattr(lo, "track", lambda before, view, trades=None, minutes=None: {"visits": visits, "open": []})
    if fail:
        monkeypatch.setattr(zu, "schritt", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("kaputt")))
    lo.update(watch, {"1m": [{"open_time": "2026-12-07T14:58:00Z", "high": 47960.0, "low": 47940.0, "close": 47950.0}]})
    return zu.laden(tmp_path / "tim_zonen_urteil.json")


def test_update_schreibt_neben_das_besuchsprotokoll(tmp_path, monkeypatch):
    alt = {**besuch(), "opened_at": "2026-12-07T10:00:00Z", "closed_at": "2026-12-07T10:30:00Z"}
    stand = _update(tmp_path, monkeypatch, "2026-12-07T14:59:00+00:00", [alt])
    assert stand["seit"] and stand["trades"] == []  # erster Lauf: alte Besuche zählen nicht
    stand = _update(tmp_path, monkeypatch, "2026-12-07T15:00:00+00:00", [alt, besuch()])
    assert [t["richtung"] for t in stand["trades"]] == ["SHORT"]
    stand = _update(tmp_path, monkeypatch, "2026-12-07T15:01:00+00:00", [alt, besuch()])
    assert stand["urteile"] == {"gescheitert": 1}  # derselbe Besuch nicht doppelt


def test_ausgefallener_schritt_wird_nachgeholt(tmp_path, monkeypatch):
    _update(tmp_path, monkeypatch, "2026-12-07T14:59:00+00:00", [])
    with monkeypatch.context() as m:
        _update(tmp_path, m, "2026-12-07T15:00:00+00:00", [besuch()], fail=True)
    assert (tmp_path / "tim_level_watch.json").is_file()  # Besuchsprotokoll trotzdem gespeichert
    stand = _update(tmp_path, monkeypatch, "2026-12-07T15:01:00+00:00", [besuch()])
    assert len(stand["trades"]) == 1


def test_spaeter_einstieg_oder_duennes_volumen_nur_beobachtung():
    stand = {**zu._leer(), "seit": "2026-12-07T00:00:00Z"}
    schwach = besuch(kauf=120.0, verkauf=5.0)  # unter 300 BTC große Käufe
    s = zu.schritt(stand, [schwach], 47950.0, EINSTIEG, T0)
    t = s["trades"][-1]
    assert t["status"] == "BEOBACHTUNG" and "dünnes Volumen" in t["grund"] and t["schwaechen"] == ["DUENNES_VOLUMEN"]
    # je Richtung nur eine laufende Beobachtung (P41: sonst zählt dieselbe Bewegung im Schatten mehrfach)
    zweiter = {**schwach, "opened_at": "2026-12-07T15:01:00Z", "closed_at": "2026-12-07T15:00:30Z"}
    s = zu.schritt(s, [zweiter], 47950.0, EINSTIEG, T0)
    assert s["trades"][-1]["status"] == "UEBERSPRUNGEN" and "Beobachtung" in s["trades"][-1]["grund"]
    s["trades"].pop()
    spaet = {**besuch(), "low": 48100.0, "high": 48200.0, "hoch": 48300.0}  # Einstieg 150 Punkte unter der Zone
    assert zu.schwaechen(spaet, zu.eroeffnen({**spaet, "exit_price": 47950.0}))[0].startswith("später Einstieg")
    # die Beobachtung läuft weiter wie ein Trade und endet als BEOBACHTET, getrennt von der Bilanz
    stop = kerze(1, t["stop"] + 10, 47940.0)
    zu.schritt(s, [], 47950.0, EINSTIEG + [stop], T0 + timedelta(minutes=3))
    assert t["status"] == "BEOBACHTET" and t["grund"] == "STOP"
    b = zu.bilanz(s)
    assert b["geschlossen"] == 0 and b["beobachtet"] == 1 and b["beobachtet_summe_r"] == round(t["netto_r"], 2)
    assert b["beobachtet_je_grund_r"]["DUENNES_VOLUMEN"] == round(t["netto_r"], 2)
    assert any("Nur beobachtet" in zeile for zeile in zu.render(b))
    # ein starker Fall bleibt ein Trade
    assert zu.schritt({**zu._leer(), "seit": "2026-12-07T00:00:00Z"}, [besuch()], 47950.0, EINSTIEG, T0)["trades"][-1]["status"] == "OFFEN"


def test_band_14_zaehlt_orders_neben_der_zone():
    # 1.4: die Level-Übersicht schreibt orderflow_band mit; das Urteil zählt das Band, nicht nur die schmale Zone
    eng = besuch(kauf=0.0, verkauf=0.0)
    assert zu.urteil(eng) == "gehalten"
    mit = {**eng, "band": 120.0, "orderflow_band": {"kaeufe_gross_btc": 400.0, "verkaeufe_gross_btc": 5.0}}
    assert zu.urteil(zu.mit_band(mit)) == "gescheitert"
    stand = zu.schritt(zu.laden("/nicht/da"), [mit], 47950.0, EINSTIEG, T0)
    t = stand["trades"][0]
    assert t["ruleset"] == "zonen-urteil/1.4" and t["band"] == 120.0
    assert t["grosse_orders_btc"]["kaeufe"] == 400.0
    # Band-Schlüssel da, aber ohne Daten = ohne_daten; ältere Besuche ohne Schlüssel unverändert
    assert zu.urteil(zu.mit_band({**eng, "orderflow_band": None})) == "ohne_daten"
    assert zu.mit_band(eng) is eng


def test_level_watch_13_schreibt_band():
    ms = lambda m: (T0 - timedelta(minutes=m)).timestamp() * 1000
    store = {"bubbles": {"2026-12-07": [[ms(10), 48080.0, 50.0, 1], [ms(10), 48005.0, 7.0, 1]]}, "days": {}}
    state = {"open": [{"opened_at": "2026-12-07T14:30:00Z", "low": 47990.0, "high": 48020.0, "labels": ["x"], "weight": 6,
                       "strength": "stark", "pad": 30.0, "entry_price": 48000.0, "from": "unten", "absorption": False,
                       "bias": "", "hoch": 48090.0, "tief": 47990.0}], "visits": []}
    view = {"as_of": T0.isoformat(), "price": 47900.0, "here": None, "pad": 30.0, "bias": ""}
    perp = {"bubbles": {"2026-12-07": [[ms(10), 48000.0, 600.0, 1], [ms(10), 47950.0, 40.0, -1]]}, "days": {}}
    out = lo.track(state, view, trades=store, perp=perp)
    v = out["visits"][0]
    assert v["orderflow_perp"]["kaeufe_gross_btc"] == 600.0 and v["orderflow_perp_band"]["verkaeufe_gross_btc"] == 40.0
    t = zu.eroeffnen(zu.mit_band({**v, "exit_price": 47900.0, "outcome": "abgelehnt", "geprueft": True}))  # track ran without minutes
    assert t["perp_btc"]["zone"] == {"kaeufe": 600.0, "verkaeufe": 0.0}
    assert "orderflow_perp" not in lo.track(state, view, trades=store)["visits"][0]
    assert v["band"] == 120.0
    assert v["orderflow"]["kaeufe_gross_btc"] == 7.0  # schmal wie bisher
    assert v["orderflow_band"]["kaeufe_gross_btc"] == 57.0
