"""S51: Holdout-Sperre, Bündeln, Trend, Trade-Rechnung, Holm (synthetische Daten)."""
from __future__ import annotations

import gzip
from datetime import datetime, timedelta, timezone

import pytest

from src.research_lab.studies import s51

T0 = datetime(2021, 3, 1, tzinfo=timezone.utc)


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def _bars(preise, start=T0):
    return [(_ms(start) + i * s51.BAR_MS, p, p * 1.001, p * 0.999, p) for i, p in enumerate(preise)]


def test_lade_bars_sperrt_holdout(tmp_path):
    kopf = "open_ms,open,high,low,close,buy,sell,trades,last_ts_ms\n"
    (tmp_path / "2024-12-31.csv.gz").write_bytes(gzip.compress((kopf + f"{_ms(datetime(2024,12,31,23,55,tzinfo=timezone.utc))},1,2,0.5,1.5,0,0,0,0\n").encode()))
    (tmp_path / "2025-01-01.csv.gz").write_bytes(b"kein gzip, darf nie geoeffnet werden")
    bars = s51.lade_bars(tmp_path)
    assert len(bars) == 1 and bars[0][4] == 1.5
    (tmp_path / "2024-12-30.csv.gz").write_bytes(gzip.compress((kopf + f"{_ms(datetime(2025,1,1,tzinfo=timezone.utc))},1,1,1,1,0,0,0,0\n").encode()))
    with pytest.raises(ValueError):
        s51.lade_bars(tmp_path)


def test_buendeln_nur_vollstaendig():
    bars = _bars([100 + i for i in range(6)])
    b15 = s51.buendeln(bars, 15)
    assert len(b15) == 2 and b15[0][1] == 100 and b15[0][4] == 102 and b15[0][2] == pytest.approx(102 * 1.001)
    assert len(s51.buendeln(bars[:5], 15)) == 1  # zweite Gruppe unvollständig
    assert s51.buendeln(bars[:2] + bars[3:], 15)[0][0] != _ms(T0)  # Lücke -> Gruppe fällt weg


def test_tagestrend_und_lage():
    tage = 25
    preise = [100.0] * (288 * 20) + [200.0] * (288 * (tage - 20))
    trend = s51.tagestrend(_bars(preise))
    tag20 = (T0 + timedelta(days=19)).date().isoformat()
    tag21 = (T0 + timedelta(days=20)).date().isoformat()
    assert tag20 in trend and trend[tag20] == "AB"  # Schluss == EMA -> nicht darüber
    assert trend[tag21] == "AUF"
    at = T0 + timedelta(days=21, hours=3)  # Vortag = Tag 21
    assert s51.trend_bei(trend, at, "LONG") == "mit"
    assert s51.trend_bei(trend, at, "SHORT") == "gegen"
    assert s51.trend_bei(trend, T0 + timedelta(days=21), "LONG") == "mit"  # Mitternacht: Vortag ist abgeschlossen
    assert s51.trend_bei(trend, T0 + timedelta(days=1), "LONG") == "unbekannt"


def _kandidat(richtung, einstieg, extrem, naechster, eroeffnet):
    return {"richtung": richtung, "einstieg": einstieg, "extrem": extrem, "naechster": naechster,
            "eroeffnet": eroeffnet, "trend": "mit"}


def test_handeln_short_ziel2_und_kosten():
    # Einstieg 100, Extrem 100.4 -> Stop 100.5004, Risiko 0.5004; Kurs fällt stetig
    bars = [(_ms(T0) + i * s51.BAR_MS, 100 - i * 0.2, 100 - i * 0.2 + 0.05, 100 - i * 0.2 - 0.2, 100 - i * 0.2 - 0.2)
            for i in range(30)]
    t = s51.handeln(_kandidat("SHORT", 100.0, 100.4, 1, T0), bars, 0.0025)
    assert t["grund"] == "ZIEL_2"
    assert t["risiko"] == pytest.approx(0.5004, rel=1e-6)
    assert t["brutto_r"] == pytest.approx(0.5 * 1.5 + 0.5 * 3.0)
    assert t["kosten_r"] == pytest.approx(2 * (s51.FEE + s51.SLIP) * 100 / 0.5004)
    assert t["stress_r"] == pytest.approx(t["brutto_r"] - 2 * t["kosten_r"])


def test_handeln_min_stop_und_stop_zuerst():
    # Extrem sehr nah -> Mindeststop 0,6 %; erster Bar berührt Stop und Ziel -> Stop zählt
    bars = [(_ms(T0), 100, 100, 100, 100), (_ms(T0) + s51.BAR_MS, 100, 101, 98, 99)]
    t = s51.handeln(_kandidat("LONG", 100.0, 99.99, 1, T0), bars, 0.006)
    assert t["risiko"] == pytest.approx(0.6)
    assert t["grund"] == "STOP" and t["brutto_r"] == pytest.approx(-1.0)
    assert t["kosten_r"] == pytest.approx((2 * (s51.FEE + s51.SLIP) + s51.STOP_SLIP) * 100 / 0.6)


