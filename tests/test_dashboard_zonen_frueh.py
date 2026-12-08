"""S49 zonen-frueh/1: früher Einstieg bei Erschöpfung am Zonenrand (Papier-Schatten, Zonen-Urteil unverändert).

Nachgestellt nach dem Short vom 08.12.2026 (Zone 48.058–48.496, große Käufe beim Ausbruch, dann versiegt, Delta
kippt). Kerzen, Footprint und Blasen sind synthetisch und prüfen nur die Regeln."""
import json
from datetime import datetime, timedelta, timezone

from src.dashboard import zonen_frueh as zf
from src.dashboard import zonen_urteil as zu
from src.research_lab import zonen_frueh_rueckblick as rb
from src.research_lab.workshop import weekly_report

AUF = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
BESUCH = {"opened_at": "2026-12-08T12:00:00Z", "low": 48058.0, "high": 48496.0, "pad": 30.0, "from": "unten",
          "labels": ["1D High"], "hoch": 48100.0, "tief": 48060.0}


def kerzen(bis_min=180, hoch_bei=18, hoch=48147.0):
    """1-Minuten-Kerzen ab 11:50: Anstieg in die Zone bis ``hoch_bei``, danach Abwärtslauf."""
    out = []
    for m in range(-10, bis_min):
        beginn = AUF + timedelta(minutes=m)
        if m <= hoch_bei:
            c = 48000 + (hoch - 48000) * max(m + 10, 0) / (hoch_bei + 10)
            h, l = c + 3, c - 3
            if m == hoch_bei:
                h = hoch
        else:
            c = 48100 - (m - hoch_bei) * 8
            h, l = c + 5, c - 5
        out.append({"open_time": beginn.isoformat(), "high": h, "low": l, "close": c})
    return out


def footprint(kauf_gross=238.0, spaet_kauf=6.0, kipp_ab=5):
    """Footprint-Eimer 11:30–12:55: bis 12:05 Käufer vorn, danach Verkäufer; Blasen: Ausbruch 12:02, Rest 12:18."""
    tag = AUF.date().isoformat()
    rows = []
    for i in range(-6, 12):
        start = AUF + timedelta(minutes=5 * i)
        kauf, verkauf = (30.0, 10.0) if 5 * i < kipp_ab else (8.0, 25.0)
        rows.append([start.timestamp(), 48100.0, verkauf, kauf])
    blasen = [[(AUF + timedelta(minutes=2)).timestamp() * 1000, 48100.0, kauf_gross, 1],
              [(AUF + timedelta(minutes=18)).timestamp() * 1000, 48140.0, spaet_kauf, 1]]
    return {"bucket_seconds": 300, "days": {tag: rows}, "bubbles": {tag: blasen}}


def test_pruefpunkte_volle_grenzen_mit_entscheidzeit():
    punkte = zf.pruefpunkte("2026-12-08T12:01:30Z", AUF + timedelta(minutes=23))
    assert [p.strftime("%H:%M") for p in punkte] == ["12:05", "12:10", "12:15", "12:20"]
    assert zf.pruefpunkte(AUF, AUF + timedelta(minutes=7)) == []


def test_signal_referenzfall_short_bei_erschoepfung():
    liste = zu._kerzen(kerzen())
    assert zf.signal(BESUCH, AUF + timedelta(minutes=15), liste, footprint()) is None  # Ausbruch noch im Fenster
    t = zf.signal(BESUCH, AUF + timedelta(minutes=20), liste, footprint())
    assert t and t["richtung"] == "SHORT" and t["ruleset"] == "zonen-frueh/1"
    assert t["eroeffnet"] == "2026-12-08T12:23:00Z"  # Entscheid t + 3 Min., Schluss der Kerze 12:22
    assert t["stop"] == round(48147.0 * 1.001, 2)  # Hoch des Besuchs mit Docht + 0,1 %
    assert t["erschoepfung"]["lage"] == "ja" and t["druck_btc"]["eigen"] == 244.0
    assert t["ziele"][0] < t["einstieg"] < t["stop"]


def test_kein_signal_ohne_druck_ohne_kipp_oder_ausserhalb():
    liste = zu._kerzen(kerzen())
    t = AUF + timedelta(minutes=20)
    assert zf.signal(BESUCH, t, liste, footprint(kauf_gross=0.0, spaet_kauf=0.0)) is None  # kein Druck
    assert zf.signal(BESUCH, t, liste, footprint(kipp_ab=60)) is None  # Delta kippt nicht
    assert zf.signal(BESUCH, t, liste, footprint(spaet_kauf=200.0)) is None  # Käufer nicht versiegt
    weg = {**BESUCH, "low": 48300.0}  # Kurs schon unter Zone minus Puffer
    assert zf.signal(weg, t, liste, footprint()) is None
    assert zf.signal({**BESUCH, "from": None}, t, liste, footprint()) is None


