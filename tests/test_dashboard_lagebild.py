from datetime import datetime, timedelta, timezone

from src.dashboard import lagebild as lb
from src.dashboard import zonen_urteil as zu

T0 = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)
AUF = {"tag": {"richtung": "AUF"}, "h4": {"richtung": "AUF"}}
AB = {"tag": {"richtung": "AB"}, "h4": {"richtung": "AB"}}
GEMISCHT = {"tag": {"richtung": "AUF"}, "h4": {"richtung": "AB"}}
ZONEN = [{"low": 46200.0, "high": 46300.0, "strength": "schwach", "labels": ["15m Hoch"]},
         {"low": 47700.0, "high": 47800.0, "strength": "stark", "labels": ["1D VAH"]},
         {"low": 49000.0, "high": 49100.0, "strength": "mittel", "labels": ["1W Hoch"]}]
VIEW = {"as_of": T0.isoformat(), "price": 45740.0, "all": ZONEN, "here": None}


def besuch(von="oben", outcome="abgelehnt", closed="2026-12-11T15:00:00Z", labels=("1D VAL",), staerke="mittel",
           tief=45600.0, hoch=45760.0):
    return {"opened_at": "2026-12-11T14:30:00Z", "closed_at": closed, "low": 45650.0, "high": 45700.0,
            "labels": list(labels), "weight": 5, "strength": staerke, "from": von, "left": "oben" if von == "oben" else "unten",
            "outcome": outcome, "pad": 20.0, "exit_price": 45740.0, "hoch": hoch, "tief": tief}


def kerze(minuten, hoch, tief, schluss, t0=T0):
    return {"open_time": t0 + timedelta(minutes=minuten), "high": hoch, "low": tief, "close": schluss}


EINSTIEG = [kerze(-1, 45745.0, 45735.0, 45740.0)]


def neu(trend=AUF, b=None, kerzen=EINSTIEG, view=VIEW):
    stand = {**lb._leer(), "seit": "2026-12-11T00:00:00Z"}
    return lb.schritt(stand, [b or besuch()], kerzen, T0, trend, view)


def test_lage_nur_wenn_tag_und_4h_gleich():
    assert lb.lage(AUF) == "LONG" and lb.lage(AB) == "SHORT"
    assert lb.lage(GEMISCHT) == "NEUTRAL" and lb.lage(None) == "NEUTRAL"


def test_note_aus_festen_punkten():
    assert lb.note(besuch())[0] == "B"  # nur Tageslinie
    assert lb.note(besuch(staerke="stark"))[0] == "A"
    assert lb.note(besuch(labels=("15m Hoch",)))[0] == "C"


def test_kein_trade_gegen_die_lage_oder_neutral_oder_note_c():
    assert neu(trend=AB)["trades"] == [] and neu(trend=AB)["zaehler"] == {"gegen_lage": 1}
    assert neu(trend=GEMISCHT)["zaehler"] == {"ohne_lage": 1}
    assert neu(b=besuch(labels=("15m Hoch",)))["zaehler"] == {"note_c": 1}


def test_long_mit_ziel_zone_mindestens_3r_entfernt():
    t = neu()["trades"][0]
    r = 45740.0 - 45600.0 * 0.999
    assert t["richtung"] == "LONG" and t["status"] == "OFFEN" and t["risiko"] == round(r, 2)
    # 46.200 ist schwach, 47.700 ist stark und mehr als 3 R entfernt
    assert t["ziel_zone"]["preis"] == 47700.0 and t["laeufer"]["ziel_rest"] == 47700.0
    assert t["fest"]["ziele"] == [round(45740.0 + 1.5 * r, 2), round(45740.0 + 3 * r, 2)]


def test_session_stop_wird_weiter_bei_lauten_15m_bloecken():
    laut = [kerze(-120 + i, 45740.0 + 300, 45740.0 - 300, 45740.0) for i in range(119)] + EINSTIEG
    t = neu(kerzen=laut)["trades"][0]
    assert t["session_spanne"] == 600.0 and t["risiko"] == 600.0
    assert lb.session_spanne(zu._kerzen(EINSTIEG), T0) is None  # zu wenig Blöcke: nur Mindest-Stop


