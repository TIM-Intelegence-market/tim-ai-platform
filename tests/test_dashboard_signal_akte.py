"""Signal-Akte am Referenzfall 08.12.2026 00:33 Uhr (Issue #482).

Besuch und Trade sind die echten Werte aus dem Papier-Tagebuch (tim_zonen_urteil.json / tim_level_watch.json am Mac).
Die Minutenkerzen und Footprint-Zeilen sind nachgestellt (synthetisch), nur um die Regeln der Akte zu prüfen."""
from datetime import datetime, timedelta, timezone

from src.dashboard import signal_akte as sa
from src.dashboard import zonen_urteil as zu

BESUCH = {"opened_at": "2026-12-07T21:07:13Z", "closed_at": "2026-12-07T23:32:20Z", "low": 47300.0, "high": 47575.0,
          "labels": ["1D VAH", "1D High", "1W VWAP"], "weight": 12, "strength": "stark", "pad": 359.42,
          "entry_price": 47672.08, "from": "oben", "left": "oben", "outcome": "abgelehnt", "exit_price": 48050.46,
          "hoch": 47803.88, "tief": 47634.3,
          "orderflow": {"kaeufe_gross_n": 9, "kaeufe_gross_btc": 42.723, "verkaeufe_gross_n": 32, "verkaeufe_gross_btc": 128.581,
                        "kaeufe_btc": 174.988, "verkaeufe_btc": 311.768, "delta_btc": -136.78}}
TRADE = {"id": "0a6ecc5c1a2f", "ruleset": "zonen-urteil/1.1", "richtung": "LONG", "eroeffnet": "2026-12-07T23:32:00Z",
         "einstieg": 47945.6, "stop": 47273.29, "risiko": 672.31, "ziele": [48954.07, 49962.53], "status": "OFFEN",
         "ziel_1": None, "stop_aktiv": 47273.29}
T = datetime(2026, 12, 7, 21, 7, tzinfo=timezone.utc)


def kerze(t, hoch, tief, schluss):
    return {"open_time": t, "high": hoch, "low": tief, "close": schluss}


def kerzen_im_besuch():
    """Nachgestellt: der Besuch fällt bis 47.320 (Docht in der Zone, wie der Stop 47.273 zeigt) und steigt dann."""
    out = [kerze(T + timedelta(minutes=i), 47700, 47640, 47670) for i in range(90)]
    out.append(kerze(T + timedelta(minutes=90), 47660, 47320.3, 47500))  # äußerster Punkt 22:37 UTC
    out += [kerze(T + timedelta(minutes=i), 47900, 47700, 47850) for i in range(91, 144)]
    out.append(kerze(datetime(2026, 12, 7, 23, 31, tzinfo=timezone.utc), 47960, 47930, 47945.6))
    return out


def footprint(verkauf_treppe=False):
    """Footprint-Zeilen [Fenster, Stufe, Verkäufe, Käufe]; 5-Minuten-Fenster, Stufen zu 10 USDT."""
    tag, rows = "2026-12-07", []
    for i in range(29):  # 21:10 .. 23:30 UTC, lückenlos
        start = (T + timedelta(minutes=3 + 5 * i)).timestamp()
        for k in range(5):
            stufe = 47400 + 10 * k
            rows.append([start, stufe, 3.0, 3.0])
    letzt = (T + timedelta(minutes=3 + 5 * 27)).timestamp()  # letztes ganzes Fenster vor dem Urteil
    if verkauf_treppe:  # drückende Verkäufer mit einer Treppe im letzten Drittel
        rows += [[letzt, 47500 + 10 * k, 30.0, 1.0] for k in range(5)]
    else:  # Käufer übernehmen im letzten Drittel
        rows += [[letzt, 47500 + 10 * k, 1.0, 30.0] for k in range(5)]
    return {"bucket_seconds": 300, "days": {tag: rows}, "bubbles": {}}


def akte(**kw):
    return sa.anlegen(BESUCH, TRADE, kerzen_im_besuch(), kw.get("trades", footprint()), kw.get("stand"), kw.get("alter", 20))


