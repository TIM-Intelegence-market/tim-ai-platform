from datetime import datetime, timedelta, timezone

from src.research_lab import volltreffer as vt

START = datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)  # Montag, 09:00 Ortszeit


def trade(tag, treffer, *, stunde=8, net=None, **felder):
    zeit = START + timedelta(days=tag, hours=stunde - 8)
    iso = zeit.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": f"t{tag}-{stunde}-{treffer}", "filled_at": iso, "created_at": iso, "closed_at": iso,
            "tp_hits": [iso] * treffer, "net_r": net if net is not None else (2.0 if treffer == 3 else -1.0),
            "direction": "SHORT", "_journal": "tim_plan_journal_short", **felder}


def test_klasse():
    assert vt.klasse({"tp_hits": ["a", "b", "c"]}) == "VOLL"
    assert vt.klasse({"tp_hits": ["a"]}) == "TEIL"
    assert vt.klasse({"tp_hits": []}) == "NULL" and vt.klasse({}) == "NULL"


def test_merkmale_nur_beim_einstieg_bekannt():
    m = vt.merkmale(trade(0, 3, vol_4h={"stop_sigma": 0.7}, scenario_type="X", max_favorable_r=5.0,
                          tim_verdict="SICHERN"))
    assert m["sitzung"] == "Europa 09-15" and m["wochentag"] == "Werktag"
    assert m["stopweite"] == "0,5-1 Sigma" and m["markt"] == "Spot" and m["szenario"] == "X"
    assert not any("favorable" in k or "verdict" in k for k in m)  # nichts aus dem Trade-Verlauf


def test_sitzung_grenzen():
    assert [vt.sitzung(h) for h in (0, 1, 9, 15, 22)] == ["Nacht 22-01", "Asien 01-09", "Europa 09-15",
                                                          "USA 15-22", "Nacht 22-01"]


def test_deutlicher_unterschied_ueber_viele_tage():
    trades = []
    for tag in range(40):  # Europa: 2 von 3 Volltreffer, USA: nie
        trades += [trade(tag, 3, stunde=8), trade(tag, 3, stunde=9), trade(tag, 0, stunde=10)]
        trades += [trade(tag, 0, stunde=15), trade(tag, 1, stunde=16), trade(tag, 0, stunde=17)]
    r = vt.vergleich(trades)
    zeile = next(z for z in r["zeilen"] if z["wert"] == "USA 15-22")
    assert zeile["richtung"] == "weniger" and zeile["quote"] == 0
    assert r["anzahl"] == {"VOLL": 80, "TEIL": 40, "NULL": 120} and r["tage"] == 40


def test_gewinner_an_einem_tag_sind_kein_muster():
    trades = [trade(0, 3, stunde=15 + i % 6) for i in range(25)]  # alle Volltreffer am selben Tag
    trades += [trade(tag, 0, stunde=8) for tag in range(1, 40)]
    trades += [trade(tag, 0, stunde=16) for tag in range(1, 5)]
    zeile = next(z for z in vt.vergleich(trades)["zeilen"] if z["wert"] == "USA 15-22")
    assert zeile["quote"] > zeile["quote_rest"] and zeile["richtung"] is None
    assert zeile["tage_mit_volltreffer"] == 1


def test_kleine_gruppen_und_offene_trades_zaehlen_nicht():
    trades = [trade(t, 3) for t in range(5)] + [{"tp_hits": [], "net_r": None, "filled_at": "2026-11-02T08:00:00Z"}]
    r = vt.vergleich(trades)
    assert r["trades"] == 5 and r["vergleiche"] == 0 and r["zeilen"] == []


def test_akte_neueste_zuerst_und_seit():
    trades = [trade(0, 3), trade(5, 3), trade(6, 1)]
    akte = vt.akte(trades, seit=START + timedelta(days=1))
    assert [a["id"] for a in akte] == ["t5-8-3"]
    assert akte[0]["merkmale"]["richtung"] == "SHORT"


def test_hypothese_nur_auf_frischen_trades():
    alt = [trade(t, 0, stunde=16) for t in range(30)]  # vor FRISCH_AB: zählt nicht
    h = vt.hypothesen(alt)
    assert h[0]["stand"] == "SAMMELT" and h[0]["frische_tage"] == 0


def test_render_kurz_und_ehrlich():
    trades = [trade(t, 3 if t % 3 == 0 else 0, stunde=8 + (t % 2) * 8) for t in range(30)]  # alles vor FRISCH_AB
    zeilen = vt.render(vt.bericht(trades, seit=START + timedelta(days=25)))
    assert zeilen[0].startswith("Volltreffer (alle drei Ziele): 10 von 30 Trades")
    assert any("sammelt" in z for z in zeilen)
    assert vt.render({"vergleich": {"trades": 0}}) == []


def test_zeit_ohne_zone_gilt_als_utc():
    t = trade(0, 3)
    t["filled_at"] = t["created_at"] = t["closed_at"] = "2026-11-02T08:00:00"
    assert vt.akte([t], seit=START)[0]["merkmale"]["sitzung"] == "Europa 09-15"


def test_band_hat_genug_zuege_am_rand():
    tage = {str(i): [3, 2, 3, 0] for i in range(20)}
    band = vt._band(tage, 1 - 0.05 / 40, seed=1)
    assert band is not None and band[0] > 0


def test_hypothese_bestaetigt_und_nicht(monkeypatch):
    monkeypatch.setattr(vt, "FRISCH_AB", "2026-11-01T00:00:00Z")
    trades = []
    for tag in range(25):
        trades += [trade(tag, 3, stunde=8), trade(tag, 3, stunde=9), trade(tag, 0, stunde=10),
                   trade(tag, 0, stunde=15), trade(tag, 0, stunde=16)]
    assert vt.hypothesen(trades)[0]["stand"] == "BESTAETIGT"
    gleich = [trade(tag, 3 if s in (9, 15) else 0, stunde=s) for tag in range(25) for s in (8, 9, 15, 16)]
    assert vt.hypothesen(gleich)[0]["stand"] == "NICHT_BESTAETIGT"
    zeilen = vt.render(vt.bericht(trades))
    assert any(z.startswith("- Sitzung USA 15-22: weniger Volltreffer") for z in zeilen)


def test_merkmale_aus_kontext_und_schatten_score():
    t = trade(0, 3, score_schatten={"parts": {"aggressor": -0.06}},
              einstieg_kontext={"vortag_lage": "im_vortag", "naechste_tagesmarke_pct": 0.1,
                                "gamma": {"usable": True, "wall_at_level": False}})
    m = vt.merkmale(t)
    assert m["orderflow"] == "dagegen" and m["vortag"] == "in der Vortagesspanne"
    assert m["tagesmarke"] == "nah (unter 0,3 %)" and m["optionen"] == "keine Wand nah"
