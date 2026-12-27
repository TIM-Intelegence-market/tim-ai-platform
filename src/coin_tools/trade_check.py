"""Einen geplanten Trade durchrechnen: Kosten, Positionsgröße und 10.000 nachgespielte Verläufe.

    python -m src.coin_tools.trade_check BTC --einstieg 49800 --stop 49000 --ziel 51400 [--risiko 2] [--konto 100]

Braucht numpy (nicht in TIMs Laufzeit-Umgebung, siehe Skill `tim-durchspielen`).

Long oder Short ergibt sich aus Stop und Ziel. Idee nach "trader-timemachine" (day-trader-skill, Jake Schincariol, MIT),
für Krypto neu geschrieben; kein Code übernommen.

- Nachspielen: 4-Stunden-Stücke aus den letzten 50 Tagen (15-Minuten-Kerzen, gleiche Tageszeit) werden zufällig aneinander
  gesetzt, jedes zweite im Schnitt gespiegelt (aus Anstieg wird Fall). Sonst sähe nach einem Anstieg jeder Long gut aus.
  Der erwartete Kurs bleibt dadurch beim Einstieg. Deshalb zeigt das Ergebnis nur, was Abstände, Schwankung und Kosten ergeben. Einen Handelsvorteil kann es weder zeigen noch belegen.
- Rückblick: derselbe Trade (gleiche Abstände in Prozent) ab jeder vollen Stunde der letzten 50 Tage, mit Trend.
- Berührt eine Kerze Stop und Ziel, zählt der Stop; öffnet sie jenseits des Stops, zählt die Eröffnung. Kosten wie ``docs/research_lab/PROTOKOLL.md`` 4.4, ohne Funding.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from src.coin_tools.kerzen import KerzenFehler, lade

TAGE = 50  # Hyperliquid liefert höchstens 5.000 Kerzen, das sind 52 Tage
MIN_TAGE = 20
KERZEN_JE_STUNDE = 4
TAG = 24 * KERZEN_JE_STUNDE
BLOCK = 4 * KERZEN_JE_STUNDE
VERSATZ = 2  # Kerzen Abweichung von der gleichen Tageszeit
SEED = 19
GEBUEHR = 0.0005
SLIPPAGE = 0.0003
SLIPPAGE_STOP = 0.0005
KOSTEN_NORMAL = 2 * (GEBUEHR + SLIPPAGE)  # Ausstieg am Ziel oder am Zeitende
KOSTEN_STOP = 2 * GEBUEHR + SLIPPAGE + SLIPPAGE_STOP
MAX_HEBEL = 10
HOHE_KOSTEN_R = 0.25
MAX_UNKLAR = 0.05
MAX_KONTO_RISIKO = 0.02
UEBERLAPPUNG = 1.2  # benachbarte Zeiträume hängen zusammen, die Streuung wird deshalb erhöht
BERLIN = ZoneInfo("Europe/Berlin")

OFFEN, ZIEL, STOP = 0, 1, 2


@dataclass(frozen=True)
class Plan:
    einstieg: float
    stop: float
    ziel: float

    def __post_init__(self) -> None:
        if not all(math.isfinite(v) and v > 0 for v in (self.einstieg, self.stop, self.ziel)):
            raise ValueError("Einstieg, Stop und Ziel müssen Preise über 0 sein")
        if not (self.stop < self.einstieg < self.ziel or self.ziel < self.einstieg < self.stop):
            raise ValueError("Stop und Ziel müssen auf verschiedenen Seiten des Einstiegs liegen")

    @property
    def long(self) -> bool:
        return self.stop < self.einstieg

    @property
    def risiko(self) -> float:
        """Stop-Abstand als Anteil des Einstiegs."""
        return abs(self.einstieg - self.stop) / self.einstieg

    @property
    def crv(self) -> float:
        return abs(self.ziel - self.einstieg) / abs(self.einstieg - self.stop)

    @property
    def noetige_trefferquote(self) -> float:
        """Anteil Ziel an allen Trades, die Ziel oder Stop erreichen, ab dem nach Kosten nichts verloren geht."""
        verlust = 1 + KOSTEN_STOP / self.risiko
        gewinn = self.crv - KOSTEN_NORMAL / self.risiko
        return verlust / (gewinn + verlust) if gewinn > 0 else math.inf


def positionsgroesse(plan: Plan, verlust: float, konto: float | None = None) -> dict[str, float | bool]:
    """Größe, bei der ein Stop samt Kosten höchstens ``verlust`` kostet; mit ``konto`` auf Hebel 10 begrenzt."""
    if not (math.isfinite(verlust) and verlust > 0) or (konto is not None and not (math.isfinite(konto) and konto > 0)):
        raise ValueError("Risiko und Konto müssen über 0 liegen")
    if konto is not None and verlust >= konto:
        raise ValueError("Das Risiko ist so groß wie das ganze Konto")
    wert = verlust / (plan.risiko + KOSTEN_STOP)
    begrenzt = konto is not None and wert > MAX_HEBEL * konto
    if begrenzt:
        wert = MAX_HEBEL * konto
    return {"menge": wert / plan.einstieg, "wert": wert, "verlust": wert * (plan.risiko + KOSTEN_STOP), "begrenzt": begrenzt}


def _ausgang(plan: Plan, offen: np.ndarray, high: np.ndarray, low: np.ndarray, close: np.ndarray) -> dict[str, Any]:
    """Kennzahlen aus Verläufen (Zeile je Verlauf, Spalte je Kerze), Kurse relativ zum Einstieg = 1."""
    stop, ziel = plan.stop / plan.einstieg, plan.ziel / plan.einstieg
    am_stop, am_ziel = (low <= stop, high >= ziel) if plan.long else (high >= stop, low <= ziel)
    ende = high.shape[1]
    t_stop = np.where(am_stop.any(1), am_stop.argmax(1), ende)
    t_ziel = np.where(am_ziel.any(1), am_ziel.argmax(1), ende)
    ergebnis = np.where((t_stop == ende) & (t_ziel == ende), OFFEN, np.where(t_ziel < t_stop, ZIEL, STOP))
    seite = 1 if plan.long else -1
    schluss_r = (close[:, -1] - 1) * seite / plan.risiko
    am_stop_offen = offen[np.arange(len(offen)), np.minimum(t_stop, ende - 1)]
    stop_r = np.minimum(-1.0, (am_stop_offen - 1) * seite / plan.risiko)  # Lücke über den Stop: Ausstieg zur Eröffnung
    brutto = np.select([ergebnis == ZIEL, ergebnis == STOP], [plan.crv, stop_r], schluss_r)
    netto = brutto - np.where(ergebnis == STOP, KOSTEN_STOP, KOSTEN_NORMAL) / plan.risiko
    fertig = ergebnis != OFFEN
    return {"anzahl": len(ergebnis), "ziel": float(np.mean(ergebnis == ZIEL)), "stop": float(np.mean(ergebnis == STOP)),
            "offen": float(np.mean(~fertig)), "quote": float(np.mean(ergebnis[fertig] == ZIEL)) if fertig.any() else math.nan,
            "netto": netto, "brutto_r": float(brutto.mean()), "netto_r": float(netto.mean()),
            "unklar": float(np.mean((t_stop == t_ziel) & fertig)),
            "stunden": float((np.median(np.minimum(t_stop, t_ziel)[fertig]) + 1) / KERZEN_JE_STUNDE) if fertig.any() else math.nan}


def nachspielen(plan: Plan, kerzen: np.ndarray, stunden: int, anzahl: int = 10_000, seed: int = SEED) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    log = np.log(kerzen[:, 1:])
    schritte = log[1:] - log[:-1, 3:4]  # O, H, L, C gegen den vorigen Schlusskurs
    laenge = stunden * KERZEN_JE_STUNDE
    bloecke = -(-laenge // BLOCK)
    naechste = len(schritte)  # Stelle, an der die erste künftige Kerze stünde
    teile, richtungen = [], []
    for b in range(bloecke):
        ziel = naechste + b * BLOCK
        kandidaten = np.arange(ziel % TAG, len(schritte), TAG)
        kandidaten = kandidaten[(kandidaten >= VERSATZ) & (kandidaten + BLOCK + VERSATZ <= len(schritte))]
        start = rng.choice(kandidaten, anzahl) + rng.integers(-VERSATZ, VERSATZ + 1, anzahl)
        teile.append(start[:, None] + np.arange(BLOCK))
        richtungen.append(np.repeat(rng.choice([-1.0, 1.0], anzahl)[:, None], BLOCK, axis=1))
    index = np.concatenate(teile, axis=1)[:, :laenge]
    richtung = np.concatenate(richtungen, axis=1)[:, :laenge]
    oben, unten, schluss = (schritte[index, spalte] * richtung for spalte in (1, 2, 3))
    eroeffnung = schritte[index, 0] * richtung
    close = np.cumsum(schluss, axis=1)
    # Spiegeln gleicht nur Log-Kurse aus; ohne diesen Abzug stiege der Kurs in Prozent im Mittel und Long sähe besser aus
    drift = np.log(np.exp(close).mean(axis=0))
    vorher = close - schluss - drift
    # gespiegelt wird aus dem Tief das Hoch
    return _ausgang(plan, np.exp(vorher + eroeffnung), np.exp(vorher + np.maximum(oben, unten)),
                    np.exp(vorher + np.minimum(oben, unten)), np.exp(close - drift))


def rueckblick(plan: Plan, kerzen: np.ndarray, stunden: int) -> dict[str, Any]:
    laenge = stunden * KERZEN_JE_STUNDE
    ende = kerzen[:, 0] + 900
    starts = np.flatnonzero(ende[: len(kerzen) - laenge] % 3600 == 0)
    index = starts[:, None] + 1 + np.arange(laenge)
    basis = kerzen[starts, 4][:, None]
    r = _ausgang(plan, *(kerzen[index, spalte] / basis for spalte in (1, 2, 3, 4)))
    zeitraum = kerzen[starts, 0] // (max(stunden, 24) * 3600)
    mittel = np.array([r["netto"][zeitraum == z].mean() for z in np.unique(zeitraum)])
    r["zeitraeume"] = len(mittel)
    r["unschaerfe"] = float(2 * UEBERLAPPUNG * mittel.std(ddof=1) / math.sqrt(len(mittel))) if len(mittel) > 1 else math.nan
    return r


def _zahl(value: float, stellen: int = 1) -> str:
    return f"{round(value, stellen) + 0.0:,.{stellen}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def _preis(value: float) -> str:
    return np.format_float_positional(float(f"{value:.8g}"), trim="-").replace(".", ",")


def _abgerundet(value: float) -> float:
    """Auf 4 gültige Stellen nach unten."""
    stufe = 10.0 ** (math.floor(math.log10(value)) - 3)
    return math.floor(value / stufe) * stufe


def _zeile(name: str, r: dict[str, Any]) -> str:
    return (f"{name}: Ziel zuerst {_zahl(r['ziel'] * 100, 0)} %, Stop zuerst {_zahl(r['stop'] * 100, 0)} %, "
            f"nichts davon {_zahl(r['offen'] * 100, 0)} %. Im Schnitt {_zahl(r['brutto_r'])} R vor Kosten, "
            f"{_zahl(r['netto_r'])} R nach Kosten.")


def bericht(coin: str, plan: Plan, kerzen: np.ndarray, quelle: str, stunden: int, verlust: float | None = None,
            konto: float | None = None) -> str:
    tage = len(kerzen) / TAG
    kurs = kerzen[-1, 4]
    stand = datetime.fromtimestamp(kerzen[-1, 0] + 900, BERLIN).strftime("%d.%m.%Y %H:%M")
    kosten_r = KOSTEN_STOP / plan.risiko
    sim, hist = nachspielen(plan, kerzen, stunden), rueckblick(plan, kerzen, stunden)
    noetig = plan.noetige_trefferquote
    zeilen = [
        f"{coin} {'Long' if plan.long else 'Short'}: Einstieg {_preis(plan.einstieg)}, Stop {_preis(plan.stop)} "
        f"({_zahl(plan.risiko * 100, 2)} %), Ziel {_preis(plan.ziel)} ({_zahl(plan.crv, 2)} R), Zeitgrenze {stunden} Stunden",
        f"Kurs {_preis(kurs)}, Stand {stand} deutsche Zeit, Quelle {quelle}, {_zahl(tage, 0)} Tage Kerzen",
        "",
        f"Kosten: {_zahl(kosten_r, 2)} R je Trade am Stop (1 R = Verlust beim Stop vor Kosten), ohne Funding.",
        f"Nötige Trefferquote nach Kosten: {_zahl(noetig * 100)} % der Trades, die Ziel oder Stop erreichen."
        if math.isfinite(noetig) else "Das Ziel liegt so nah, dass die Kosten den ganzen Gewinn auffressen.",
        "",
        _zeile(f"10.000 Verläufe ohne Richtung, gemischt aus {_zahl(tage, 0)} echten Tagen", sim),
        "Vor Kosten kommt hier immer etwa 0 heraus, Abweichungen sind Zufall. Übrig bleiben die Kosten.",
        _zeile(f"Rückblick, {hist['anzahl']} echte Startzeiten mit Trend", hist),
        f"Die Startzeiten überlappen sich: nur etwa {hist['zeitraeume']} unabhängige Zeiträume"
        + (f", das Ergebnis ist auf etwa {_zahl(hist['unschaerfe'])} R ungenau." if math.isfinite(hist["unschaerfe"]) else "."),
    ]
    if math.isfinite(noetig) and math.isfinite(hist["quote"]):
        zeilen.append(f"Von den Trades mit Ziel oder Stop kam das Ziel zuerst: nachgespielt {_zahl(sim['quote'] * 100, 0)} %, "
                      f"im Rückblick {_zahl(hist['quote'] * 100, 0)} %, nötig {_zahl(noetig * 100, 0)} %.")
    if sim["offen"] > 0.5:
        zeilen.append(f"Meist werden weder Ziel noch Stop in {stunden} Stunden erreicht.")
    else:
        zeilen.append(f"Typische Dauer bis Ziel oder Stop: {_zahl(sim['stunden'])} Stunden.")
    warnungen = []
    if kosten_r >= HOHE_KOSTEN_R:
        warnungen.append(f"Stop sehr eng: Die Kosten allein fressen {_zahl(kosten_r, 2)} R.")
    if max(sim["unklar"], hist["unklar"]) > MAX_UNKLAR:
        warnungen.append("Stop und Ziel fallen oft in dieselbe 15-Minuten-Kerze (als Stop gezählt). Die Quoten sind zu grob.")
    if abs(plan.einstieg / kurs - 1) > 0.01:
        warnungen.append("Der Einstieg liegt über 1 % vom Kurs weg. Gerechnet ist ab dem Einstieg, nicht ob er erreicht wird.")
    renditen = np.diff(np.log(kerzen[:, 4]))
    unruhe = renditen[-3 * TAG:].std() / renditen.std() if renditen.std() > 0 else 1.0
    if not 2 / 3 <= unruhe <= 1.5:
        warnungen.append(f"Die letzten 3 Tage waren {'unruhiger' if unruhe > 1 else 'ruhiger'} als der Zeitraum "
                         f"({_zahl(unruhe, 2)}-fache Schwankung). Die Quoten passen dann schlechter.")
    if verlust is not None:
        g = positionsgroesse(plan, verlust, konto)
        menge = _preis(_abgerundet(g["menge"]))
        zeilen.append("")
        zeilen.append(f"Größe für {_zahl(verlust, 2)} USDT Verlust am Stop samt Kosten: {menge} {coin} "
                      f"= {_zahl(g['wert'], 2)} USDT Positionswert, Verlust am Stop {_zahl(g['verlust'], 2)} USDT, bei einem Kurssprung mehr.")
        if konto is not None:
            zeilen.append(f"Hebel bei {_zahl(konto, 2)} USDT Konto: {_zahl(g['wert'] / konto)}x.")
            if g["verlust"] > MAX_KONTO_RISIKO * konto * 1.0001:
                warnungen.append(f"Ein Stop kostet {_zahl(g['verlust'] / konto * 100)} % des Kontos, mehr als 2 %.")
        if g["begrenzt"]:
            warnungen.append(f"Größe auf Hebel {MAX_HEBEL} begrenzt.")
    if warnungen:
        zeilen += ["", *[f"ACHTUNG: {w}" for w in warnungen]]
    zeilen += ["", "Das ist eine Rechnung aus Abständen, Schwankung und Kosten. Sie belegt keinen Handelsvorteil."]
    return "\n".join(zeilen)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Geplanten Trade durchrechnen (nur Analyse, keine Order)")
    parser.add_argument("coin", type=str.upper)
    parser.add_argument("--einstieg", type=float, required=True)
    parser.add_argument("--stop", type=float, required=True)
    parser.add_argument("--ziel", type=float, required=True)
    parser.add_argument("--stunden", type=int, default=24, choices=range(1, 169), metavar="1-168")
    parser.add_argument("--risiko", type=float, help="höchster Verlust in USDT")
    parser.add_argument("--konto", type=float, help="Kontogröße in USDT")
    args = parser.parse_args(argv)
    if args.konto is not None and args.risiko is None:
        parser.error("--konto braucht --risiko")
    try:
        plan = Plan(args.einstieg, args.stop, args.ziel)
        kerzen, quelle = lade(args.coin, "15m", TAGE, MIN_TAGE)
        print(bericht(args.coin, plan, np.array(kerzen), quelle, args.stunden, args.risiko, args.konto))
    except (ValueError, KerzenFehler) as error:
        print(f"Nicht gerechnet: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
