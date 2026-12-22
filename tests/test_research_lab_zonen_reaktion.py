from src.research_lab import zonen_reaktion as zr


def besuch(tag, outcome, *, von="oben", kauf=0.0, verkauf=0.0, gemessen=True, absorption=False):
    b = {"opened_at": f"2026-11-{tag:02d}T10:00:00+00:00", "outcome": outcome, "from": von, "absorption": absorption, "geprueft": True}
    if gemessen:
        b["orderflow_start"] = {"kaeufe_gross_btc": kauf, "verkaeufe_gross_btc": verkauf, "minuten": 15}
    return b


def test_druck_aus_sicht_der_drueckenden_seite():
    assert zr.druck(besuch(1, "abgelehnt", verkauf=30, kauf=5)) == "Druckseite drückt"
    assert zr.druck(besuch(1, "abgelehnt", von="unten", verkauf=30, kauf=5)) == "Gegenseite hält dagegen"
    assert zr.druck(besuch(1, "abgelehnt", verkauf=10, kauf=8)) == "gemischt"
    assert zr.druck(besuch(1, "abgelehnt")) == "keine großen Orders"
    assert zr.druck(besuch(1, "abgelehnt", gemessen=False)) is None


def test_deutlich_nur_ueber_viele_tage():
    besuche = []
    for tag in range(1, 29):  # Druck wird aufgefangen: Zone hält; ohne große Orders: Zone bricht meist
        besuche += [besuch(tag, "abgelehnt", verkauf=30), besuch(tag, "akzeptiert"), besuch(tag, "akzeptiert")]
    r = zr.auswerten(besuche)
    zeile = next(z for z in r["zeilen"] if z["gruppe"] == "Druckseite drückt")
    assert zeile["haelt"] == 1.0 and zeile["deutlich"] == "öfter" and zeile["tage"] == 28
    assert r["besuche"] == 84 and r["gemessen"] == 84


def test_ein_tag_ist_kein_muster_und_kleine_gruppen():
    besuche = [besuch(1, "abgelehnt", verkauf=30) for _ in range(20)] + [besuch(t, "akzeptiert") for t in range(2, 25)]
    zeile = next(z for z in zr.auswerten(besuche)["zeilen"] if z["gruppe"] == "Druckseite drückt")
    assert zeile["deutlich"] is None  # alles an einem Tag
    r = zr.auswerten([besuch(1, "abgelehnt", absorption=True)])
    assert all(z.get("zu_wenig") for z in r["zeilen"])
    assert zr.render(r)[0].startswith("Zonen und Orderflow: 1 Zonenbesuche")
    assert zr.render({"besuche": 0}) == []


def test_ungepruefte_besuche_zaehlen_nicht():
    alt = {k: v for k, v in besuch(1, "abgelehnt").items() if k != "geprueft"}  # vor Regelstand 1.4
    assert zr.auswerten([alt, besuch(2, "nicht erreicht"), besuch(3, "akzeptiert")])["besuche"] == 1
