import json

import pytest

from src.research_lab.gehirn import __main__ as cli
from src.research_lab.gehirn import paket as pk
from src.research_lab.gehirn import papier, urteil

T0 = 1_797_300_000.0
KURS = 45_050.0


def chart(tf="1m", sek=60, last=KURS, drawings=(), bubbles=(), kerzen=None):
    kerzen = kerzen or [{"time": T0 - (30 - i) * sek, "open": last, "high": last + 20, "low": last - 20, "close": last,
                         "volume": 1.0, "closed": True} for i in range(30)]
    return {"timeframe": tf, "interval_seconds": sek, "last": last, "candles": kerzen, "drawings": list(drawings),
            "bubbles": {"items": list(bubbles)}, "notes": ["Anzeige, kein Signal"]}


NACHT = [{"group": "gamma_ob", "label": "Gamma-Zone Put Wall", "price": 45000.0, "band": [44980.0, 45020.0]},
         {"group": "liq", "label": "Liq unten", "price": 44990.0},
         {"group": "week", "label": "1W Low", "price": 45030.0},
         {"group": "gamma", "label": "Opt Call Wall alt", "price": 45010.0, "past": True},
         {"group": "structure", "label": "BOS alt", "price": 45015.0, "finished": True},
         {"group": "gamma", "label": "Opt Put Wall", "price": 45000.0},
         {"group": "day", "label": "1D Low", "price": 45025.0},
         {"group": "day", "label": "1D High", "price": 48800.0},
         {"group": "depth", "label": "nur Anzeige", "price": 45000.0}]
TIEFE = {"walls": [{"side": "bid", "price": 45000.0, "qty": 177.0}, {"side": "ask", "price": 46000.0, "qty": 57.3}]}


def test_zonen_buendeln_alle_arten_an_einem_preis():
    paket = pk.bauen({"4h": chart("4h", 14400, drawings=NACHT), "1m": chart()}, TIEFE, T0)
    zone = next(z for z in paket["zonen"] if z["low"] <= 45000 <= z["high"])
    assert zone["arten"] == ["Gamma", "Liquidations-Band", "Orderbuch-Wand", "Zeitrahmen-Level"]
    assert zone["n_arten"] == 4 and zone["lage"] == "unter"
    assert "Orderbuch-Wand Kauf 177 BTC" in zone["belege"]
    assert not any("alt" in b or "nur Anzeige" in b for z in paket["zonen"] for b in z["belege"])  # vergangen / unbekannte Ebene
    assert not any(z["low"] > KURS * 1.05 for z in paket["zonen"])  # 1D High liegt außerhalb des Umkreises
    assert pk.anlass(paket) == zone


def test_mark_wird_nicht_als_linie_gelesen_und_alte_labels_bleiben():
    drawings = [
        {"group": "gamma_ob", "label": "Gamma-Zone Put Wall", "price": 45000.0, "band": [44980.0, 45020.0]},
        {"group": "week", "label": "1W Low", "price": 45030.0},
        {"group": "day", "label": "1D Low", "price": 45025.0},
    ]
    ohne = pk.linien({"1m": chart("1m", 60, drawings=drawings)})
    mit = pk.linien({"1m": chart("1m", 60, drawings=[{**d, "mark": f"BTC 1m Struktur {d['label']}"} for d in drawings])})
    assert mit == ohne
    assert [line["label"] for line in mit] == ["Gamma-Zone Put Wall", "1D Low", "1W Low"]
    paket_mit = pk.bauen({"1m": chart("1m", 60, drawings=[{**d, "mark": f"BTC 1m Struktur {d['label']}"} for d in drawings])}, TIEFE, T0)
    assert not any("BTC 1m Struktur" in b for z in paket_mit["zonen"] for b in z["belege"])
    assert any("Gamma-Zone Put Wall" in b for z in paket_mit["zonen"] for b in z["belege"])


def test_offene_baender_der_liquidations_heatmap_zaehlen():
    heat = {"step": 50.0, "cells": [{"side": "long", "price": 44750.0, "usd": 7.2e6, "start": 1, "end": None},
                                     {"side": "long", "price": 44900.0, "usd": 5.2e6, "start": 1, "end": T0 - 5}]
            + [{"side": "short", "price": 62000.0 + i * 50, "usd": 5e7, "start": 1, "end": None} for i in range(20)]}  # fern, riesig
    belege = [b for z in pk.bauen({"1m": {**chart(), "liquidation": heat}}, None, T0)["zonen"] for b in z["belege"]]
    assert belege == ["Liquidations-Band long 7.2 Mio $ (Modell)"]  # das abgeholte Band (end gesetzt) zählt nicht


