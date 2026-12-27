"""src/coin_tools: Trade durchrechnen und Coin-News (ohne Netz)."""

from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from urllib.error import HTTPError

import pytest

np = pytest.importorskip("numpy")

from src.coin_tools import coin_news, kerzen, trade_check  # noqa: E402
from src.coin_tools.kerzen import KerzenFehler  # noqa: E402
from src.coin_tools.trade_check import KOSTEN_NORMAL, KOSTEN_STOP, Plan  # noqa: E402

START = 1_700_006_400  # volle Stunde


def lauf(tage=50, drift=0.0, seed=1):
    """Zufallskerzen (15 Minuten), Kurs um 100."""
    rng = np.random.default_rng(seed)
    n = tage * 96
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.002, n)))
    offen = np.concatenate([[100], close[:-1]])
    spanne = np.exp(np.abs(rng.normal(0, 0.001, (2, n))))
    return np.column_stack([START + np.arange(n) * 900, offen, np.maximum(offen, close) * spanne[0],
                            np.minimum(offen, close) / spanne[1], close])


def test_plan_richtung_und_ablehnung():
    assert Plan(100, 99, 102).long and not Plan(100, 101, 98).long
    assert Plan(100, 99, 102).crv == pytest.approx(2)
    for falsch in ((100, 101, 102), (100, 100, 102), (100, 99, 98), (0, -1, 1), (100, 99, float("nan"))):
        with pytest.raises(ValueError):
            Plan(*falsch)


def test_noetige_trefferquote_macht_den_erwartungswert_null():
    plan = Plan(100, 99, 102)
    p = plan.noetige_trefferquote
    assert p * (2 - KOSTEN_NORMAL / 0.01) - (1 - p) * (1 + KOSTEN_STOP / 0.01) == pytest.approx(0)
    assert Plan(100, 99, 100.1).noetige_trefferquote == float("inf")


def test_groesse_haelt_verlust_samt_kosten_und_hebelgrenze():
    plan = Plan(100, 99, 102)
    g = trade_check.positionsgroesse(plan, 2)
    assert g["menge"] * 1 + g["wert"] * KOSTEN_STOP == pytest.approx(2)
    eng = trade_check.positionsgroesse(Plan(100, 99.9, 101), 2, konto=20)
    assert eng["begrenzt"] and eng["wert"] == 200 and eng["verlust"] < 2
    with pytest.raises(ValueError):
        trade_check.positionsgroesse(plan, 0)


def test_ausgang_zaehlt_stop_bei_gleicher_kerze():
    plan = Plan(100, 99, 102)
    high = np.array([[1.0, 1.03], [1.03, 1.0], [1.03, 1.0], [1.0, 1.005]])
    low = np.array([[0.98, 1.0], [0.995, 0.98], [0.98, 1.0], [0.995, 0.995]])
    close = np.array([[1.0, 1.0], [1.0, 1.0], [1.0, 1.0], [1.0, 1.005]])
    r = trade_check._ausgang(plan, np.ones((4, 2)), high, low, close)
    assert (r["ziel"], r["stop"], r["offen"], r["unklar"]) == (0.25, 0.5, 0.25, 0.25)
    assert r["brutto_r"] == pytest.approx((-1 + 2 - 1 + 0.5) / 4)


@pytest.mark.parametrize("drift", [0.0, 0.0002, -0.0002])
def test_nachspielen_bevorzugt_keine_richtung(drift):
    kerzen_ = lauf(drift=drift)
    long = trade_check.nachspielen(Plan(100, 99, 102), kerzen_, 24)
    short = trade_check.nachspielen(Plan(100, 101, 98), kerzen_, 24)
    assert abs(long["brutto_r"]) < 0.08 and abs(short["brutto_r"]) < 0.08
    assert abs(long["ziel"] - short["ziel"]) < 0.03
    assert long["netto_r"] < long["brutto_r"]
    assert long["netto_r"] == trade_check.nachspielen(Plan(100, 99, 102), kerzen_, 24)["netto_r"]


