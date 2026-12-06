from src.research_lab import regel_ergebnis as re_


def plan(net, **felder):
    return {"net_r": net, **felder}


def test_gruppen_summe_mittel_und_reihenfolge():
    plaene = ([plan(-0.5, scenario_type="A", direction="LONG") for _ in range(30)]
              + [plan(0.25, scenario_type="B", direction="LONG") for _ in range(30)])
    r = re_.tabelle(plaene)
    szenario = r["merkmale"]["szenario"]
    assert [z["wert"] for z in szenario] == ["A", "B"]  # schwächste zuerst
    assert szenario[0] == {"wert": "A", "plaene": 30, "summe_r": -15.0, "mittel_r": -0.5, "gewinner": 0}
    assert r["plaene"] == 60
    assert r["hinweis"] == {"merkmal": "szenario", "wert": "A", "plaene": 30, "mittel_r": -0.5, "gruppen_verglichen": 3}


def test_eine_einzige_gruppe_gibt_keinen_hinweis():
    r = re_.tabelle([plan(-1.0, direction="LONG") for _ in range(40)])
    assert r["merkmale"]["richtung"][0]["plaene"] == 40 and r["hinweis"] is None


def test_kleine_gruppen_werden_gesammelt_und_nie_hinweis():
    plaene = ([plan(0.1, entry_model="X") for _ in range(30)] + [plan(0.2, entry_model="Y") for _ in range(30)]
              + [plan(-3.0, entry_model="Z") for _ in range(5)])
    r = re_.tabelle(plaene)
    zeilen = r["merkmale"]["einstieg"]
    assert zeilen[-1]["wert"] == "übrige" and zeilen[-1]["plaene"] == 5 and zeilen[-1]["sammel"] is True
    assert r["hinweis"] is None  # keine große Gruppe im Minus


def test_fehlende_angabe_ist_unbekannt_und_offene_plaene_zaehlen_nicht():
    plaene = [plan(-1.0), plan(None, direction="LONG"), plan(True, direction="LONG"), plan(float("nan"), direction="LONG")]
    r = re_.tabelle(plaene)
    assert r["plaene"] == 1 and r["ohne_angabe"]["richtung"] == 1 and r["merkmale"]["richtung"] == []
    assert re_.render(r) == []


def test_render_nennt_hinweis_als_kein_urteil():
    plaene = ([plan(-0.5, timeframe="30m") for _ in range(30)] + [plan(0.5, timeframe="15m") for _ in range(30)]
              + [plan(0.0)])
    text = "\n".join(re_.render(re_.tabelle(plaene)))
    assert "Zeitfenster: 30m 30 Pläne, Mittel -0,50 R; 15m 30 Pläne, Mittel +0,50 R; ohne Angabe 1" in text
    assert "kein Urteil" in text and "61 Pläne" in text


def test_leer():
    assert re_.render(re_.tabelle([])) == []


def test_wochenbericht_enthaelt_block_und_ueberlebt_fehler(monkeypatch):
    from src.research_lab.workshop import weekly_report as wr
    trades = [plan(-0.5, timeframe="30m") for _ in range(30)] + [plan(0.5, timeframe="15m") for _ in range(30)]
    assert wr._regeln(trades)["plaene"] == 60
    monkeypatch.setattr(re_, "tabelle", lambda _plaene: (_ for _ in ()).throw(RuntimeError("kaputt")))
    assert wr._regeln(trades) == {"fehler": "RuntimeError: kaputt"}


def test_unendlich_und_text_zaehlen_nicht_und_json_bleibt_gueltig():
    import json
    plaene = [plan(float("inf"), direction="LONG"), plan(float("-inf"), direction="LONG"), plan("1.0", direction="LONG")]
    r = re_.tabelle(plaene)
    assert r["plaene"] == 0
    json.dumps(r, allow_nan=False)


def test_ungewoehnliche_feldwerte_brechen_nichts():
    plaene = [plan(-1.0, scenario_type={"a": 1}, entry_model=["x"]) for _ in range(20)]
    r = re_.tabelle(plaene)
    assert r["merkmale"]["szenario"][0]["plaene"] == 20 and re_.render(r)


def test_grenzen_19_20_und_29_30():
    neunzehn = re_.tabelle([plan(-1.0, direction="LONG") for _ in range(19)] + [plan(1.0, direction="SHORT") for _ in range(20)])
    assert [z["wert"] for z in neunzehn["merkmale"]["richtung"]] == ["SHORT", "übrige"]
    knapp = re_.tabelle([plan(-1.0, direction="LONG") for _ in range(29)] + [plan(1.0, direction="SHORT") for _ in range(30)])
    assert knapp["hinweis"] is None  # 29 Pläne reichen nicht für den Hinweis
    voll = re_.tabelle([plan(-1.0, direction="LONG") for _ in range(30)] + [plan(1.0, direction="SHORT") for _ in range(30)])
    assert voll["hinweis"]["wert"] == "LONG"


def test_bericht_rendert_block_und_fehlerzweig():
    from src.research_lab.workshop import weekly_report as wr
    trades = [plan(-0.5, timeframe="30m") for _ in range(30)] + [plan(0.5, timeframe="15m") for _ in range(30)]
    basis = {"week": "2026-W49", "week_trades": 0, "week_net_r": 0.0, "trades": 60, "journals": [], "filters": [],
             "proposal": None}
    text = wr.render({**basis, "regeln": re_.tabelle(trades)})
    assert "Ergebnis je Regel-Baustein (60 Pläne" in text and "nicht unabhängig" in text
    assert "nicht gelaufen (RuntimeError: kaputt)" in wr.render({**basis, "regeln": {"fehler": "RuntimeError: kaputt"}})
