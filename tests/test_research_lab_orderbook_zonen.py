"""zonen-liquiditaet/2: Bid/Ask-Liquidität in der Zone ausgeführt, entfernt, nachgelegt (synthetisches Orderbuch)."""
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

from src.dashboard import signal_akte, zonen_urteil
from src.research_lab.orderbook import zonen_liquiditaet as zl

T0 = int(datetime(2026, 12, 7, 21, 10, tzinfo=timezone.utc).timestamp() * 1000)  # Besuchsbeginn
F = (T0 // 1000) // 300 * 300  # erstes 5-Minuten-Fenster


def snap(t):
    return {"kind": "snapshot", "recv_ms": t, "msg": {"lastUpdateId": 100,
            "bids": [["47450.0", "10"], ["47400.0", "10"], ["47000.0", "50"]], "asks": [["47700.0", "5"], ["47710.0", "5"]]}}


def depth(t, u, bids=(), asks=()):
    return {"kind": "depth", "recv_ms": t, "msg": {"E": t, "U": u, "u": u, "pu": u - 1,
                                                   "b": [list(b) for b in bids], "a": [list(a) for a in asks]}}


def aus(menge):
    """Ausgeführtes für alle ganzen Fenster des Besuchs (sonst bleibt es offen)."""
    return {F + k * 300: (menge if k == 0 else 0.0) for k in range(6)}


def pfad(nachlegen):
    rows = [snap(T0 - 60_000), {"kind": "depth", "recv_ms": T0 - 50_000,
                                "msg": {"E": T0 - 50_000, "U": 100, "u": 101, "pu": 99, "b": [], "a": []}}]
    u, t = 102, T0
    for i in range(30):  # 30 Minuten, jede Minute eine Meldung
        t = T0 + i * 60_000
        if i == 5:
            rows.append(depth(t, u, bids=[("47450.0", "4")]))  # 6 BTC weg (Verkäufer schlagen zu)
        elif i == 6 and nachlegen:
            rows.append(depth(t, u, bids=[("47450.0", "12")]))  # 8 BTC nachgelegt
        elif i == 6:
            rows.append(depth(t, u, bids=[("47400.0", "1")]))  # 9 BTC weggezogen
        else:
            rows.append(depth(t, u, bids=[("47000.0", "50")]))  # außerhalb der Zone, nur Herzschlag
        u += 1
    return rows, t


def test_nachgelegt_wenn_die_bids_wieder_aufgefuellt_werden():
    rows, ende = pfad(nachlegen=True)
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, aus(6.0))
    assert out["status"] == "GEMESSEN" and out["wort"] == "nachgelegt"
    assert out["start_btc"] == 20.0 and out["ende_btc"] == 22.0
    assert out["abnahme_btc"] == 6.0 and out["ausgefuehrt_btc"] == 6.0 and out["entfernt_btc"] == 0.0
    assert out["nachgelegt_btc"] == 8.0


def test_weggezogen_wenn_mehr_entfernt_als_ausgefuehrt_wird():
    rows, ende = pfad(nachlegen=False)
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, aus(6.0))
    assert out["wort"] == "weggezogen" and out["entfernt_btc"] == 9.0 and out["ende_btc"] == 5.0


def test_aufgezehrt_und_offen_ohne_footprint():
    rows, ende = pfad(nachlegen=False)
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, aus(15.0))
    assert out["wort"] == "aufgezehrt" and out["entfernt_btc"] == 0.0
    assert zl.messen(rows, 47300, 47575, "bids", T0, ende, None)["wort"] == "offen"


def test_kettenbruch_macht_die_messung_lueckenhaft():
    rows, ende = pfad(nachlegen=True)
    rows.insert(5, {"kind": "gap", "from_ms": T0, "to_ms": T0 + 20 * 60_000})
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, {F: 6.0})
    assert out["status"] == "LUECKENHAFT" and "wort" not in out


def test_nachtragen_schreibt_eigene_datei_und_akte_uebernimmt(tmp_path):
    rows, ende = pfad(nachlegen=True)
    archiv = tmp_path / "ob" / "BTCUSDT"
    archiv.mkdir(parents=True)
    with gzip.open(archiv / f"2026-12-07.{T0 - 120_000}.jsonl.gz", "wt") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    iso = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
    akte = {"zone": {"low": 47300.0, "high": 47575.0}, "reaktion": {"extrem": 47320.0}, "richtung": "LONG",
            "zeit": {"zone_betreten": iso(T0), "urteil": iso(ende)}, "fenster_zone": [[F, 6.0, 1.0]],
            "orderbuch": {"status": "NICHT_GEMESSEN"}, "daten": {"fehlend": ["Orderbuch"], "status": "TEILWEISE"}, "warnungen": []}
    trade = {"id": "abc", "richtung": "LONG", "eroeffnet": iso(ende), "einstieg": 47575.0, "status": "OFFEN", "akte": akte}
    journal = tmp_path / "journal"
    journal.mkdir()
    # Perp-Handelsspeicher (derselbe Markt wie das Buch): 6 BTC Taker-Verkäufe im Band im Fenster F+300
    perp = tmp_path / "perp_flow"
    perp.mkdir()
    zeilen_perp = [[F + k * 300, 48000.0, 1.0, 1.0] for k in range(6)] + [[F + 300, 47450.0, 6.0, 1.0]]
    (perp / "perp-2026-12-07.json.gz").write_bytes(gzip.compress(json.dumps({"day": "2026-12-07", "rows": zeilen_perp}).encode()))
    (journal / "tim_zonen_urteil.json").write_text(json.dumps({**zonen_urteil._leer(), "trades": [trade]}))
    spaeter = datetime.fromtimestamp(ende / 1000, timezone.utc) + zl.WARTEN
    assert zl.nachtragen(journal, tmp_path / "ob", now=spaeter - zl.WARTEN)["neu"] == 0  # zu früh: Archiv evtl. unvollständig
    out = zl.nachtragen(journal, tmp_path / "ob", now=spaeter)
    assert out["neu"] == 1 and zl.nachtragen(journal, tmp_path / "ob", now=spaeter)["neu"] == 0  # jeder Trade nur einmal
    messung = json.loads((journal / zl.SIDECAR).read_text())["abc"]
    assert messung["status"] == "GEMESSEN" and messung["wort"] == "nachgelegt" and messung["ausgefuehrt_btc"] == 6.0
    stand = zonen_urteil.laden(journal / "tim_zonen_urteil.json")
    assert zonen_urteil._orderbuch_uebernehmen(stand, journal) == 1
    a = stand["trades"][0]["akte"]
    assert a["orderbuch"]["wort"] == "nachgelegt" and a["daten"]["status"] == "VOLLSTAENDIG"
    assert "Order book (bids in zone): executed" in "\n".join(signal_akte.text_en({**a, "aggressiv": {}, "reaktion": {}}))