def test_laeufer_haelt_bis_zur_zone_fest_schliesst_bei_3r():
    stand = neu()
    t = stand["trades"][0]
    r = t["risiko"]
    weg = [kerze(i, 45740.0 + 40 * i, 45740.0 + 40 * i - 30, 45740.0 + 40 * i, T0) for i in range(1, 60)]
    lb.schritt(stand, [], weg, T0 + timedelta(minutes=61), AUF, VIEW)
    assert t["fest"]["status"] == "GESCHLOSSEN" and t["fest"]["grund"] == "ZIEL_2"
    assert t["fest"]["brutto_r"] == round(0.5 * 1.5 + 0.5 * 3.0, 3)
    assert t["laeufer"]["status"] == "GESCHLOSSEN" and t["laeufer"]["grund"] == "ZIEL_ZONE"
    erwartet = lb.DRITTEL * 1.5 + (1 - lb.DRITTEL) * (47700.0 - 45740.0) / r
    assert abs(t["laeufer"]["brutto_r"] - erwartet) < 1e-3 and t["status"] == "GESCHLOSSEN"
    assert t["laeufer"]["brutto_r"] > t["fest"]["brutto_r"]


def test_laeufer_schliesst_wenn_die_lage_kippt_und_stop_nach_ziel_1_auf_einstand_kosten():
    stand = neu()
    t = stand["trades"][0]
    hoch = t["laeufer"]["ziel_1_preis"] + 5
    lb.schritt(stand, [], [kerze(1, hoch, 45740.0, hoch - 10)], T0 + timedelta(minutes=2), AUF, VIEW)
    assert t["laeufer"]["ziel_1"] and t["laeufer"]["stop_aktiv"] == t["laeufer"]["einstand_kosten"] > 45740.0
    spaeter = [kerze(2, hoch, hoch - 50, hoch - 40)]
    lb.schritt(stand, [], spaeter, T0 + timedelta(minutes=3, seconds=30), GEMISCHT, VIEW)
    assert t["laeufer"]["grund"] == "LAGE_KIPPT" and t["laeufer"]["status"] == "GESCHLOSSEN"
    assert t["fest"]["status"] == "OFFEN" and t["status"] == "OFFEN"  # fest läuft nach eigener Regel weiter


def test_fehlende_kerzen_sind_keine_gekippte_lage():
    for trend in (None, {**AUF, "h4": {"richtung": "UNBEKANNT", "kerzen": 3}}):
        stand = neu()
        bilder = list(stand["bilder"])
        lb.schritt(stand, [], [kerze(1, 45760.0, 45730.0, 45750.0)], T0 + timedelta(minutes=2), trend, VIEW)
        assert stand["trades"][0]["laeufer"]["status"] == "OFFEN" and stand["bilder"] == bilder


def test_zone_am_kurs_ist_nicht_die_naechste():
    hier = {"low": 45700.0, "high": 45730.0, "strength": "stark"}  # Kurs knapp daneben, zählt noch als "am Kurs"
    weiter = {"low": 45100.0, "high": 45200.0, "strength": "stark"}
    text = lb.satz("LONG", {"price": 45740.0, "here": hier, "all": [hier, weiter]})
    assert "am Kurs Zone 45700.0" in text and "unten ab 45200" in text and "ab 45730" not in text


def test_stop_vor_ziel_und_kein_blick_nach_vorn():
    stand = neu()
    t = stand["trades"][0]
    # Kerze noch nicht geschlossen bei at: wird nicht gelesen
    lb.schritt(stand, [], [kerze(1, 50000.0, 40000.0, 45740.0)], T0 + timedelta(minutes=1, seconds=30), AUF, VIEW)
    assert t["laeufer"]["status"] == "OFFEN"
    lb.schritt(stand, [], [kerze(1, 50000.0, 40000.0, 45740.0)], T0 + timedelta(minutes=2), AUF, VIEW)
    assert t["laeufer"]["grund"] == "STOP" and t["fest"]["grund"] == "STOP"
    assert t["laeufer"]["brutto_r"] == -1.0 and t["laeufer"]["netto_r"] < -1.0


def test_ein_laufender_je_richtung_und_ohne_frischen_kurs():
    stand = neu()
    lb.schritt(stand, [besuch(closed="2026-12-11T15:00:30Z")], EINSTIEG, T0, AUF, VIEW)
    assert stand["trades"][1]["status"] == "UEBERSPRUNGEN" and stand["trades"][1]["grund"].startswith("schon ein laufender")
    these = stand["trades"][0]["these"]  # das Signal prüft zusätzlich die These des laufenden Trades
    assert these[0]["art"] == "bestaetigt" and these[0]["kurs"] == 45740.0 and these[0]["note"] == "B"
    assert "these_bestaetigt" not in stand["zaehler"] and stand["zaehler"]["LONG"] == 2
    alt = neu(kerzen=[kerze(-30, 45745.0, 45735.0, 45740.0)])
    assert alt["trades"][0]["grund"].startswith("kein frischer")