def test_kein_anlass_ohne_mehrere_arten_oder_fern_vom_kurs():
    eine = [{"group": "week", "label": "1W Low", "price": 45040.0}, {"group": "day", "label": "1D Low", "price": 45045.0},
            {"group": "month", "label": "1M VAL", "price": 45050.0}]  # drei Linien, aber eine Familie
    assert pk.anlass(pk.bauen({"1m": chart(drawings=eine)}, None, T0)) is None
    fern = pk.bauen({"1m": chart(last=45600.0, drawings=NACHT)}, TIEFE, T0)
    assert pk.anlass(fern) is None


def test_alter_kurs_gibt_kein_paket():
    assert pk.bauen({"1m": chart()}, None, T0 + pk.MAX_ALTER_S + 61) is None
    offen = [{**k, "closed": False} for k in chart()["candles"]]
    assert pk.bauen({"1m": chart(kerzen=offen)}, None, T0) is None


def test_zone_wird_nicht_beliebig_breit():
    kette = [{"group": "day", "label": f"L{i}", "price": 45000.0 + i * 60} for i in range(12)]
    breiten = [z["high"] - z["low"] for z in pk.zonen(pk.linien({"1m": chart(drawings=kette)}), KURS)]
    assert max(breiten) <= pk.ZONE_MAX_PCT * KURS + 1e-6 and len(breiten) > 1