def test_handeln_zeit_und_offen():
    flach = [(_ms(T0) + i * s51.BAR_MS, 100, 100.01, 99.99, 100) for i in range(400)]
    t = s51.handeln(_kandidat("LONG", 100.0, 99.0, 1, T0), flach, 0.0025)
    assert t["grund"] == "ZEIT" and t["geschlossen"] == T0 + timedelta(hours=24)
    assert s51.handeln(_kandidat("LONG", 100.0, 99.0, 1, T0), flach[:50], 0.0025)["status"] == "OFFEN"


def test_simulieren_ein_trade_je_richtung_und_filter():
    flach = [(_ms(T0) + i * s51.BAR_MS, 100, 100.01, 99.99, 100) for i in range(800)]
    ks = [_kandidat("LONG", 100.0, 99.0, 1, T0), _kandidat("LONG", 100.0, 99.0, 13, T0 + timedelta(hours=1)),
          _kandidat("SHORT", 100.0, 101.0, 13, T0 + timedelta(hours=1)),
          {**_kandidat("LONG", 100.0, 99.0, 300, T0 + timedelta(hours=25)), "trend": "gegen"}]
    ts = s51.simulieren(ks, flach, 0.0025, None)
    assert [(t["richtung"], t["eroeffnet"]) for t in ts] == [("LONG", T0), ("SHORT", T0 + timedelta(hours=1)),
                                                              ("LONG", T0 + timedelta(hours=25))]
    assert len(s51.simulieren(ks, flach, 0.0025, "mit")) == 2


def test_kandidaten_richtung_extrem_einstieg():
    bars = [(_ms(T0) + i * s51.BAR_MS, 100, 100 + i, 100 - i, 100) for i in range(10)]
    v = {"outcome": "abgelehnt", "from": "unten", "opened_at": (T0 + timedelta(minutes=10)).isoformat(),
         "closed_at": T0 + timedelta(minutes=30), "exit_price": 97.5, "low": 99, "high": 101}
    k = s51.kandidaten([v, {**v, "outcome": "akzeptiert"}, {**v, "from": None}], bars, {})
    assert len(k) == 1
    k = k[0]
    assert k["richtung"] == "SHORT" and k["einstieg"] == 97.5 and k["trend"] == "unbekannt"
    assert k["naechster"] == 6  # erster Bar nach dem Besuchsende
    assert k["extrem"] == 105  # Bars 1..5 (schloss nach Besuchsbeginn, bis zum Ende geschlossen)


def test_auswerten_holm_und_mindestzahl(monkeypatch):
    wochen = [T0 + timedelta(days=7 * i) for i in range(60)]

    def fake_sim(ks, bars, m, nur):
        r = 0.5 if m == s51.HYPOTHESEN["H1"] else -0.2
        return [{"eroeffnet": w, "netto_r": r + (0.1 if i % 2 else -0.1), "brutto_r": r + 0.2, "stress_r": r - 0.1,
                 "kosten_r": 0.2, "richtung": "LONG", "grund": "ZEIT"} for i, w in enumerate(wochen)]

    monkeypatch.setattr(s51, "simulieren", fake_sim)
    e = s51.auswerten([], [], "training")
    assert e["H1"]["bestanden"] and e["H1"]["holm_stufe"] == pytest.approx(0.025)
    assert not e["H2"]["bestanden"] and e["H2"]["holm_stufe"] == pytest.approx(0.05)
    assert e["H1"]["n"] == 60 and e["H1"]["je_jahr"]
    e = s51.auswerten([], [], "validierung")
    assert e["H1"]["n"] == 0 and not e["H1"]["bestanden"]


def test_besuche_laufen_mit_level_uebersicht():
    # Seitwärts mit Ausschlägen: die echte Level-Übersicht muss laufen und Besuche liefern
    import math
    preise = [30000 + 400 * math.sin(i / 30) + 150 * math.sin(i / 7) for i in range(288 * 8)]
    bars = [(_ms(T0) + i * s51.BAR_MS, p, p + 40, p - 40, p) for i, p in enumerate(preise)]
    von, bis = T0 + timedelta(days=4), T0 + timedelta(days=5)
    vs = s51.besuche(bars, s51.buendeln(bars, 15), s51.buendeln(bars, 60), von, bis)
    assert vs, "keine Besuche"
    assert all(von <= s51._zeit(v["opened_at"]) < bis for v in vs)
    assert {v["outcome"] for v in vs} <= {"abgelehnt", "akzeptiert"}


def test_handeln_einstand_im_selben_bar_wie_ziel1():
    # Bar erreicht Ziel 1 und Ziel 2, fällt aber auch auf den Einstieg zurück -> Einstand, kein Ziel 2
    bars = [(_ms(T0), 100, 100, 100, 100), (_ms(T0) + s51.BAR_MS, 100, 104, 99.9, 103)]
    t = s51.handeln(_kandidat("LONG", 100.0, 99.0, 1, T0), bars, 0.0)
    assert t["grund"] == "EINSTAND" and t["brutto_r"] == pytest.approx(0.75)