def test_update_startet_ab_jetzt_und_bilanz(tmp_path):
    pfad = tmp_path / "tim_lagebild.json"
    alt = besuch(closed="2026-12-11T14:00:00Z")
    stand = lb.update(pfad, [alt], VIEW, EINSTIEG, AUF)
    assert stand["trades"] == [] and stand["bilder"][0]["lage"] == "LONG"
    assert "nächste große Zone oben ab 47700" in stand["bilder"][0]["satz"]
    b = lb.bilanz(lb.laden(pfad))
    assert b["vergleich"]["n"] == 0 and b["bestanden"] is None
    assert lb.render(b)[0].startswith("Lagebild: Lage LONG")


def test_lage_kippt_wird_gespeichert(tmp_path):
    pfad = tmp_path / "tim_lagebild.json"
    lb.update(pfad, [], VIEW, EINSTIEG, AUF)
    stand = lb.laden(pfad)
    stand["seit"] = "2026-12-11T00:00:00Z"
    lb.schritt(stand, [besuch()], EINSTIEG, T0, AUF, VIEW)
    zu._speichern(stand, pfad)
    spaeter = {**VIEW, "as_of": (T0 + timedelta(minutes=1, seconds=30)).isoformat()}
    lb.update(pfad, [], spaeter, [kerze(0, 45760.0, 45730.0, 45750.0)], GEMISCHT)
    assert lb.laden(pfad)["trades"][0]["laeufer"]["grund"] == "LAGE_KIPPT"


# Codex-Prüfung 14.12.: Regressionstests zu den bestätigten Befunden


def test_einstieg_zur_schrittzeit_nicht_rueckdatiert():
    at = T0 + timedelta(seconds=30)
    stand = lb.schritt(lb._leer(), [besuch(closed=at.isoformat())], EINSTIEG, at, AUF, VIEW)
    t = stand["trades"][0]
    assert zu._zeit(t["eroeffnet"]) == at and t["kurs_zeit"] == "2026-12-11T15:00:00Z"


def test_docht_nicht_aus_offener_minute():
    at = T0 + timedelta(seconds=30)

    def stop(rows):
        return lb.schritt(lb._leer(), [besuch(closed=at.isoformat())], rows, at, AUF, VIEW)["trades"][0]["stop"]

    assert stop(EINSTIEG) == stop(EINSTIEG + [kerze(0, 46000.0, 40000.0, 44000.0)])


def test_luecken_bloecke_zaehlen_nicht():
    rows = [kerze(i, 110.0, 90.0, 100.0) for i in (-60, -45, -30, -15)]
    assert lb.session_spanne(zu._kerzen(rows), T0) is None


def test_lage_kippt_zur_schrittzeit():
    stand = neu()
    at = T0 + timedelta(minutes=1, seconds=30)
    lb.schritt(stand, [], [kerze(0, 45760.0, 45730.0, 45750.0)], at, GEMISCHT, VIEW)
    laeufer = stand["trades"][0]["laeufer"]
    assert laeufer["grund"] == "LAGE_KIPPT" and zu._zeit(laeufer["geschlossen"]) == at


def test_neuer_stop_nach_ziel_1_in_derselben_minute():
    stand = neu()
    t = stand["trades"][0]
    hoch = t["laeufer"]["ziel_1_preis"] + 1
    lb.schritt(stand, [], [kerze(1, hoch, 45738.0, 45739.0)], T0 + timedelta(minutes=2), AUF, VIEW)
    assert [t[v].get("grund") for v in ("fest", "laeufer")] == ["EINSTAND", "EINSTAND"]


def test_frist_ohne_kerzen_und_keine_spaeten_ziele():
    stand = neu()
    lb.schritt(stand, [], [], T0 + timedelta(hours=73), AUF, VIEW)
    t = stand["trades"][0]
    assert t["status"] == "GESCHLOSSEN" and t["laeufer"]["grund"] == "ZEIT_OHNE_KURS"
    stand = neu()
    lb.schritt(stand, [], [kerze(73 * 60, 50000.0, 45740.0, 49000.0)], T0 + timedelta(hours=73, minutes=1), AUF, VIEW)
    t = stand["trades"][0]
    assert all(not t[v].get("ziel_1") for v in ("fest", "laeufer"))