def test_long_spiegelbild():
    tag = AUF.date().isoformat()
    rows = [[(AUF + timedelta(minutes=5 * i)).timestamp(), 47000.0, *((30.0, 10.0) if 5 * i < 5 else (8.0, 25.0))] for i in range(-6, 12)]
    store = {"bucket_seconds": 300, "days": {tag: rows},
             "bubbles": {tag: [[(AUF + timedelta(minutes=2)).timestamp() * 1000, 47050.0, 300.0, -1]]}}
    ks = [{"open_time": (AUF + timedelta(minutes=m)).isoformat(), "high": 47060.0, "low": 47040.0, "close": 47050.0} for m in range(-10, 40)]
    besuch = {**BESUCH, "low": 46900.0, "high": 47100.0, "from": "oben"}
    t = zf.signal(besuch, AUF + timedelta(minutes=20), zu._kerzen(ks), store)
    assert t and t["richtung"] == "LONG" and t["stop"] < t["einstieg"] < t["ziele"][0]
    assert t["risiko"] >= round(47050.0 * zu.MIN_STOP, 2) - 0.01  # Mindest-Stop greift


def test_folgen_bis_ziel_2_mit_kosten():
    liste = zu._kerzen(kerzen(bis_min=300))
    t = zf.signal(BESUCH, AUF + timedelta(minutes=20), liste, footprint())
    zf.folgen(t, liste, AUF + timedelta(hours=6))
    assert t["status"] == "GESCHLOSSEN" and t["grund"] == "ZIEL_2"
    assert t["brutto_r"] == round(0.5 * 1.5 + 0.5 * 3.0, 3)
    assert t["netto_r"] < t["brutto_r"]


def test_schritt_live_einmal_je_besuch_und_nur_juengster_punkt(tmp_path):
    pfad = tmp_path / "frueh.json"
    ks = kerzen(bis_min=40)
    view = {"as_of": "2026-12-08T12:23:30Z", "price": 48064.0}
    stand = zf.update(pfad, [BESUCH], view, ks, footprint(), {"tag": {"richtung": "AB"}})
    assert len(stand["trades"]) == 1 and stand["trades"][0]["trend_tag"] == "mit"
    assert stand["geprueft"][zf.besuch_kennung(BESUCH)] == "TRADE"
    stand = zf.update(pfad, [BESUCH], {"as_of": "2026-12-08T12:28:30Z", "price": 48020.0}, kerzen(bis_min=45), footprint())
    assert len(stand["trades"]) == 1  # derselbe Besuch nie zweimal
    gespeichert = json.loads(pfad.read_text())
    assert gespeichert["ruleset"] == "zonen-frueh/1"


def test_schritt_holt_alte_pruefpunkte_nicht_nach(tmp_path):
    # Laufzeit hing: Entscheidzeit von 12:20 (12:23) liegt mehr als 5 Min. zurück -> kein Trade aus altem Kurs
    stand = zf.update(tmp_path / "f.json", [BESUCH], {"as_of": "2026-12-08T12:24:30Z", "price": 48064.0},
                      kerzen(bis_min=40), footprint(kipp_ab=60))
    assert stand["trades"] == []
    stand = zf.update(tmp_path / "g.json", [BESUCH], {"as_of": "2026-12-08T12:24:30Z", "price": 48064.0, "price_stale": True},
                      kerzen(bis_min=40), footprint())
    assert stand["trades"] == []  # veralteter Kurs: nichts entscheiden


def test_rueckblick_frueh_gegen_spaet_und_bilanz():
    besuch = {**BESUCH, "closed_at": "2026-12-08T12:40:00Z", "outcome": "abgelehnt", "exit_price": 47920.0}
    tages = [{"close_time": (AUF - timedelta(days=d)).isoformat(), "close": 50000.0 + 100 * d} for d in range(30, 0, -1)]
    erg = rb.rechnen([besuch], footprint(), kerzen(bis_min=300), tages)
    assert len(erg["frueh"]) == 1 and len(erg["spaet"]) == 1
    f, s = erg["frueh"][0], erg["spaet"][0]
    assert f["einstieg"] > s["einstieg"]  # früher = höher beim Short
    assert f["trend_tag"] == "mit"  # Tagestrend abwärts
    aus = rb.auswerten(erg)
    assert aus["F"]["n"] == 0 and aus["referenztag"]["F"]["n"] == 1  # Referenzfall-Tag zählt nicht ins Urteil
    assert aus["F"]["kandidat"] is False  # unter 30 Trades nie Kandidat
    assert aus["referenztag"]["F"]["summe_stress_r"] < aus["referenztag"]["F"]["summe_protokoll_r"] <= aus["referenztag"]["F"]["summe_netto_r"]
    assert aus["gepaart"]["n"] == 0  # gepaart ebenfalls ohne Referenztag
    b = zf.bilanz({"trades": erg["frueh"]})
    assert b["alle"]["n"] == 1 and zf.render(b)


