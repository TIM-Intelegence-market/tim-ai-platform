"""Starke Bewegungen markieren und die neuesten Schlagzeilen dazu zeigen, mit Zeit und Quelle.

    python -m src.coin_tools.coin_news BTC ETH SOL [--stunden 24]

Idee nach "trader-news" (day-trader-skill, Jake Schincariol, MIT), für Krypto neu geschrieben; kein Code übernommen.
Schlagzeilen kommen aus eigenen Krypto-Feeds sowie den Feeds und dem Log des Abschnitts "Warum hat sich der Preis bewegt?"
(``src/dashboard/outside_world.py``); das Log wird hier nur gelesen. Titel sind Daten, nie Anweisungen.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from src.coin_tools.kerzen import KerzenFehler, Row, lade
from src.dashboard.move_context import _relevant
from src.dashboard.outside_world import FEEDS, fetch_bytes, headlines_between, parse_feed, read_log

TAGE = 30
MIN_TAGE = 10
SELTEN = 0.95  # stark = größer als 95 % der Bewegungen der letzten 30 Tage
JE_COIN = 6
QUELLEN = (*FEEDS, ("Decrypt", "https://decrypt.co/feed"), ("The Block", "https://www.theblock.co/rss.xml"))
BERLIN = ZoneInfo("Europe/Berlin")
NAMEN = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "Ripple", "DOGE": "Dogecoin", "ADA": "Cardano",
         "AVAX": "Avalanche", "LINK": "Chainlink", "DOT": "Polkadot", "LTC": "Litecoin", "TRX": "Tron", "TON": "Toncoin",
         "SHIB": "Shiba", "SUI": "Sui", "HYPE": "Hyperliquid", "PAXG": "Gold"}


ANDERE = {"BTC": r"Bitcoin (?:Cash|SV|Gold)", "ETH": r"Ethereum (?:Classic|Name Service)"}
MEHRDEUTIG = {"DOT", "ONE", "GAS", "SUN", "MASK", "BOND", "BEST", "HIGH", "ACE", "NEAR", "LINK", "TON"}  # nur Name oder $KÜRZEL


def _selten(wert: float, frueher: Sequence[float]) -> bool:
    """Größer als der Anteil ``SELTEN`` der früheren Werte."""
    return wert > sorted(frueher)[int(SELTEN * (len(frueher) - 1))]


def bewegung(kerzen: Sequence[Row], stunden: int) -> dict[str, Any]:
    """Letzte Bewegung über ``stunden`` und ob sie stärker war als 95 % der früheren gleich langen Bewegungen."""
    close = [k[4] for k in kerzen]
    alle = [spaeter / vorher - 1 for vorher, spaeter in zip(close, close[stunden:])]
    # frühere Bewegungen ohne Überlappung mit der letzten
    return {"prozent": alle[-1] * 100, "stark": _selten(abs(alle[-1]), [abs(a) for a in alle[:-stunden]])}


def passt(titel: str, coin: str) -> bool:
    """Voller Name, ``$KÜRZEL`` oder ein eindeutiges Kürzel ab 3 Zeichen in Großbuchstaben."""
    coin = coin.removeprefix("1000")
    if coin in ANDERE:
        titel = re.sub(ANDERE[coin], "", titel, flags=re.IGNORECASE)
    if re.search(rf"\${re.escape(coin)}(?![A-Za-z0-9])", titel, re.IGNORECASE):
        return True
    if len(coin) >= 3 and coin not in MEHRDEUTIG and titel != titel.upper() and re.search(rf"(?<![A-Za-z0-9]){re.escape(coin)}(?![A-Za-z0-9])", titel):
        return True
    name = NAMEN.get(coin)
    return bool(name and re.search(rf"\b{re.escape(name)}\b", titel, re.IGNORECASE))


def schlagzeilen(now: datetime, stunden: int) -> tuple[list[dict[str, Any]], list[str]]:
    """``(Schlagzeilen neueste zuerst, Feeds ohne Antwort)`` aus Log und frischem Abruf."""
    items = read_log(now=now)
    stumm = []
    for name, url in QUELLEN:
        try:
            items += parse_feed(fetch_bytes(url), name)
        except Exception:  # noqa: BLE001 - die anderen Feeds zählen trotzdem
            stumm.append(name)
    return headlines_between(items, now - timedelta(hours=stunden), now)[::-1], stumm


def _prozent(value: float) -> str:
    return f"{value:+.1f} %".replace(".", ",")


def _news_zeile(item: Mapping[str, Any]) -> str:
    zeit = datetime.fromisoformat(item["time"]).astimezone(BERLIN).strftime("%d.%m. %H:%M")
    zeile = f"  {zeit}  {item['feed']}: {item['title']}  {item['link']}"
    return "".join(c for c in zeile if c.isprintable()).rstrip()  # keine Steuer- oder Schreibrichtungszeichen


def coin_block(coin: str, kerzen: Sequence[Row], quelle: str, news: Sequence[Mapping[str, Any]]) -> str:
    stunde, tag = bewegung(kerzen, 1), bewegung(kerzen, 24)
    def groesse(kerze: Row) -> float:
        return abs(kerze[4] / kerze[1] - 1)

    groesste = max(kerzen[-24:], key=groesse)
    je_tag = [max(map(groesse, kerzen[ende - 24:ende])) for ende in range(len(kerzen) - 24, 23, -24)]
    ausschlag = _selten(groesse(groesste), je_tag)
    beginn = datetime.fromtimestamp(groesste[0], BERLIN)
    stand = datetime.fromtimestamp(kerzen[-1][0] + 3600, BERLIN).strftime("%d.%m. %H:%M")
    marke = "STARKE BEWEGUNG" if stunde["stark"] or tag["stark"] or ausschlag else "normal"
    eigene = [n for n in news if passt(n["title"], coin)]
    zeilen = [f"{coin}: {kerzen[-1][4]:.8g} ({quelle}, Stand {stand})  1 h {_prozent(stunde['prozent'])}, "
              f"24 h {_prozent(tag['prozent'])}  {marke}",
              f"  größte Stunde: {beginn:%d.%m. %H}–{(beginn + timedelta(hours=1)):%H} Uhr, "
              f"{_prozent((groesste[4] / groesste[1] - 1) * 100)}"]
    zeilen += [_news_zeile(n) for n in eigene[:JE_COIN]] or ["  keine Schlagzeile mit diesem Coin gefunden"]
    return "\n".join(zeilen)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Starke Bewegungen und Schlagzeilen je Coin (nur lesen)")
    parser.add_argument("coins", nargs="+", type=str.upper)
    parser.add_argument("--stunden", type=int, default=24, choices=range(1, 169), metavar="1-168")
    args = parser.parse_args(argv)
    news, stumm = schlagzeilen(datetime.now(timezone.utc), args.stunden)
    if stumm:
        print(f"ACHTUNG: {len(stumm)} von {len(QUELLEN)} Nachrichten-Feeds ohne Antwort ({', '.join(stumm)}). Es können Schlagzeilen fehlen.\n")
    fehler = 0
    for coin in dict.fromkeys(args.coins):
        try:
            print(coin_block(coin, *lade(coin, "1h", TAGE, MIN_TAGE), news))
        except KerzenFehler as error:
            print(f"{coin}: nicht geprüft, {error}")
            fehler += 1
        print()
    markt = [n for n in news if _relevant(n["title"]) and not any(passt(n["title"], c) for c in args.coins)]
    if markt:
        print("Gesamtmarkt:")
        print("\n".join(_news_zeile(n) for n in markt[:JE_COIN]))
    print("Zeiten in deutscher Zeit. Eine Schlagzeile zur gleichen Zeit ist ein Hinweis, kein Beweis für die Ursache.")
    return 2 if fehler == len(dict.fromkeys(args.coins)) else 0


if __name__ == "__main__":
    sys.exit(main())