def test_kaputte_struktur_nach_bak(tmp_path):
    pfad = tmp_path / "tim_lagebild.json"
    pfad.write_text('{"schema": "tim_lagebild/1", "trades": null}', encoding="utf-8")
    assert lb.laden(pfad)["trades"] == []
    assert not pfad.exists() and any(p.name.endswith(".bak") for p in tmp_path.iterdir())


# Codex-Prüfung 2 (14.12.)


def test_sekundenbruchteile_runden_auf():
    at = T0 + timedelta(milliseconds=500)
    stand = lb.schritt(lb._leer(), [besuch(closed="2026-12-11T15:00:00Z")], EINSTIEG, at, AUF, VIEW)
    t = stand["trades"][0]
    assert zu._zeit(t["eroeffnet"]) >= at
    lb.schritt(stand, [], [kerze(0, 46000.0, 40000.0, 45740.0)], T0 + timedelta(minutes=1, seconds=1), AUF, VIEW)
    assert t["laeufer"]["status"] == "OFFEN"  # Kerze begann vor dem Einstieg


def test_doppelte_minuten_fuellen_keinen_block():
    rows = [kerze(m, 110.0, 90.0, 100.0) for m in (-60, -45, -30, -15) for _ in range(10)]
    assert lb.session_spanne(zu._kerzen(rows), T0) is None


def test_frist_nutzt_keinen_kurs_vor_dem_einstieg_und_nicht_das_fenster():
    stand = neu()
    lb.schritt(stand, [], [kerze(-5, 49000.0, 49000.0, 49000.0)], T0 + timedelta(hours=73), AUF, VIEW)
    assert stand["trades"][0]["fest"]["grund"] == "ZEIT_OHNE_KURS"
    stand = neu()
    lb.schritt(stand, [], [kerze(1, 45810.0, 45790.0, 45800.0)], T0 + timedelta(minutes=3), AUF, VIEW)
    lb.schritt(stand, [], [], T0 + timedelta(hours=25), AUF, VIEW)  # Kerze schon aus dem Fenster
    fest = stand["trades"][0]["fest"]
    assert fest["grund"] == "ZEIT" and fest["ausstieg"] == 45800.0


def test_sekunden_versatz_ist_dieselbe_minute():
    rows = [{"open_time": T0 + timedelta(minutes=m, milliseconds=ms), "high": 110.0, "low": 90.0, "close": 100.0}
            for m in (-60, -45, -30, -15) for ms in range(0, 10_000, 1000)]
    assert lb.session_spanne(zu._kerzen(rows), T0) is None


def test_gegensignal_wird_am_laufenden_trade_vermerkt_und_aendert_nichts():
    stand = neu()
    t = stand["trades"][0]
    vorher = {k: dict(t[k]) for k in ("fest", "laeufer")}
    lb.schritt(stand, [besuch(von="unten", closed="2026-12-11T15:00:40Z")], EINSTIEG, T0, AUF, VIEW)
    assert t["these"][-1]["art"] == "gegensignal" and t["these"][-1]["richtung"] == "SHORT"
    assert {k: t[k] for k in ("fest", "laeufer")} == vorher and len(stand["trades"]) == 1


def test_einstieg_haelt_trend_und_besuch_fuer_die_erklaerung():
    t = neu()["trades"][0]
    assert t["trend"]["tag"]["richtung"] == "AUF" and t["besuch"]["von"] == "oben" and t["besuch"]["tief"] == 45600.0


def test_veralteter_kurs_ist_keine_bestaetigung():
    stand = neu()
    lb.schritt(stand, [besuch(closed="2026-12-11T15:00:30Z")], EINSTIEG, T0, AUF, {**VIEW, "price_stale": True})
    assert stand["trades"][1]["grund"].startswith("Level-Übersicht") and stand["trades"][0]["these"] == []


def test_gegensignal_auch_ohne_lage_und_an_jedem_offenen_trade():
    stand = neu()
    lb.schritt(stand, [besuch(von="unten", closed="2026-12-11T15:00:40Z")], EINSTIEG, T0, {}, VIEW)  # Lage NEUTRAL
    assert stand["trades"][0]["these"][-1]["art"] == "gegensignal"
    assert stand["zaehler"].get("ohne_lage") == 1 and len(stand["trades"]) == 1


