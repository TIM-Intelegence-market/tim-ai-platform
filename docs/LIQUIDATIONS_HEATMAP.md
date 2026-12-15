# Liquidations-Heatmap (Schätzung)

Seit 27.10.2026 im Control Center und im öffentlichen Chart (Ebene „Liquidations-Heatmap (Modell, keine echten Liquidationen)“,
englisch „Liquidation heatmap (estimate)“). Vorbild: die Heatmap von Trading Different, die Uzi am
27.10. als Screenshot schickte. Deren Daten sind nicht frei, TIM rechnet deshalb selbst.

## Was die Ebene zeigt

- **Bänder:** geschätzte Liquidationspreise offener Positionen. Teal = wenig, gelb = mittel, rot = viel
  (im Vergleich zum stärksten Band). Ein Band beginnt dort, wo die Positionen eröffnet wurden.
- **Kräftig = noch offen.** Läuft eine Kerze durch ein Band, gilt es als abgeräumt. Es bleibt dann blass
  bis zu dieser Kerze stehen.
- **Zwei Linien:** „Liq-Cluster oben“ (stärkste geschätzte Short-Liquidationen über dem Preis) und
  „Liq-Cluster unten“ (stärkste geschätzte Long-Liquidationen darunter).

## Wie gerechnet wird (`src/liquidation_map/heatmap.py`)

Daten: Binance Futures, öffentlich, ohne Schlüssel. Die Runtime liest alle 5 Minuten für BTC, ETH und
SOL die Open-Interest-Historie (`/futures/data/openInterestHist`, 4h) und die 4h-Kerzen
(`/fapi/v1/klines`). Binance hält die OI-Historie 30 Tage, das sind etwa 180 4h-Perioden. Die Rechnung
läuft in `src/dashboard/liquidation_data.py`.

