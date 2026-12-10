from datetime import datetime, timedelta, timezone

from src.dashboard import pullback_schatten as ps

T0 = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
AUF = {"tag": {"richtung": "AUF"}, "h4": {"richtung": "AUF"}, "m5": {"richtung": "AB"}}
AB = {"tag": {"richtung": "AB"}, "h4": {"richtung": "AB"}}


def besuch(von="oben", outcome="abgelehnt", closed="2026-12-07T15:00:00Z", tief=47950.0, hoch=48060.0):
    return {"opened_at": "2026-12-07T14:30:00Z", "closed_at": closed, "low": 47990.0, "high": 48020.0, "labels": ["1D VAL"],
            "weight": 5, "strength": "mittel", "from": von, "left": "oben" if von == "oben" else "unten", "outcome": outcome,
            "pad": 20.0, "exit_price": 48060.0, "hoch": hoch, "tief": tief}


def kerze(minuten, hoch, tief, schluss):
    return {"open_time": T0 + timedelta(minutes=minuten), "high": hoch, "low": tief, "close": schluss}


EINSTIEG = [kerze(-1, 48065.0, 48055.0, 48060.0)]


def neu(stand=None, b=None, trend=AUF, kerzen=EINSTIEG):
    stand = stand or {**ps._leer(), "seit": "2026-12-07T00:00:00Z"}
    return ps.schritt(stand, [b or besuch()], kerzen, T0, trend)


def test_richtung_nur_mit_trend():
    assert ps.richtung(besuch(), AUF) == "LONG"
    assert ps.richtung(besuch(von="unten"), AB) == "SHORT"
    assert ps.richtung(besuch(), AB) is None  # Rücksetzer gegen den Trend
    assert ps.richtung(besuch(von="unten"), AUF) is None
    assert ps.richtung(besuch(outcome="akzeptiert"), AUF) is None
    assert ps.richtung(besuch(), {"tag": {"richtung": "AUF"}, "h4": {"richtung": "AB"}}) is None
    assert ps.richtung(besuch(), None) is None


def test_long_nach_ruecksetzer_stop_unter_dem_tief():
    stand = neu()
    t = stand["trades"][0]
    assert t["richtung"] == "LONG" and t["status"] == "OFFEN" and t["einstieg"] == 48060.0
    assert t["stop"] == round(48060.0 - (48060.0 - 47950.0 * 0.999), 2)
    r = 48060.0 - 47950.0 * 0.999
    assert t["ziele"] == [round(48060.0 + 1.5 * r, 2), round(48060.0 + 3 * r, 2)]
    assert t["trend"]["tag"] == "AUF" and stand["zaehler"] == {"LONG": 1}


def test_ohne_trend_nur_gezaehlt_und_jeder_besuch_einmal():
    stand = neu(trend=AB)
    assert stand["trades"] == [] and stand["zaehler"] == {"ohne_trend": 1}
    ps.schritt(stand, [besuch()], EINSTIEG, T0, AUF)
    assert stand["trades"] == []  # schon verarbeitet


def test_ein_offener_je_richtung_und_ohne_frischen_kurs():
    stand = neu()
    ps.schritt(stand, [besuch(closed="2026-12-07T15:00:30Z")], EINSTIEG, T0, AUF)
    assert stand["trades"][1]["status"] == "UEBERSPRUNGEN"
    alt = neu(kerzen=[kerze(-30, 48065.0, 48055.0, 48060.0)])
    assert alt["trades"][0]["grund"].startswith("kein frischer")


def test_ziel_und_bilanz():
    stand = neu()
    t = stand["trades"][0]
    z1, z2 = t["ziele"]
    ps.schritt(stand, [], [kerze(1, z1, 48050.0, z1), kerze(2, z2, z1, z2)], T0 + timedelta(minutes=5), AUF)
    assert t["status"] == "GESCHLOSSEN" and t["grund"] == "ZIEL_2"
    b = ps.bilanz(stand)
    assert b["long"]["n"] == 1 and b["short"]["n"] == 0
    assert any("erst ab 30" in z for z in ps.render(b))


def test_update_erster_lauf_ueberspringt_alte_besuche(tmp_path):
    view = {"as_of": T0.isoformat(), "price": 48060.0}
    stand = ps.update(tmp_path / "p.json", [besuch()], view, EINSTIEG, AUF)
    assert stand["trades"] == [] and stand["seit"]
    spaeter = besuch(closed=(T0 + timedelta(minutes=1)).isoformat())
    stand = ps.update(tmp_path / "p.json", [besuch(), spaeter], {**view, "as_of": (T0 + timedelta(minutes=2)).isoformat()},
                      EINSTIEG + [kerze(0, 48065.0, 48055.0, 48060.0)], AUF)
    assert len(stand["trades"]) == 1 and ps.laden(tmp_path / "p.json")["schema"] == ps.SCHEMA