def test_trade_liste_bleibt_wie_ohne_these():
    """Die These ist nur Zusatz: ohne these-Felder ist die Liste dieselbe wie vor 1.1 (Aufbewahrung, Bilanz)."""
    stand = neu()
    for i in range(3):
        lb.schritt(stand, [besuch(closed=f"2026-12-11T15:00:3{i}Z")], EINSTIEG, T0, AUF, VIEW)
    assert [t["status"] for t in stand["trades"]] == ["OFFEN"] + ["UEBERSPRUNGEN"] * 3
    assert len(stand["trades"][0]["these"]) == 3


def test_kaputter_gegenbesuch_bricht_den_schritt_nicht_ab():
    stand = neu()
    kaputt = {**besuch(von="unten", closed="2026-12-11T15:00:40Z"), "labels": 1}
    lb.schritt(stand, [kaputt], EINSTIEG, T0, AUF, VIEW)
    assert stand["zaehler"]["gegen_lage"] == 1 and stand["trades"][0]["these"] == []


def test_kaputte_these_bricht_den_schritt_nicht_ab():
    stand = neu()
    stand["trades"][0]["these"] = None
    lb.schritt(stand, [besuch(closed="2026-12-11T15:00:30Z")], EINSTIEG, T0, AUF, VIEW)
    assert stand["trades"][0]["these"][0]["art"] == "bestaetigt" and stand["trades"][1]["status"] == "UEBERSPRUNGEN"


def test_nachziehen_zieht_ab_3r_nach_und_laeufer_bleibt_unberuehrt():
    stand = neu()
    t = stand["trades"][0]
    r = t["risiko"]
    assert t["nachziehen"]["stop_aktiv"] == t["laeufer"]["stop_aktiv"] and t["nachziehen"]["ziel_rest"] == 47700.0
    # hoch bis 6 R (unter der Ziel-Zone), dann zurück bis 2 R
    oben = 45740.0 + 6 * r
    weg = [kerze(1, 45740.0 + 2 * r, 45735.0, 45740.0 + 2 * r), kerze(2, oben, 45740.0 + 2 * r, oben - 5),
           kerze(3, oben - 5, 45740.0 + 2 * r, 45740.0 + 2 * r)]
    lb.schritt(stand, [], weg, T0 + timedelta(minutes=4), AUF, VIEW)
    n = t["nachziehen"]
    assert n["status"] == "GESCHLOSSEN" and n["grund"] == "NACHGEZOGEN"
    assert abs(n["ausstieg"] - (45740.0 + 4.5 * r)) < 0.02
    assert abs(n["brutto_r"] - (lb.DRITTEL * 1.5 + (1 - lb.DRITTEL) * 4.5)) < 1e-2
    assert t["laeufer"]["status"] == "OFFEN" and t["laeufer"]["stop_aktiv"] == t["laeufer"]["einstand_kosten"]
    b = lb.bilanz(stand)
    assert b["vergleich"]["n"] == 0 and b["nachziehen"]["offen"] == 0


def test_nachziehen_stop_aus_frueherer_minute_und_alter_trade_ohne_bein():
    stand = neu()
    t = stand["trades"][0]
    r = t["risiko"]
    oben = 45740.0 + 4 * r
    lb.schritt(stand, [], [kerze(1, oben, 45735.0, oben - 1)], T0 + timedelta(minutes=2), AUF, VIEW)
    assert t["nachziehen"]["stop_aktiv"] == round(45740.0 + 2.5 * r, 2) and t["nachziehen"]["status"] == "OFFEN"
    lb.schritt(stand, [], [kerze(2, oben - 1, 45740.0 + 2 * r, 45740.0 + 2 * r)], T0 + timedelta(minutes=3), AUF, VIEW)
    assert t["nachziehen"]["grund"] == "NACHGEZOGEN" and t["nachziehen"]["ausstieg"] == round(45740.0 + 2.5 * r, 2)
    alt = neu()
    alt["trades"][0].pop("nachziehen")
    lb.schritt(alt, [], [kerze(1, oben, 45735.0, oben - 1)], T0 + timedelta(minutes=2), AUF, VIEW)
    assert "nachziehen" not in alt["trades"][0] and lb.bilanz(alt)["nachziehen"]["n"] == 0