def test_rueckblick_nutzt_nur_kerzen_nach_dem_start():
    kerzen_ = lauf(tage=2)
    kerzen_[:, 1:] = 100.0
    kerzen_[96, 2] = 103.0  # Ziel genau in einer Kerze, die zur vollen Stunde beginnt
    r = trade_check.rueckblick(Plan(100, 99, 102), kerzen_, 1)
    assert r["ziel"] * r["anzahl"] == pytest.approx(1)


def test_bericht_warnt_und_behauptet_keinen_vorteil():
    text = trade_check.bericht("BTC", Plan(100, 99.8, 100.4), lauf(), "Test", 24, 2, 10)
    assert "Stop sehr eng" in text and "auf Hebel 10 begrenzt" in text and "belegt keinen Handelsvorteil" in text
    assert "4 % des Kontos" not in text and "Ein Stop kostet" in text


def test_nachspielen_ist_auch_bei_grosser_schwankung_neutral():
    wild = lauf()
    wild[:, 1:] = 100 * (wild[:, 1:] / 100) ** 4
    werte = [(trade_check.nachspielen(Plan(100, 91, 136), wild, 168, seed=s)["brutto_r"],
              trade_check.nachspielen(Plan(100, 109, 64), wild, 168, seed=s)["brutto_r"]) for s in range(4)]
    long, short = np.mean(werte, axis=0)
    assert abs(long) < 0.05 and abs(short) < 0.05


def test_luecke_ueber_den_stop_kostet_mehr_als_ein_r():
    eins = np.ones((1, 1))
    assert trade_check._ausgang(Plan(100, 99, 102), eins * 0.97, eins * 0.98, eins * 0.96, eins * 0.97)["brutto_r"] == pytest.approx(-3)
    assert trade_check._ausgang(Plan(100, 101, 98), eins * 1.03, eins * 1.04, eins * 1.02, eins * 1.03)["brutto_r"] == pytest.approx(-3)


def test_menge_und_preis_ausgeschrieben_und_abgerundet():
    assert trade_check._preis(0.00001234) == "0,00001234" and trade_check._preis(trade_check._abgerundet(42379.9)) == "42370"
    with pytest.raises(ValueError, match="ganze Konto"):
        trade_check.positionsgroesse(Plan(100, 85, 130), 150, 100)


def test_kerzen_ohne_offene_kerze_mit_gefuellter_luecke():
    rows = [(i * 900, 10.0, 11.0, 9.0, 10.5) for i in range(100) if i != 50]
    k = kerzen.lueckenlos(rows, 900, 99 * 900)
    assert len(k) == 99 and k[50][1:] == (10.5,) * 4
    with pytest.raises(KerzenFehler, match="fehlende"):
        kerzen.lueckenlos(rows[:20] + rows[60:], 900, 99 * 900)
    with pytest.raises(KerzenFehler, match="Stunden alt"):
        kerzen.lueckenlos(rows[:80], 900, 99 * 900)
    with pytest.raises(KerzenFehler, match="unmögliche"):
        kerzen.lueckenlos([(0, 10.0, 9.0, 8.0, 10.0)], 900, 900)