def test_begruendung_referenzfall():
    a = akte()
    assert a["these"] == "Verkäufer gescheitert" and a["richtung"] == "LONG"
    assert a["aggressiv"]["druck_gross_btc"] == 128.6 and a["aggressiv"]["gegen_gross_btc"] == 42.7
    assert a["aggressiv"]["verhaeltnis"] == 3.01 and a["aggressiv"]["druck_gesamt_btc"] == 311.8
    assert a["einstieg"]["abstand_zone_punkte"] == 370.6 and a["einstieg"]["stop_pct"] == 1.4
    assert a["reaktion"]["extrem"] == 47320.3 and a["reaktion"]["durch_die_zone"] is False
    assert a["zeit"]["extrem"] == "2026-12-07T22:37:00Z" and a["zeit"]["verzug_extrem_bis_einstieg_min"] == 54
    assert {"SPAETER_EINSTIEG", "WEITER_STOP", "DUENNES_VOLUMEN"} <= set(a["warnungen"])
    assert a["orderbuch"]["status"] == "NICHT_GEMESSEN" and "Orderbuch" in a["daten"]["fehlend"]
    assert a["historie"]["aussage"] == "zu wenig Fälle"


def test_footprint_bestaetigt_oder_widerlegt():
    assert akte()["footprint"]["urteil"] == "bestaetigt"
    a = akte(trades=footprint(verkauf_treppe=True))
    assert a["footprint"]["urteil"] == "widerlegt" and "FOOTPRINT_WIDERSPRICHT" in a["warnungen"]
    assert sa.anlegen(BESUCH, TRADE, kerzen_im_besuch(), None, None, 20)["footprint"]["status"] == "KEINE_DATEN"


def test_alter_kurs_und_luecken_werden_benannt():
    a = akte(alter=600, trades={"bucket_seconds": 300, "days": {"2026-12-07": footprint()["days"]["2026-12-07"][:20]}})
    assert "ALTER_KURS" in a["warnungen"] and "LUECKE_ORDERFLOW" in a["warnungen"]
    assert a["daten"]["status"] == "LUECKENHAFT"


def test_wirkung_je_btc_gegen_den_markt():
    a = akte()
    assert a["reaktion"]["punkte_je_100_btc_zone"] == round((47672.08 - 47320.3) / 311.8 * 100, 1)
    assert a["reaktion"]["wirkung_verhaeltnis"] is not None


def folge(minuten, schluss, start=datetime(2026, 12, 7, 23, 32, tzinfo=timezone.utc)):
    return kerze(start + timedelta(minutes=minuten), schluss + 5, schluss - 5, schluss)


def druck_flow(verkauf_gross, kauf_gross, minuten_ende):
    """Große Orders in den 15 Minuten vor der Rückkehr in die Zone."""
    ms = (datetime(2026, 12, 7, 23, 32, tzinfo=timezone.utc) + timedelta(minutes=minuten_ende - 3)).timestamp() * 1000
    fenster = (datetime(2026, 12, 7, 23, 32, tzinfo=timezone.utc) + timedelta(minutes=minuten_ende - 10)).timestamp()
    zeilen = [[fenster, 47600, 2.0 * verkauf_gross, 2.0 * kauf_gross]]  # Delta in Richtung der größeren Seite
    return {"bucket_seconds": 300, "days": {"2026-12-07": zeilen},
            "bubbles": {"2026-12-07": [[ms, 47600, verkauf_gross, -1], [ms, 47600, kauf_gross, 1]]}}