def test_randfenster_und_leerer_footprint():
    rows, ende = pfad(nachlegen=False)
    # Besuch beginnt mitten im ersten Fenster: dessen Abnahme zählt nicht, weil der Footprint es auch nicht zählt
    out = zl.messen(rows, 47300, 47575, "bids", T0 + 90_000, ende, {F + 300: 0.0})
    assert out["abnahme_btc"] == 15.0 and out["fenster"] == 4
    trade = {"richtung": "LONG", "zone": {"low": 47300.0, "high": 47575.0},
             "akte": {"zone": {"low": 47300.0, "high": 47575.0}, "fenster_zone": [],
                      "zeit": {"zone_betreten": "2026-12-07T21:10:00Z", "urteil": "2026-12-07T21:39:00Z"}}}
    assert zl.fuer_trade(Path("/nicht/da"), trade, None)["status"] == "LUECKENHAFT"


def test_abgeschnittenes_segment_bricht_nicht_ab(tmp_path):
    rows, ende = pfad(nachlegen=True)
    ordner = tmp_path / "BTCUSDT"
    ordner.mkdir()
    daten = gzip.compress("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows).encode())
    (ordner / f"2026-12-07.{T0}.jsonl.gz").write_bytes(daten[:-8])  # ohne gzip-Ende wie beim laufenden Segment
    gelesen = list(zl.zeilen(tmp_path, "BTCUSDT", T0, ende))
    assert len(gelesen) > 10


def test_ohne_perp_speicher_kein_wort_und_ohne_ganzes_fenster_zu_kurz():
    rows, ende = pfad(nachlegen=False)
    # ein Fenster fehlt im Ausgeführten: kein Wort (P41: Spot-Footprint ist ein anderer Markt, nicht als Ersatz)
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, {F: 6.0})
    assert out["wort"] == "offen" and out["entfernt_btc"] is None
    kurz = zl.messen(rows, 47300, 47575, "bids", T0 + 60_000, T0 + 8 * 60_000, {F: 6.0, F + 300: 0.0})
    assert kurz["status"] == "ZU_KURZ" and "wort" not in kurz


def test_fenster_mit_buchluecke_zaehlt_nicht():
    rows, ende = pfad(nachlegen=True)
    voll = {F + k * 300: 0.0 for k in range(6)}
    voll[F + 300] = 6.0
    # nach Minute 10 reißt die Kette, ein neuer Snapshot setzt ab Minute 11 wieder auf
    rows[13:13] = [{"kind": "gap", "from_ms": T0 + 600_000, "to_ms": T0 + 600_000, "reason": "stall"},
                   {"kind": "snapshot", "recv_ms": T0 + 630_000, "msg": {"lastUpdateId": 113,
                    "bids": [["47450.0", "12"], ["47400.0", "10"], ["47000.0", "50"]], "asks": [["47700.0", "5"]]}}]
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, voll)
    assert out["status"] == "GEMESSEN" and out["fenster_mit_luecke"] == 1 and out["fenster"] == 4
    assert out["wort"] == "nachgelegt"


def test_luecke_vor_dem_besuch_kostet_kein_fenster():
    # P41-R2 N1: eine gap-Zeile früher am Tag (Buch danach wieder synchron) darf kein Fenster des Besuchs hinauswerfen
    rows, ende = pfad(nachlegen=True)
    rows.insert(0, {"kind": "gap", "from_ms": T0 - 5 * 3_600_000, "to_ms": T0 - 5 * 3_600_000 + 1_000, "reason": "stall"})
    out = zl.messen(rows, 47300, 47575, "bids", T0, ende, aus(6.0))
    assert out["status"] == "GEMESSEN" and out["fenster"] == 5 and out["fenster_mit_luecke"] == 0
    # steht das Buch bei Besuchsbeginn noch nicht, fehlt das erste Fenster wirklich
    spaet = [r for r in rows if r["kind"] != "snapshot"]
    spaet.insert(4, {"kind": "snapshot", "recv_ms": T0 + 60_000, "msg": {"lastUpdateId": 104,
                     "bids": [["47450.0", "10"], ["47400.0", "10"]], "asks": [["47700.0", "5"]]}})
    out2 = zl.messen(spaet, 47300, 47575, "bids", T0, ende, aus(6.0))
    assert out2["fenster_mit_luecke"] == 1
