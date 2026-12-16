"""LSOB-Schatten (src/dashboard/lsob_schatten.py): Sweep, Orderblock, Ausbruch, Rücktest, Papier-Trade mit Kosten."""
from datetime import datetime, timedelta, timezone

from src.dashboard import lsob_schatten as ls

T0 = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)

# 3-Minuten-Kerzen (Eröffnung, Hoch, Tief, Schluss): Swing-Tief bei 3, Sweep bei 7, Reaktion 8, Ausbruch 9, Rücktest 11
LONG = [
    (100.0, 101.0, 99.5, 100.5), (100.5, 101.0, 99.5, 100.4), (100.4, 101.0, 99.5, 100.2),
    (100.0, 100.5, 98.0, 99.5),
    (99.5, 101.0, 99.0, 100.5), (100.5, 101.0, 99.0, 100.2), (100.2, 101.0, 99.0, 100.0),
    (100.0, 100.2, 97.0, 97.8),
    (97.8, 99.0, 97.5, 98.8),
    (98.8, 101.0, 98.7, 100.8),
    (100.8, 101.5, 100.5, 101.2),
    (100.6, 101.0, 100.0, 100.9),
]


def minuten(bars3, start=T0):
    """Jede 3-Minuten-Kerze als drei 1-Minuten-Kerzen mit denselben Werten insgesamt."""
    out = []
    for i, (o, h, lo, c) in enumerate(bars3):
        t = start + timedelta(minutes=3 * i)
        mid = (o + c) / 2
        out.append({"open_time": t, "open": o, "high": h, "low": lo, "close": mid})
        out.append({"open_time": t + timedelta(minutes=1), "open": mid, "high": mid, "low": mid, "close": mid})
        out.append({"open_time": t + timedelta(minutes=2), "open": mid, "high": max(mid, c), "low": min(mid, c), "close": c})
    return out


def gespiegelt(bars3):
    return [(200 - o, 200 - lo, 200 - h, 200 - c) for o, h, lo, c in bars3]


def ende(n):
    return T0 + timedelta(minutes=3 * n)


def frisch():
    return {**ls._leer(), "seit": ls.zu._iso(T0)}


def test_balken_3m_nur_vollstaendige():
    kerzen = minuten(LONG)
    bars = ls.balken_3m(kerzen, ende(len(LONG)))
    assert len(bars) == len(LONG)
    assert bars[7][1:] == LONG[7]
    assert len(ls.balken_3m(kerzen[:-1], ende(len(LONG)))) == len(LONG) - 1   # letzte Kerze unvollständig


def test_long_setup_box_und_stop():
    gefunden = ls.setups(ls.balken_3m(minuten(LONG), ende(len(LONG))))
    assert [s["richtung"] for s in gefunden] == ["LONG"]
    s = gefunden[0]
    assert s["box"] == [97.0, 100.2] and s["stop"] == 100.0 and s["swing"] == 98.0
    assert s["ruecktest_ende"] == ende(12)


def test_short_gespiegelt():
    gefunden = ls.setups(ls.balken_3m(minuten(gespiegelt(LONG)), ende(len(LONG))))
    assert [s["richtung"] for s in gefunden] == ["SHORT"]
    assert gefunden[0]["box"] == [99.8, 103.0] and gefunden[0]["stop"] == 100.0


def test_tief_in_die_box_geschlossen_ungueltig():
    bars = list(LONG)
    bars[10] = (100.8, 101.0, 99.5, 99.6)   # schließt mehr als 10 % in die Box
    assert ls.setups(ls.balken_3m(minuten(bars), ende(len(bars)))) == []


def test_ohne_ablehnungsdocht_kein_signal():
    bars = list(LONG)
    bars[11] = (100.0, 101.0, 100.0, 100.9)   # kein Docht nach unten
    assert ls.setups(ls.balken_3m(minuten(bars), ende(len(bars)))) == []


def test_ohne_ausbruch_kein_signal():
    bars = [b if i < 9 else (98.8, 100.0, 98.5, 99.5) for i, b in enumerate(LONG)]
    assert ls.setups(ls.balken_3m(minuten(bars), ende(len(bars)))) == []


def test_trade_bis_ziel_mit_kosten():
    kerzen = minuten(LONG)
    stand = ls.schritt(frisch(), kerzen, ende(12))
    t = stand["trades"][0]
    assert t["status"] == "OFFEN" and t["einstieg"] == 100.9 and t["stop"] == 100.0
    assert t["ziel"] == 102.7 and t["einstand_bei"] == 101.8
    weiter = kerzen + [{"open_time": ende(12), "open": 100.9, "high": 102.8, "low": 100.95, "close": 102.5}]
    stand = ls.schritt(stand, weiter, ende(12) + timedelta(minutes=1))
    t = stand["trades"][0]
    assert t["status"] == "GESCHLOSSEN" and t["grund"] == "ZIEL" and t["brutto_r"] == 2.0
    assert 0 < t["netto_r"] < 2.0
    assert ls.bilanz(stand)["alle"]["n"] == 1