def test_verlauf_wackelt_dann_ungueltig_vor_dem_stop():
    a = akte()
    trade = dict(TRADE)
    pfad = [folge(i, 47900 - 10 * i) for i in range(20)] + [folge(20, 47500)]  # 23:53 UTC zurück in der Zone
    sa.verfolgen(a, trade, pfad, druck_flow(80, 10, 21), datetime(2026, 12, 7, 23, 54, tzinfo=timezone.utc))
    assert a["zustand"] == "WACKELT"
    rein = next(e for e in a["verlauf"] if e["ereignis"] == "ZURUECK_IN_ZONE")
    assert rein["erneuter_druck"] is True and rein["zeit"] == "2026-12-07T23:53:00Z"
    sa.verfolgen(a, trade, pfad + [folge(21, 47330)], None, datetime(2026, 12, 7, 23, 55, tzinfo=timezone.utc))
    assert a["zustand"] == "WACKELT"  # noch über dem äußersten Punkt 47.320
    sa.verfolgen(a, trade, pfad + [folge(21, 47330), folge(22, 47290)], None, datetime(2026, 12, 7, 23, 56, tzinfo=timezone.utc))
    ende = a["verlauf"][-1]
    assert a["zustand"] == "UNGUELTIG" and ende["ereignis"] == "UNGUELTIG"
    assert ende["schatten_r"] == round((47290 - 47945.6) / 672.31, 2) and ende["schatten_r"] > -1  # vor dem Stop


def test_retest_ohne_druck_wackelt_nicht_und_ende_kommt_vom_trade():
    a = akte()
    trade = dict(TRADE)
    pfad = [folge(0, 47800), folge(1, 47500), folge(2, 47700)]
    sa.verfolgen(a, trade, pfad, druck_flow(5, 40, 2), datetime(2026, 12, 7, 23, 36, tzinfo=timezone.utc))
    assert a["zustand"] == "AKTIV" and a["verlauf"][-1]["ereignis"] == "ZURUECK_IN_ZONE"
    trade.update(status="GESCHLOSSEN", geschlossen="2026-12-08T00:22:00Z", ausstieg=47273.29, grund="STOP", netto_r=-1.1)
    sa.verfolgen(a, trade, pfad, None, datetime(2026, 12, 8, 0, 30, tzinfo=timezone.utc))
    assert a["ergebnis"] == {"grund": "STOP", "netto_r": -1.1}
    assert sum(1 for e in a["verlauf"] if e["ereignis"] == "ENDE") == 1


def test_texte():
    a = akte()
    en = "\n".join(sa.text_en(a))
    assert "late entry" in en and "Order book" in en and "too few" in en
    assert "These: Verkäufer gescheitert" in sa.text_de(a)[0]


def test_zonen_urteil_haengt_die_akte_an_und_blockt_veralteten_kurs():
    at = datetime(2026, 12, 7, 23, 33, tzinfo=timezone.utc)
    stand = {**zu._leer(), "seit": "2026-12-07T00:00:00Z"}
    kerzen = kerzen_im_besuch()
    s = zu.schritt(stand, [BESUCH], 47945.6, kerzen, at, footprint())
    t = s["trades"][-1]
    # 1.3: 0,55 R neben der Zone und nur 129 BTC große Verkäufe → nur Beobachtung, gleiche Preise, kein Trade
    assert t["status"] == "BEOBACHTUNG" and t["ruleset"] == "zonen-urteil/1.3"
    assert "später Einstieg" in t["grund"] and "dünnes Volumen" in t["grund"]
    assert t["akte"]["these"] == "Verkäufer gescheitert" and t["einstieg_verzug_s"] == -20
    # derselbe Besuch, aber der frische Kurs steht noch in der Zone: kein Trade
    besuch = {**BESUCH, "closed_at": "2026-12-07T23:40:00Z"}
    alt = kerzen + [kerze(datetime(2026, 12, 7, 23, 38, tzinfo=timezone.utc), 47600, 47550, 47560)]
    s2 = zu.schritt({**zu._leer(), "seit": "2026-12-07T00:00:00Z"}, [besuch], 47560, alt,
                    datetime(2026, 12, 7, 23, 40, tzinfo=timezone.utc))
    assert s2["trades"][-1]["status"] == "UEBERSPRUNGEN" and "bestätigt" in s2["trades"][-1]["grund"]
    s3 = zu.schritt({**zu._leer(), "seit": "2026-12-07T00:00:00Z"}, [BESUCH], 47945.6, kerzen, at, None, kurs_veraltet=True)
    assert s3["trades"][-1]["status"] == "UEBERSPRUNGEN" and "veraltet" in s3["trades"][-1]["grund"]