def test_lade_blaettert_und_weicht_aus():
    def binance(url, body):
        assert "fapi.binance.com" in url
        start = int(url.split("startTime=")[1].split("&")[0]) // 1000
        ende = (int(url.split("endTime=")[1].split("&")[0]) + 1) // 1000
        return [[t * 1000, "1", "2", "0.5", "1"] for t in range(start, ende, 900)][:1500]

    now = START + 20 * 86400 + 5
    k, quelle = kerzen.lade("BTC", "15m", 20, 20, now=now, request=binance)
    assert quelle == "Binance" and len(k) == 20 * 96 and k[-1][0] + 900 <= now

    def gesperrt(url, body):
        if body is None:
            raise HTTPError(url, 451, "", None, None)
        return [{"t": (START + i * 900) * 1000, "o": "1", "h": "2", "l": "0.5", "c": "1"} for i in range(96)]

    assert kerzen.lade("BTC", "15m", 1, 1, now=START + 86400, request=gesperrt)[1] == "Hyperliquid"
    with pytest.raises(KerzenFehler, match="HTTP 451.*keine geschlossenen"):
        kerzen.lade("BTC", "15m", 1, 1, now=START + 86400, request=lambda u, b: gesperrt(u, b) if b is None else [])

    def neu_bei_binance(url, body):
        tage = 5 if body is None else 30
        t0 = START + 30 * 86400
        zeiten = [(t0 - (i + 1) * 900) * 1000 for i in range(tage * 96)]
        return [[t, 1, 2, 0.5, 1] for t in zeiten][::-1] if body is None else [{"t": t, "o": 1, "h": 2, "l": 0.5, "c": 1} for t in zeiten]

    assert kerzen.lade("NEU", "15m", 30, 20, now=START + 30 * 86400, request=neu_bei_binance)[1] == "Hyperliquid"

    def abgebrochen(url, body):
        raise IncompleteRead(b"")

    with pytest.raises(KerzenFehler, match="IncompleteRead"):
        kerzen.lade("BTC", "15m", 1, 1, request=abgebrochen)
    with pytest.raises(KerzenFehler, match="Kürzel"):
        kerzen.lade("BTC&x=1", "15m", 1, 1, request=gesperrt)


def test_schlagzeile_passt_zum_coin():
    assert coin_news.passt("Bitcoin slides below $50K", "BTC") and coin_news.passt("Why BTC fell", "BTC")
    assert coin_news.passt("$op jumps", "OP") and not coin_news.passt("OP ED: stay calm", "OP")
    assert not coin_news.passt("No one saw it", "ONE") and not coin_news.passt("WBTC grows", "BTC")
    assert not coin_news.passt("Ethereum rallies", "BTC") and not coin_news.passt("Bitcoin Cash jumps", "BTC")
    assert not coin_news.passt("US DOT approves plan", "DOT") and coin_news.passt("SHIB jumps", "1000SHIB")


def test_coin_block_markiert_starke_bewegung_und_nennt_quelle():
    t = np.arange(30 * 24)
    close = 100.0 + t % 2
    k = np.column_stack([START + t * 3600, np.roll(close, 1), close + 2, close - 2, close])
    k[0, 1] = 100
    news = [{"id": "1", "feed": "CoinDesk", "title": "Bitcoin drops", "link": "https://x.test/a",
             "time": "2026-12-27T10:00:00+00:00"}]
    assert "normal" in coin_news.coin_block("BTC", k.tolist(), "Test", [])
    k[-1, 4] = 90
    text = coin_news.coin_block("BTC", k.tolist(), "Test", news)
    assert "STARKE BEWEGUNG" in text and "27.12. 11:00  CoinDesk: Bitcoin drops  https://x.test/a" in text


def test_schlagzeilen_nennen_feeds_ohne_antwort(monkeypatch):
    now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
    alt = [{"id": str(h), "feed": "F", "title": f"t{h}", "link": "", "time": (now - timedelta(hours=h)).isoformat()} for h in (1, 5, 30)]
    monkeypatch.setattr(coin_news, "read_log", lambda now: list(alt))

    def feed(url):
        if "theblock" not in url:
            raise OSError("429")
        return (b"<rss><channel><item><title>neu</title><link>https://x.test/n</link>"
                b"<pubDate>Sun, 27 Dec 2026 11:30:00 GMT</pubDate></item></channel></rss>")

    monkeypatch.setattr(coin_news, "fetch_bytes", feed)
    news, stumm = coin_news.schlagzeilen(now, 24)
    assert [n["title"] for n in news] == ["neu", "t1", "t5"]
    assert "CoinDesk" in stumm and "The Block" not in stumm and len(stumm) == len(coin_news.QUELLEN) - 1