def test_einstand_nach_1r_endet_beim_einstieg():
    kerzen = minuten(LONG)
    stand = ls.schritt(frisch(), kerzen, ende(12))
    weiter = kerzen + [{"open_time": ende(12), "open": 100.9, "high": 101.9, "low": 100.85, "close": 101.5},
                       {"open_time": ende(12) + timedelta(minutes=1), "open": 101.5, "high": 101.6, "low": 100.5, "close": 100.6}]
    stand = ls.schritt(stand, weiter, ende(12) + timedelta(minutes=2))
    t = stand["trades"][0]
    assert t["grund"] == "EINSTAND" and t["brutto_r"] == 0.0 and t["netto_r"] < 0


def test_stop_vor_ziel():
    kerzen = minuten(LONG)
    stand = ls.schritt(frisch(), kerzen, ende(12))
    weiter = kerzen + [{"open_time": ende(12), "open": 100.9, "high": 100.95, "low": 99.9, "close": 100.0}]
    stand = ls.schritt(stand, weiter, ende(12) + timedelta(minutes=1))
    assert stand["trades"][0]["grund"] == "STOP" and stand["trades"][0]["brutto_r"] == -1.0


def test_zu_kleiner_stop_wird_nicht_gehandelt():
    bars = [tuple(50000 + (p - 100) * 10 for p in b) for b in LONG]   # gleiche Form, Stop nur ~0,02 %
    stand = ls.schritt(frisch(), minuten(bars), ende(12))
    t = stand["trades"][0]
    assert t["status"] == "UEBERSPRUNGEN" and "Stop zu klein" in t["grund"]
    assert stand["zaehler"]["stop_zu_klein"] == 1


def test_spaet_gesehen_und_vor_dem_start_ignoriert():
    kerzen = minuten(LONG) + [{"open_time": ende(12) + timedelta(minutes=i), "open": 100.9, "high": 101.0,
                               "low": 100.8, "close": 100.9} for i in range(8)]
    spaet = ls.schritt(frisch(), kerzen, ende(12) + timedelta(minutes=8))
    assert spaet["trades"][0]["status"] == "UEBERSPRUNGEN" and spaet["trades"][0]["grund"] == "Signal zu spät gesehen"
    alt = ls.schritt({**ls._leer(), "seit": ls.zu._iso(ende(13))}, kerzen, ende(12) + timedelta(minutes=8))
    assert alt["trades"] == []


def test_kein_doppeltes_signal_und_eine_richtung_offen():
    kerzen = minuten(LONG)
    stand = ls.schritt(frisch(), kerzen, ende(12))
    stand = ls.schritt(stand, kerzen, ende(12))
    assert len(stand["trades"]) == 1


def test_update_schreibt_eigene_datei(tmp_path):
    pfad = tmp_path / "tim_lsob_schatten.json"
    assert ls.update(pfad, {}, minuten(LONG)) is None
    stand = ls.update(pfad, {"as_of": ls.zu._iso(ende(11))}, minuten(LONG[:11]))
    assert pfad.is_file() and stand["seit"] and stand["trades"] == []
    stand = ls.update(pfad, {"as_of": ls.zu._iso(ende(12))}, minuten(LONG))
    assert len(stand["trades"]) == 1 and ls.laden(pfad)["trades"][0]["status"] == "OFFEN"


def test_lernschleife_sieht_lsob(tmp_path):
    from src.research_lab.workshop import lernschleife

    pfad = tmp_path / ls.DEFAULT_PATH
    ls.update(pfad, {"as_of": ls.zu._iso(ende(11))}, minuten(LONG[:11]))
    fams = {f["key"]: f for f in lernschleife.collect(tmp_path, ende(11))}
    assert "lsob" in fams and fams["lsob"]["status"] != "FEHLER"


def test_aelteres_offenes_swing_tief_zaehlt():
    # ein jüngeres Swing-Tief bei 99,2, das vor dem Sweep schon unterschritten wurde: das ältere bei 98 gilt
    hoch = (100.0, 101.0, 99.5, 100.5)
    bars = LONG[:4] + [hoch, hoch, hoch, (100.0, 101.0, 99.2, 100.5), hoch, hoch, hoch,
                       (100.0, 101.0, 99.0, 100.2)] + LONG[7:]
    assert 7 in ls._swing_tiefs(ls.balken_3m(minuten(bars), ende(len(bars))))
    gefunden = ls.setups(ls.balken_3m(minuten(bars), ende(len(bars))))
    assert [s["swing"] for s in gefunden] == [98.0]


def test_luecke_in_den_kerzen_kein_signal():
    kerzen = [k for k in minuten(LONG) if not (ende(10) <= k["open_time"] < ende(11))]
    assert ls.setups(ls.balken_3m(kerzen, ende(len(LONG)))) == []