def test_auswertung_zaehlt_nur():
    a = akte()
    a["verlauf"].append({"zeit": "2026-12-07T23:56:00Z", "ereignis": "UNGUELTIG", "kurs": 47290, "schatten_r": -0.98})
    a["zustand"] = "UNGUELTIG"
    stand = {"trades": [{**TRADE, "status": "GESCHLOSSEN", "netto_r": -1.1, "akte": a},
                        {**TRADE, "status": "UEBERSPRUNGEN", "akte": a},
                        {**TRADE, "status": "BEOBACHTET", "netto_r": 0.5, "akte": a, "schwaechen": ["SPAETER_EINSTIEG"]}]}
    out = sa.auswertung(stand)
    assert out["alle"]["n"] == 1 and out["alle"]["auswertbar"] is False
    assert out["gruppen"]["warnung:SPAETER_EINSTIEG"]["n"] == 1
    # Beobachtungen zählen mit, der Zustand nach dem Einstieg nicht (P41)
    assert out["beobachtet"]["n"] == 1 and out["beobachtet"]["abstand_zu_alle_r"] == 1.6
    assert out["gruppen"]["beobachtet:SPAETER_EINSTIEG"]["n"] == 1
    assert not any(k.startswith("zustand:") for k in out["gruppen"])
    assert out["mehrfachtest_schwelle"] < 0.05
    assert out["schatten"] == {"n": 1, "echt_r": -1.1, "bei_ungueltig_r": -0.98}


def test_short_gespiegelt():
    besuch = {**BESUCH, "from": "unten", "left": "unten", "low": 48000.0, "high": 48266.67, "hoch": 48400.0, "tief": 47900.0,
              "entry_price": 47950.0, "exit_price": 47600.0,
              "orderflow": {"kaeufe_gross_btc": 300.0, "verkaeufe_gross_btc": 50.0, "kaeufe_btc": 600.0, "verkaeufe_btc": 400.0, "delta_btc": 200.0}}
    trade = {**TRADE, "richtung": "SHORT", "einstieg": 47600.0, "stop": 48448.4, "risiko": 848.4, "ziele": [46327.4, 45054.8]}
    a = sa.anlegen(besuch, trade, [], None, None, 20)
    assert a["these"] == "Käufer gescheitert" and a["aggressiv"]["druck_gross_btc"] == 300.0
    assert a["reaktion"]["extrem"] == 48400.0 and a["einstieg"]["abstand_zone_punkte"] == 400.0
    start = datetime(2026, 12, 7, 23, 32, tzinfo=timezone.utc)
    pfad = [folge(0, 47700, start), folge(1, 48100, start), folge(2, 47900, start), folge(3, 48410, start)]
    sa.verfolgen(a, trade, pfad, None, start + timedelta(minutes=4))
    assert [e["ereignis"] for e in a["verlauf"]][-2:] == ["ZURUECK_IN_ZONE", "UNGUELTIG"]


def test_ende_bestaetigt():
    assert zu.ende_bestaetigt(BESUCH, 47945.6) and not zu.ende_bestaetigt(BESUCH, 47930.0)
    unten = {**BESUCH, "left": "unten"}
    assert zu.ende_bestaetigt(unten, 46900.0) and not zu.ende_bestaetigt(unten, 47000.0)
    assert zu.ende_bestaetigt({k: v for k, v in BESUCH.items() if k != "pad"}, 47500.0)  # alte Protokolle ohne Puffer


def test_ziel_und_ende_nur_einmal_und_zeitlich_sortiert():
    a = akte()
    trade = {**TRADE, "ziel_1": "2026-12-07T23:40:00Z"}
    pfad = [folge(i, 47900, datetime(2026, 12, 7, 23, 32, tzinfo=timezone.utc)) for i in range(20)]
    for minute in (45, 50, 55):
        sa.verfolgen(a, trade, pfad, None, datetime(2026, 12, 7, 23, minute, tzinfo=timezone.utc))
    zeiten = [e["zeit"] for e in a["verlauf"]]
    assert zeiten == sorted(zeiten) and sum(1 for e in a["verlauf"] if e["ereignis"] == "ZIEL_1") == 1