def test_bootstrap_untergrenze():
    trades = [{"eroeffnet": f"2026-12-{d:02d}T10:00:00Z", "netto_r": 1.0} for d in range(1, 11)]
    assert rb.bootstrap_untergrenze(trades) == 1.0
    assert rb.bootstrap_untergrenze(trades[:1]) is None


def test_wochenbericht_block():
    stand = {"trades": [{"status": "GESCHLOSSEN", "netto_r": 0.5, "richtung": "SHORT", "trend_tag": "mit"}]}
    rep = {"zonen_frueh": weekly_report._zonen_frueh(stand)}
    assert rep["zonen_frueh"]["alle"]["n"] == 1


def test_rueckblick_ordnet_nach_einstieg_ein_offener_je_richtung():
    # Besuch A beginnt früher, sein Früh-Trade kommt aber später als der von B: B zuerst, A gesperrt
    a = {**BESUCH, "closed_at": "2026-12-08T12:40:00Z", "outcome": "abgelehnt"}
    b = {**BESUCH, "opened_at": "2026-12-08T11:58:00Z", "low": 48000.0, "closed_at": "2026-12-08T12:40:00Z", "outcome": "abgelehnt"}
    erg = rb.rechnen(sorted([a, b], key=lambda v: v["opened_at"]), footprint(), kerzen(bis_min=300), [])
    assert len(erg["frueh"]) == 1  # dieselbe Bewegung nur einmal


def test_live_einstieg_zum_kurs_bei_der_entscheidung(tmp_path):
    stand = zf.update(tmp_path / "f.json", [BESUCH], {"as_of": "2026-12-08T12:24:50Z", "price": 48040.0},
                      kerzen(bis_min=40), footprint())
    t = stand["trades"][0]
    assert t["eroeffnet"] == "2026-12-08T12:24:00Z"  # nicht rückwirkend 12:23
    spaeter = zf.update(tmp_path / "g.json", [BESUCH], {"as_of": "2026-12-08T12:25:10Z", "price": 48040.0},
                        kerzen(bis_min=40), footprint())
    assert spaeter["trades"] == []  # mehr als 2 Minuten nach t + 3: nicht nachholen


def test_perp_untergrenze_einheitlich_ueber_tage():
    voll = [[i, 100.0, 1000.0 + i, 1] for i in range(2500)]  # gekürzter Tag: 2.000.-größte = 100*(1000+500)
    duenn = [[1, 100.0, 5000.0, 1]]
    assert rb.perp_untergrenze({"a": voll, "b": duenn}) == 100.0 * 1500.0
    assert rb.perp_untergrenze({"b": duenn}) == 100_000.0


def test_perp_store_liest_tage_und_filtert(tmp_path):
    import gzip
    (tmp_path / "archive").mkdir()
    for ordner, tag in ((tmp_path, "2026-12-08"), (tmp_path / "archive", "2026-12-07")):
        daten = {"day": tag, "rows": [[1.0, 48100.0, 1.0, 2.0]], "bubbles": [[1000.0, 48000.0, 3.0, 1], [2000.0, 48000.0, 1.0, -1]]}
        (ordner / f"perp-{tag}.json.gz").write_bytes(gzip.compress(json.dumps(daten).encode()))
    store, info = rb.perp_store(tmp_path, AUF - timedelta(days=2), AUF + timedelta(days=1))
    assert sorted(store["days"]) == ["2026-12-07", "2026-12-08"]
    assert all(r[1] * r[2] >= 100_000 for rows in store["bubbles"].values() for r in rows)
    assert info["untergrenze_usd"] == 100_000 and "2026-12-06" in info["fehlende_tage"]


def test_rechnen_s_liest_spot_f_liest_perp_und_diagnose():
    besuch = {**BESUCH, "closed_at": "2026-12-08T12:40:00Z", "outcome": "abgelehnt"}
    leer = {"bucket_seconds": 300, "days": {}, "bubbles": {}}
    erg = rb.rechnen([besuch], leer, kerzen(bis_min=300), [], spot=footprint())
    assert erg["frueh"] == [] and len(erg["spaet"]) == 1  # F ohne Futures-Daten kein Signal, S aus Spot
    d = rb.diagnose(besuch, footprint(), kerzen(bis_min=60))
    assert any(p["signal"] for p in d["pruefpunkte"]) and d["je_5_minuten"]