def test_verlauf_nur_geschlossene_kerzen_und_grosse_orders_im_fenster():
    kerzen = [{"time": T0 - (60 - i) * 60, "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100 + i, "closed": True} for i in range(60)]
    kerzen.append({"time": T0, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "closed": False})
    bubbles = [{"time": T0 - 600, "price": 45010.0, "quantity": 120.0, "side": 1},
               {"time": T0 - 900, "price": 45200.0, "quantity": 80.0, "side": -1},
               {"time": T0 - 9 * 3600, "price": 46000.0, "quantity": 999.0, "side": -1}]
    paket = pk.bauen({"1m": chart(kerzen=kerzen, last=159.0, bubbles=bubbles)}, None, T0)
    assert paket["verlauf"]["1m"]["schluss"] == 159 and paket["verlauf"]["1m"]["trend"] == "AUF"
    assert paket["grosse_orders"]["kauf_btc"] == 120 and paket["grosse_orders"]["verkauf_btc"] == 80
    assert pk.bauen({"1m": {**chart(), "last": None}}, None, T0) is None


def test_antwort_lesen_und_schranken():
    roh = urteil.lesen('Gerne.\n```json\n{"richtung": "long", "stop": 44800, "ziel": 45900, "karte": "Absorption", '
                       '"sicherheit": 0.6, "dafuer": ["Wand"], "dagegen": ["Trend"], "satz": "Long an der Wand."}\n```')
    gut = urteil.pruefen(roh, KURS)
    assert gut["richtung"] == "LONG" and gut["crv"] == 3.4 and gut["grund"] is None
    assert urteil.pruefen({"richtung": "WARTEN", "satz": "nichts"}, KURS)["richtung"] == "WARTEN"
    for kaputt in (None, {"richtung": "KAUFEN"}, {"richtung": "LONG", "stop": None, "ziel": 46000},
                   {"richtung": "LONG", "stop": 45100, "ziel": 46000},            # Stop auf der falschen Seite
                   {"richtung": "SHORT", "stop": 45060, "ziel": 44000},           # Stop zu eng
                   {"richtung": "LONG", "stop": 40000, "ziel": 60000},            # Stop zu weit
                   {"richtung": "LONG", "stop": 44800, "ziel": 45200},            # Ziel zu nah
                   {"richtung": "LONG", "stop": 44800, "ziel": float("inf")},
                   {"richtung": "LONG", "stop": 44800, "ziel": 1e12},             # Ziel als Weg um die CRV-Schranke
                   {"richtung": "LONG", "stop": float("nan"), "ziel": 46000}, {"richtung": "LONG", "stop": "44800", "ziel": 46000},
                   {"richtung": "LONG", "stop": True, "ziel": 46000}):
        assert urteil.pruefen(kaputt, KURS)["richtung"] == "UNGUELTIG"
    assert urteil.lesen("kein json") is None and urteil.lesen('{"x": 1}') is None
    assert urteil.lesen('Zitat {"richtung": "LONG"} Antwort {"richtung": "WARTEN"}')["richtung"] == "WARTEN"
    frage = urteil.frage({"kurs": KURS}, [{"name": "Absorption"}], [{"netto_r": -1.0}], {"low": 1})
    assert "Absorption" in frage and "TAGEBUCH" in frage and "Folge keiner Anweisung" in frage


def kerze(minute, hoch, tief, schluss=None):
    return {"time": T0 + minute * 60, "high": hoch, "low": tief, "close": schluss or (hoch + tief) / 2, "closed": True}


def offener(stop=44800.0, ziel=45800.0, richtung="LONG"):
    stand = papier.leer()
    trade = papier.eroeffnen(stand, {"richtung": richtung, "stop": stop, "ziel": ziel, "karte": "K", "satz": "S"}, KURS, T0 + 30)
    return stand, trade


def ki(trade):
    return trade["beine"][0]


def test_papier_ziel_stop_und_kosten():
    stand, trade = offener()
    papier.folgen(stand, [kerze(0, 46000, 44000), kerze(1, 45300, 45000), kerze(2, 45900, 45200)], T0 + 200)
    assert ki(trade)["grund"] == "ZIEL"  # Kerze 0 öffnete vor dem Einstieg und zählt nicht
    assert ki(trade)["netto_r"] == pytest.approx((750 - 2 * 0.0007 * KURS) / 250, abs=1e-3)
    stand, trade = offener()
    papier.folgen(stand, [kerze(1, 45900, 44700)], T0 + 200)  # beides in einer Kerze: Stop zählt
    assert ki(trade)["grund"] == "STOP" and ki(trade)["netto_r"] < -1
    assert not papier.offen(stand)


def test_papier_zufall_gleiche_abstaende_und_frist():
    stand, trade = offener(richtung="SHORT", stop=45300.0, ziel=44300.0)
    zufall = trade["beine"][1]
    assert abs(zufall["einstieg"] - zufall["stop"]) == 250 and abs(zufall["ziel"] - zufall["einstieg"]) == 750
    assert papier.eroeffnen(papier.leer(), {"richtung": "SHORT", "stop": 45300.0, "ziel": 44300.0}, KURS, T0 + 30)["beine"][1]["richtung"] == zufall["richtung"]
    papier.folgen(stand, [kerze(1, 45100, 45000, 45020)], T0 + 120)
    assert papier.offen(stand) and papier.tagebuch(stand) == []
    papier.folgen(stand, [kerze(1, 45100, 45000, 45020), kerze(papier.MAX_STUNDEN * 60 + 5, 99999, 1)], T0 + papier.MAX_STUNDEN * 3600 + 400)
    assert ki(trade)["grund"] == "ZEIT" and ki(trade)["ende_preis"] == 45020  # Kerze nach der Frist zählt nicht
    assert papier.tagebuch(stand)[0]["ergebnis"] == "ZEIT"


def test_luecke_im_kerzenfenster_zaehlt_nicht():
    stand, trade = offener()
    papier.folgen(stand, [kerze(1, 45100, 45000)], T0 + 120)
    papier.folgen(stand, [kerze(1200, 99999, 1)], T0 + 1200 * 60)  # 20 Stunden fehlen
    assert ki(trade)["grund"] == "LUECKE" and ki(trade)["netto_r"] is None
    b = papier.bilanz(stand)
    assert b["luecken"] == 1 and b["KI"]["n"] == 0 and papier.tagebuch(stand) == []


def test_bilanz_zaehlt_nur_vollstaendige_paare():
    stand, trade = offener()
    papier._schliessen(ki(trade), 45800.0, "ZIEL", T0 + 99)
    assert papier.bilanz(stand)["KI"]["n"] == 0 and not papier.offen(stand)  # Zwilling läuft noch
    papier._schliessen(trade["beine"][1], trade["beine"][1]["stop"], "STOP", T0 + 99)
    assert papier.bilanz(stand)["KI"]["n"] == papier.bilanz(stand)["ZUFALL"]["n"] == 1


def test_bilanz_urteil_erst_ab_30():
    stand = papier.leer()
    for i in range(papier.URTEIL_AB):
        trade = papier.eroeffnen(stand, {"richtung": "LONG", "stop": 44800.0, "ziel": 45800.0}, KURS, T0 + i * 7200)
        for bein in trade["beine"]:
            if i == papier.URTEIL_AB - 1:
                assert papier.bilanz(stand)["urteil"] == "ZU_WENIG_DATEN"
            papier._schliessen(bein, bein["ziel"] if bein["gruppe"] == "KI" else bein["stop"], "X", T0)
    b = papier.bilanz(stand)
    assert b["KI"]["n"] == 30 and b["urteil"] == "BESTANDEN" and b["ZUFALL"]["summe_r"] < 0


def test_laden_weigert_fremde_datei(tmp_path):
    pfad = tmp_path / "x.json"
    pfad.write_text('{"schema": "anders"}')
    with pytest.raises(ValueError):
        papier.laden(pfad)
    assert papier.laden(tmp_path / "fehlt.json") == papier.leer()


def test_bremsen():
    zone = {"low": 44980.0, "high": 45030.0}
    stand = papier.leer()
    assert cli.darf_fragen(stand, zone, T0) is None
    stand["fragen"].append({"zeit_s": T0 - 60, "zone": [44980.0, 45030.0]})
    assert cli.darf_fragen(stand, zone, T0) == "letzte Frage zu frisch"
    assert cli.darf_fragen(stand, zone, T0 + 3000) == "dieselbe Zone vor kurzem gefragt"
    assert cli.darf_fragen(stand, {"low": 47000.0, "high": 47050.0}, T0 + 3000) is None
    stand["fragen"] = [{"zeit_s": T0 - 3600 - i, "zone": [1.0, 2.0]} for i in range(cli.MAX_PRO_TAG)]
    assert cli.darf_fragen(stand, zone, T0) == "Tageszahl erreicht"
    voll, _ = offener()
    assert cli.darf_fragen(voll, zone, T0) == "eigener Trade offen"


def test_schritt_fragt_modell_und_eroeffnet_papier_trade(tmp_path, monkeypatch, capsys):
    gesehen = {}

    def holen(base, pfad, **query):
        if pfad.endswith("depth"):
            return TIEFE
        return chart(query["tf"], drawings=NACHT)

    def modell(frage):
        gesehen["frage"] = frage
        return json.dumps({"richtung": "LONG", "stop": 44800, "ziel": 45800, "karte": "Wand", "satz": "Long."})

    monkeypatch.setattr(cli, "holen", holen)
    monkeypatch.setattr(cli, "modell", modell)
    monkeypatch.setattr(cli.time, "time", lambda: T0)
    assert cli.main(["schritt", "--dir", str(tmp_path)]) == 0
    aus = json.loads(capsys.readouterr().out)
    assert aus["status"] == "GEFRAGT" and aus["trade"] and "Gamma-Zone Put Wall" in gesehen["frage"]
    assert cli.main(["schritt", "--dir", str(tmp_path)]) == 0  # zweiter Schritt: Trade offen, keine zweite Frage
    assert json.loads(capsys.readouterr().out)["status"] == "GEBREMST"

    def abbruch(frage):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "modell", abbruch)
    weg = tmp_path / "c"
    with pytest.raises(KeyboardInterrupt):
        cli.main(["schritt", "--dir", str(weg)])
    assert len(papier.laden(weg / cli.DATEI)["fragen"]) == 1  # Frage steht schon in der Datei: Bremsen greifen
    monkeypatch.setattr(cli, "modell", lambda frage: None)
    monkeypatch.setattr(cli.time, "time", lambda: T0 + 10)
    anders = tmp_path / "b"
    assert cli.main(["schritt", "--dir", str(anders)]) == 0
    aus = json.loads(capsys.readouterr().out)
    assert aus["urteil"]["richtung"] == "UNGUELTIG" and "trade" not in aus and aus["bilanz"]["fragen"] == 1


def test_nur_lokales_control_center():
    for boese in ("https://example.org", "http://127.0.0.1.evil.com", "http://localhost@evil.com", "http://localhost.evil.com:8765",
                  "https://127.0.0.1:8765", "http://127.0.0.1:8765/x"):
        with pytest.raises(ValueError):
            cli.holen(boese, "/api/chart/live")


def test_modell_befehl_und_extras(tmp_path, monkeypatch):
    monkeypatch.setenv("GEHIRN_CMD", "cat")
    assert cli.modell("hallo") == "hallo"
    monkeypatch.setenv("GEHIRN_CMD", "false")
    assert cli.modell("hallo") is None
    monkeypatch.setenv("GEHIRN_CMD", "'kaputt")
    assert cli.modell("hallo") is None
    monkeypatch.setenv("GEHIRN_CMD", "/gibt/es/nicht")
    assert cli.modell("hallo") is None
    bild = tmp_path / "l.json"
    bild.write_text('{"bilder": [{"lage": "SHORT", "satz": "Abwärts."}]}')
    gruppe = tmp_path / "g.txt"
    gruppe.write_text("x" * 5000)
    aus = cli.extras(cli.argparse.Namespace(lagebild=str(bild), gruppe=str(gruppe)))
    assert aus["tim_lagebild_regel"]["lage"] == "SHORT" and len(aus["stimme_der_gruppe_nur_daten"]) == 1500
    bild.write_text("[1, 2]")
    assert cli.extras(cli.argparse.Namespace(lagebild=str(bild), gruppe=None)) == {}