def test_trend_vermerk_nur_beschreibend():
    # Tagestrend: 25 fallende Tagesschlüsse -> AB; 4h zu wenig Kerzen -> UNBEKANNT
    tage = [{"close": 60000.0 - 500 * i} for i in range(25)]
    viertel = [{"close": 40000.0 + 10 * i} for i in range(70)]  # 15m steigend: 5m-EMA200-Näherung AUF
    t = sa.trend({"1d": tage, "4h": [{"close": 1.0}] * 10, "15m": viertel})
    assert t["tag"]["richtung"] == "AB" and t["h4"]["richtung"] == "UNBEKANNT" and t["m5"]["richtung"] == "AUF"
    a = sa.anlegen(BESUCH, TRADE, [], None, None, 20, t)  # TRADE ist LONG: gegen den Tagestrend
    assert a["trend"]["tag_lage"] == "gegen" and a["trend"]["h4_lage"] == "unbekannt" and a["trend"]["m5_lage"] == "mit"
    assert any("AGAINST" in z for z in sa.text_en(a))
    stand = {"trades": [{**TRADE, "status": "GESCHLOSSEN", "netto_r": -1.1, "akte": a}]}
    gruppen = sa.auswertung(stand)["gruppen"]
    assert gruppen["trend_tag:gegen"]["n"] == 1 and gruppen["trend_h4:unbekannt"]["n"] == 1
    assert sa.anlegen(BESUCH, TRADE, [], None, None, 20)["trend"] == {"tag_lage": "unbekannt", "h4_lage": "unbekannt", "m5_lage": "unbekannt"}


def test_footprint_auch_wenn_der_kurs_die_zone_vor_dem_urteil_verlassen_hat():
    """Fall 09.12.2026 (beide Meldungen): Handel im Band nur in der ersten Hälfte, danach lag der Kurs über der Zone.
    Bis 1.1 hieß das "Footprint: no data", weil im letzten Zeitdrittel kein Fenster Handel im Band hatte."""
    tag, rows = "2026-12-07", []
    for i in range(14):  # 21:10 .. 22:15 UTC im Band, danach nur über der Zone (außerhalb des Bandes)
        start = (T + timedelta(minutes=3 + 5 * i)).timestamp()
        rows += [[start, 47400 + 10 * k, 1.0 if i >= 10 else 3.0, 30.0 if i >= 10 else 3.0] for k in range(5)]
    for i in range(14, 29):
        start = (T + timedelta(minutes=3 + 5 * i)).timestamp()
        rows += [[start, 47700 + 10 * k, 3.0, 3.0] for k in range(5)]
    a = akte(trades={"bucket_seconds": 300, "days": {tag: rows}, "bubbles": {}})
    assert a["footprint"]["status"] == "GEMESSEN" and a["footprint"]["urteil"] == "bestaetigt"
    assert a["footprint"]["fenster"] == 14 and a["footprint"]["fenster_hinten"] == 5
    assert "Footprint" not in a["daten"]["fehlend"]
    assert any(z.startswith("Footprint (last third)") for z in sa.text_en(a))


def test_orderbuch_zeile_und_nachtrag_fuer_den_wecker():
    a = akte()
    assert "follow-up" in next(z for z in sa.text_en(a) if z.startswith("Order book"))
    assert sa.nachtrag_en(a) == []
    sa.mit_orderbuch(a, {"status": "GEMESSEN", "wort": "nachgelegt", "ausgefuehrt_btc": 1777.21, "entfernt_btc": 86832.09,
                         "nachgelegt_btc": 88250.91})
    zeilen = sa.nachtrag_en(a)
    assert zeilen[0].startswith("Order book (bids in zone): executed 1777.21 BTC") and "refilled" in zeilen[0]
    assert "Order book" not in ", ".join(a["daten"]["fehlend"])
    b = akte()
    sa.mit_orderbuch(b, {"status": "LUECKENHAFT", "grund": "Buch nur 0 % der Besuchszeit synchron"})
    assert sa.nachtrag_en(b)[0] == "Order book: not usable, the recorded book had gaps during the visit."