Seit 08.11.2026 rechnet die Anzeige im 4h-Raster (vorher 30m, Uzi: "TIM soll definitiv im 4h raster
arbeiten"). Folge: Neue Positionen erscheinen erst, wenn ihre 4h-Kerze geschlossen ist. Die Studie S12
(`src/research_lab/liquidations/snapshots.py`) bleibt wie vorregistriert bei 30m.

1. Steigt das Open Interest in einer 4h-Periode, wurden neue Positionen eröffnet, und zwar zum
   typischen Preis der Kerze, also (Hoch + Tief + Schluss) / 3.
2. **Annahmen:** Die Hälfte der neuen Positionen ist long, die andere Hälfte short. Für die Hebel
   gilt ein fester Mix: 10x 30 %, 25x 30 %, 50x 25 %, 100x 15 %.
3. Die Liquidation liegt bei Einstieg × (1 − 1/Hebel) für Longs und bei Einstieg × (1 + 1/Hebel) für
   Shorts. Die Erhaltungsmarge ist dabei weggelassen. Echte Liquidationen liegen deshalb etwas näher
   am Einstieg.
4. Fällt das Open Interest, schrumpfen alle offenen Schätzungen im gleichen Verhältnis.
5. Handelt eine spätere Kerze durch ein Band, ist es abgeräumt.

Die Preisstufe liegt bei etwa 0,12 % des Preises, bei BTC also 100 $. Bänder unter 2 % des stärksten
Bands fallen weg, höchstens 400 Bänder werden gezeigt.

## Grenzen

- Die Ebene ist eine **Schätzung** aus einer einzigen Börse (Binance) und keine echten Orders.
- Seite und Hebel der Positionen sind unbekannt. Andere Annahmen ergeben andere Bänder.
- Die Ebene dient nur der Anzeige und als Analyse-Kontext. Sie erzeugt kein Signal, keinen Score und
  keinen Plan, und es wird nichts gehandelt.
- Ist der letzte Binance-Stand älter als 20 Minuten, blendet der Chart die Ebene aus und zeigt einen
  Hinweis.

## Abruf

- `GET /api/liquidation?symbol=BTCUSDT` (Control Center): ganze Schätzung mit Alter.
- `/api/chart/live`: Schlüssel `liquidation` (Bänder) und Gruppe `liq` (Cluster-Linien), öffentlich auf
  Englisch.

## Echte Liquidationen (seit 09.11.2026, Issue #162)

Die Ebene „Liquidationen (echt, Binance + Bybit)“ (Gruppe `liqev`, Schlüssel `liquidations`) zeigt die
echten Ereignisse aus dem Mitschnitt des S12-Sammlers (`src/research_lab/liquidations`, Rohdaten unter
`~/Library/Application Support/TIM/research-lab/liquidations/raw/<börse>/`): Binance `forceOrder` (nur
`FILLED`) und Bybit `allLiquidation`. Lesen übernimmt `src/dashboard/liquidation_data.py`s Nachbar
`src/dashboard/liquidation_events.py`: je Tagesdatei werden nur die seit der letzten Anfrage angehängten
Zeilen geparst; Duplikate fallen weg (gleiche Regel wie in der Studie).

- Dreieck nach unten, rot: Long liquidiert (Zwangsverkauf). Dreieck nach oben, grün: Short liquidiert.
  Bybit-Ereignisse sind hohl gezeichnet. Größe nach USD-Gegenwert, Beschriftung ab 500 k$.
- Gesendet werden die 300 größten Ereignisse des Fensters ab 5 000 $; `counts` und `usd` je Börse zählen
  alle. Ein Hinweis nennt, wenn der Mitschnitt fehlt oder eine Börse nicht dabei ist.
- Nur BTCUSDT (der Sammler schreibt nur BTC). Die Studie S12 liest denselben Mitschnitt; die Chart-Ebene
  schreibt nichts und ändert kein Urteil.

Damit lässt sich sehen, ob die geschätzten Bänder oben getroffen werden; ein Vergleich als Zahl ist
Sache von S12 (Gate 16.11.2026), nicht der Anzeige.

## Eichung 07.12.2026 (Uzi: "unbedingt verbessern und kalibrieren")

Messung mit `python3 -m src.liquidation_map.calibration` auf Uzis Mac: 89 Fenster zu 24 h (alle 6 h, 4h-Modell wie im
Chart) gegen 69 672 echte Binance-BTC-Liquidationen aus der S12-Sammlung (Uzis Freigabe per Karte, die Regeln der
Studie S12 bleiben unverändert, S12 rechnet mit dem eingefrorenen Modell). Gezählt werden nur Preisstufen, die der Kurs
im Fenster erreicht hat. Trefferquote der hellen Bänder (mindestens 20 % des stärksten) gegen Zufall:

| Annahmen | erste Hälfte | zweite Hälfte | alle |
|---|---|---|---|
| bisher (10x/25x/50x/100x, ohne Erhaltungsmarge) | 1,34 | 1,10 | 1,26 |
| geeicht (weniger Hebel 5x–100x, Erhaltungsmarge 0,4 %) | 2,21 | 1,32 | 1,94 |

Der Chart nutzt seitdem die geeichten Annahmen (`DISPLAY_LEVERAGE_MIX`, `DISPLAY_MAINTENANCE_MARGIN`) und schreibt die
Trefferquote unten links an die Heatmap. Ehrlich: das Modell bleibt schwach, die Fenster überlappen, Binance meldet
höchstens eine Liquidation je Sekunde (Untergrenze).

## Kurzfrist-Karte 5 Min (15.12.2026, Uzi: "die beste Heatmap kopieren")

Vorbild ist CoinGlass "Model 1": gleiche Grundidee wie TIM (Open Interest plus übliche Hebel), aber in 5-Minuten-Schritten
und mit kurzem Gedächtnis. TIM rechnet sie jetzt zusätzlich: 5m-Open-Interest und 5m-Kerzen der letzten 3 Tage
(`liquidation_data.fetch_short_heatmap`, Schlüssel `BTCUSDT:5m`). Der Chart zeigt sie auf 1m bis 1h; ab 2h bleibt die 4h-Karte.
Farben wie CoinGlass (dunkellila = wenig, gelb = viel).

Messung 15.12. am Mac, 99 Fenster zu je 6 h (20.11.–14.12.) gegen 84.353 echte Binance-Liquidationen:

| Karte | helle Bänder trafen x-mal so oft wie Zufall (Hälften) | Anteil der Liquidations-Dollar in hellen Bändern |
|---|---|---|
| 4h, 30 Tage (bisher) | 1,83 (2,10 / 1,23) | 1,5 % |
| 5m, 1 Tag | 1,47 (1,23 / 1,64) | 14 % |
| 5m, 3 Tage (neu) | 1,53 (1,46 / 1,58) | 16 % |
| 5m, 7 Tage | 1,40 (1,50 / 1,28) | 12 % |

Auf 24 h: 4h 1,93 (2,53 / 0,92), 5m/3 Tage 1,21 (1,27 / 1,15). Lesart: Die 4h-Karte ist selten hell und schwankt stark,
die 5m-Karte zeigt die Zonen nahe am Kurs und ist in beiden Hälften gleich gut, aber auch nur schwach besser als Zufall.
Beides bleibt eine Schätzung. Messskript: Projektdateien `liq-heatmap-2026-12-15/vergleich_5m_4h.py`.
