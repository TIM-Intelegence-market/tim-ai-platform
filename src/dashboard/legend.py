"""Legende für TIM-Chart und Control Center: was jede Ebene, Farbe, jedes Symbol und jede Kachel bedeutet.

Eine Quelle für drei Stellen (Uzi 09.11.2026):

* aufklappbare Legende unter dem Chart (``chart_legend("de")`` im Control Center,
  ``chart_legend("en")`` auf der öffentlichen Seite),
* die Seite ``/legende`` im Control Center (``render_legend_page``) mit Chart, Ampelfarben und Kacheln.

Die Farben kommen, wo es sie gibt, direkt aus dem Code (``GROUP_STYLE``, ``gamma_data.LEVEL_STYLE``,
``liquidation_data.LEVEL_COLOR``); ``tests/test_legend.py`` prüft, dass jede Ebene des Charts und jede
Kachel hier steht. Kommt eine neue Ebene oder Kachel dazu, wird die Suite rot, bis sie erklärt ist.
Begriffe wie Imbalance, Absorption oder CVD sind in ``docs/knowledge/ORDERFLOW_BEGRIFFE.md`` definiert;
die Legende sagt nur, wie sie im Bild aussehen.

Die Swatches sind kleines Inline-SVG mit Präsentationsattributen (kein ``style=``), damit die feste
Content-Security-Policy der Seiten gilt.
"""

from __future__ import annotations

from typing import Any

from src.dashboard.chart_live import GROUP_NAMES, GROUP_STYLE
from src.dashboard.gamma_data import LEVEL_STYLE as GAMMA
from src.dashboard.helpers import _safe
from src.dashboard.liquidation_data import LEVEL_COLOR as LIQ

GREEN, RED = "#26a69a", "#ef5350"
BUY, SELL = "#26dc96", "#ff5c58"  # Ringfarben der Bubbles und Liquidations-Dreiecke
PLAN_ENTRY, PLAN_STOP, PLAN_TARGET = "#70a7ff", "#ff6577", "#35d39a"
GLOSSARY = "https://github.com/TIM-Intelegence-market/tim-ai-platform/blob/platform-main/docs/knowledge/ORDERFLOW_BEGRIFFE.md"

Swatch = tuple[Any, ...]
Mark = tuple[Swatch, str, str]  # (Swatch, Deutsch, Englisch)


def _line(group: str) -> Swatch:
    color, style = GROUP_STYLE[group]
    return ("line", color, style)


# Grundlagen, die immer zu sehen sind.
BASICS: list[Mark] = [
    (("candle", GREEN), "Kerze grün: Schluss über Eröffnung", "Green candle: close above open"),
    (("candle", RED), "Kerze rot: Schluss unter Eröffnung", "Red candle: close below open"),
    (("bar", "rgba(38,166,154,0.5)"), "Balken unten: Volumen der Kerze (Farbe wie die Kerze)", "Bars at the bottom: candle volume (colour of the candle)"),
    (("line", "#ffffff", "solid"), "EMA 200: gleitender Durchschnitt der letzten 200 Kerzen des gewählten Zeitrahmens (weiß, immer an, Wert in der Zeile oben)",
     "EMA 200: moving average of the last 200 candles of the chosen timeframe (white, always on, value in the top row)"),
    (("text", "#c3cad6", "1D"), "Linienname = Zeitrahmen + Name, z. B. 1D VAH, 1W POC; ← = Beginn links außerhalb", "Line label = timeframe + name, e.g. 1D VAH, 1W POC; ← = starts left of the loaded candles"),
    (("text", "#c3cad6", "↔"), "Zeilen oben: Werte unter dem Fadenkreuz; Zeiten in deutscher Ortszeit", "Top row: values under the crosshair; times in Central European time"),
    (("text", "#ffb020", "●"), "Tages-Ampel (nur BTC): gelb = eher unruhig, blau = eher ruhig. Die Zahl ist der mittlere Abstand vom Morgen bis zum nächsten Morgen an solchen Tagen 2021–2022; "
     "zwischendurch kann es weiter laufen, und jeder fünfte Tag ging über 5,0 % (unruhig) oder 3,4 % (ruhig). Sagt nichts über die Richtung, kein Signal",
     "Day light (BTC only): amber = rather restless, blue = rather calm. The number is the average distance from one morning to the next on such days in 2021–2022; "
     "price can run further in between, and one day in five went beyond 5.0 % (restless) or 3.4 % (calm). Says nothing about direction, no signal"),
]

# Je Ebene (Haken über dem Chart) die Zeichen, die sie malt. Schlüssel = chart_live.GROUP_NAMES.
LAYERS: dict[str, list[Mark]] = {
    "day": [(_line("day"), "Vortag: Hoch, Tief, POC, VAH, VAL (blau, durchgezogen)", "Prior day: high, low, POC, VAH, VAL (blue, solid)")],
    "week": [(_line("week"), "Vorwoche: Hoch, Tief, POC, VAH, VAL (lila)", "Prior week: high, low, POC, VAH, VAL (purple)")],
    "month": [(_line("month"), "Vormonat: Hoch, Tief, POC, VAH, VAL (orange)", "Prior month: high, low, POC, VAH, VAL (orange)")],
    "quarter": [(_line("quarter"), "Vorquartal: Hoch, Tief, POC, VAH, VAL (dunkleres Orange)", "Prior quarter: high, low, POC, VAH, VAL (darker orange)")],
    "year": [(_line("year"), "Vorjahr: Hoch, Tief, POC, VAH, VAL (pink)", "Prior year: high, low, POC, VAH, VAL (pink)")],
    "vwap": [(_line("vwap"), "VWAP der laufenden Woche, des Monats, Quartals und Jahres (türkis)", "VWAP of the running week, month, quarter and year (teal)")],
    "vwap_bands": [(_line("vwap_bands"), "Bänder um den Wochen-VWAP: ±1σ und ±2σ (türkis gepunktet), dazwischen schattiert", "Bands around the weekly VWAP: ±1σ and ±2σ (teal, dotted), shaded in between")],
    "naked": [(_line("naked"), "naked POC: alter POC, den der Kurs seitdem nicht berührt hat (gelb gestrichelt, Magnet)", "Naked POC: an old POC price has not touched since (yellow, dashed; a magnet)")],
    "absorb": [(_line("absorb"), "Summen-Blase: viele große Market Orders am selben Preis in wenigen Minuten, zusammengezählt (grün Käufe, rot Verkäufe; Zahl = BTC). Anzeige, kein Signal",
                "Summed bubble: many large market orders at one price within minutes, added up (green buys, red sells; number = BTC). Display, no signal")],
    "running": [(_line("running"), "laufender POC von Tag und Woche, wandert noch (hellblau gepunktet)", "Running POC of day and week, still moving (light blue, dotted)")],
    "session": [(_line("session"), "Hoch und Tief der Sessions Asien, London, New York (grau gepunktet)", "High and low of the Asia, London and New York sessions (grey, dotted)")],
    "ib": [(_line("ib"), "Initial Balance: Hoch und Tief der ersten 90 Minuten des Handelstags ab 01:00 (Sommerzeit 02:00)", "Initial balance: high and low of the first 90 minutes of the trading day from 00:00 UTC")],
    "structure": [
        (("arrow_up", "#35d39a"), "BOS / MSS nach oben (grün), zählt nur per Schlusskurs", "BOS / MSS up (green), counts only on a close"),
        (("arrow_down", "#ff5c6c"), "BOS / MSS nach unten (rot)", "BOS / MSS down (red)"),
        (("line", "#ffb020", "dashed"), "offenes Strong Low/High und BOS-Ziel (gestrichelt bis jetzt)", "Open strong low/high and BOS target (dashed, up to now)"),
    ],
    "trend": [(_line("trend"), "Trendlinie über Hochs oder Tiefs, endet am Bruch (pink)", "Trend line through highs or lows, ends at its break (pink)")],
    "fib": [
        (("line", "#ff9800", "solid"), "Fibonacci auf dem letzten großen Swing: 1 = Start, 0 = Ende", "Fibonacci on the last big swing: 1 = start, 0 = end"),
        (("box", "rgba(76,175,80,0.25)", "#4caf50"), "Zonen 0,236 bis 1 farbig wie in TradingView, dazu 0,886 / 0,941 / 1,618", "Zones 0.236 to 1 coloured as in TradingView, plus 0.886 / 0.941 / 1.618"),
    ],
    "tpo_month": [(_line("tpo_month"), "Monatsprofil nach Zeit (4h-Blöcke, 50-$-Zeilen bei BTC): TPOC, TVAH, TVAL des laufenden und des Vormonats (grau gestrichelt)",
                   "Month profile by time (4h blocks, 50 $ rows for BTC): TPOC, TVAH, TVAL of the running and the prior month (grey, dashed)")],
    "tpo": [
        (("box", "rgba(94,200,216,0.38)", "none"), "TPO-Tagesprofil aus 30-min-Perioden (Buchstaben A, B, C …), Value Area heller", "TPO day profile from 30-min periods (letters A, B, C …), value area lighter"),
        (("box", "rgba(245,197,66,0.70)", "none"), "POC gelb", "POC yellow"),
        (("box", "rgba(255,159,67,0.55)", "none"), "Single Prints orange (nur eine Periode)", "Single prints orange (one period only)"),
    ],
    "vp": [
        (("box", "rgba(76,141,255,0.42)", "none"), "Volume Profile je Tag rechts am Tagesende, Value Area kräftiger (70 % des Volumens)", "Volume profile per day at the day's right edge, value area stronger (70 % of volume)"),
        (("box", "rgba(245,197,66,0.75)", "none"), "POC gelb", "POC yellow"),
        (("bar", "rgba(38,166,154,0.9)"), "grüner / roter Strich je Stufe = Delta (Käufer / Verkäufer)", "Green / red tick per row = delta (buyers / sellers)"),
    ],
    "fp": [
        (("box", "rgba(38,166,154,0.45)", "none"), "mittlerer Zoom: Farbsäule je Kerze, grün/rot = Delta, kräftig = viel Volumen", "Medium zoom: colour column per candle, green/red = delta, strong = high volume"),
        (("text", "#3ee6c4", "4:1"), "nah: Bid × Ask je Stufe; Imbalance 4:1 fett, türkis = Käufer", "Close up: bid × ask per row; 4:1 imbalance bold, teal = buyers"),
        (("text", "#ff6b6b", "4:1"), "Imbalance der Verkäufer fett rot", "Seller imbalance bold red"),
        (("bar", "#3ee6c4"), "Balken an der Seite: gestapelte Imbalances (3 und mehr in Folge)", "Bar at the side: stacked imbalances (3 or more in a row)"),
        (("box", "none", "#f5c542"), "POC der Kerze gelb umrandet", "Candle POC framed yellow"),
        (("line", "#ffa726", "dotted"), "unfertige Auktion am Hoch/Tief (orange gepunktet)", "Unfinished auction at the high/low (orange, dotted)"),
    ],
    "bubbles": [
        (("dot", "rgba(38,200,140,0.30)", BUY, False), "große Market Order Käufer, Binance (grün gefüllt)", "Large market buy order, Binance (filled green)"),
        (("dot", "rgba(239,83,80,0.30)", SELL, False), "große Market Order Verkäufer, Binance (rot gefüllt)", "Large market sell order, Binance (filled red)"),
        (("dot", "none", BUY, True), "hohl mit gestricheltem Ring = Bybit (nur Perp)", "Hollow with dashed ring = Bybit (perp only)"),
        (("dot", "rgba(38,200,140,0.55)", "#e8ecf3", False), "weißer Ring = absorbiert: die Kerze schloss gegen die Order (Kauf, Schluss darunter; Verkauf, Schluss darüber)",
         "White ring = absorbed: the candle closed against the order (buy, close below; sell, close above)"),
        (("text", "#e8edf5", "12"), "Fläche = Größe gegenüber der größten im Bild, Zahl = Größe in BTC; ab 100.000 $", "Area = size against the largest in view, number = size in BTC; from 100,000 $"),
    ],
    "bubbles_exo": [
        (("dot", "rgba(38,200,140,0.55)", BUY, False), "Käufer-Bubble grün, Stärke als Farbverlauf: je größer gegenüber dem Schnitt, desto kräftiger", "Buy bubble green, strength as a gradient: the larger against the average, the stronger"),
        (("dot", "rgba(239,83,80,0.55)", SELL, False), "Verkäufer-Bubble rot; nur Medium (ab 3× Schnitt) und Large (ab 4,5×), Small aus", "Sell bubble red; only medium (3× average and up) and large (4.5×), small is off"),
    ],
    "tape": [
        (("box", "rgba(38,200,140,0.22)", BUY), "Großorder-Zone grün = große Käufe: mindestens 3 große Market Orders trafen denselben Preis, Käufer überwiegen (ab 60 %). Oft eine Stelle, die der Preis wieder besucht",
         "Big order zone green = big buys: at least 3 large market orders hit one price, buyers ahead (60 % and up). Often a place the price comes back to"),
        (("box", "rgba(239,83,80,0.22)", SELL), "rot = große Verkäufe; gelb-braun = gemischt (beide Seiten kämpfen dort). Balken vom ersten bis zum letzten Treffer",
         "Red = big sells; amber = mixed (both sides fight there). Bar from the first to the last hit"),
        (("text", "#e8edf5", "5× große Käufe · 42 BTC"), "Schrift = Anzahl großer Orders, Seite und gehandelte Menge. Höchstens 10 Zonen, die stärksten. Nur Anzeige, kein Signal",
         "Label = count of large orders, side and traded size. At most 10 zones, the strongest. Display only, no signal"),
        (("box", "rgba(201,140,58,0.22)", "#e8ecf3"), "weißer Rand + \"Verkäufer aufgesaugt\": mindestens 40 % der großen Orders waren Verkäufe, danach schloss keine Kerze mehr als eine Zonenstufe unter der Zone und eine fertige Kerze schloss deutlich darüber (5 Zonenstufen, höchstens 30 Kerzen). \"Käufer aufgesaugt\" spiegelbildlich. Erst wenn diese Kerze fertig ist, nie vorher; \"später durchbrochen\" = danach doch durch die Zone. Nur Anzeige",
         "White edge + \"sellers absorbed\": at least 40 % of the big orders were sells, then no candle closed more than one zone row below the zone and a finished candle closed well above it (5 zone rows, within 30 candles). \"Buyers absorbed\" the mirror. Only once that candle has closed, never before; \"later broken\" = price went through the zone afterwards. Display only"),
    ],
    "depth": [
        (("box", "rgba(239,83,80,0.55)", "none"), "rote Balken über dem Preis: wartende Verkaufsaufträge (Limit-Orders) je Preisstufe, Binance live; grüne darunter: wartende Kaufaufträge",
         "Red bars above the price: resting sell orders (limit orders) per price step, Binance live; green below: resting buy orders"),
        (("text", "#e8edf5", "Verkauf 120 BTC · 14 Min"), "Knopf \"Orderbuch: nur wichtige\" (Standard): nur Aufträge ab dem 5-Fachen der üblichen Stufe; Schrift rot = Verkaufsauftrag, grün = Kaufauftrag, dazu Menge und wie lange er schon steht. \"neu\" und blass = jünger als 1 Minute (kann schnell verschwinden)",
         "Button \"Order book: important only\" (default): only orders of 5 times the usual step and more; red text = sell order, green = buy order, with size and how long it has stood. \"new\" and pale = younger than 1 minute (can vanish fast)"),
        (("text", "#e8edf5", "4h"), "Ab 15 Min. das tiefe Spot-Buch (5000 Stufen je Seite, bei BTC etwa ±4 %): herauszoomen zeigt mehr; 1 bis 5 Min. das schnelle Buch nahe am Preis. Aufträge können jederzeit zurückgezogen werden; kein Signal",
         "From 15 min the deep spot book (5000 levels per side, on BTC about ±4 %): zoom out to see more; 1 to 5 min the fast book near the price. Orders can be pulled at any time; no signal"),
    ],
    "monkey": [
        (("box", "rgba(80,230,200,0.75)", "none"), "Monkey Bands: grüne Zone unter dem Preis = dort warten mehr Kaufaufträge als im gleichen Abstand darüber Verkaufsaufträge. Drei Stärken: blass, mittel, hell",
         "Monkey Bands: green zone below the price = more buy orders wait there than sell orders at the same distance above. Three strengths: pale, medium, bright"),
        (("box", "rgba(255,82,96,0.75)", "none"), "rote Zone über dem Preis = mehr Verkaufsaufträge. Ohne Farbe: ausgeglichen, gerade gekippt oder noch keine Aufnahme",
         "Red zone above the price = more sell orders. No colour: balanced, just flipped or not recorded yet"),
        (("text", "#e8edf5", "1–10 %"), "Vier Abstände: 1–2,5 %, 2,5–4,5 %, 4,5–7 % und 7–10 %. Sechs Spot-Börsen; ganz außen zeigen nur Coinbase, Kraken und Bitfinex ihr Buch. Aufträge können jederzeit zurückgezogen werden; kein Signal",
         "Four distances: 1–2.5 %, 2.5–4.5 %, 4.5–7 % and 7–10 %. Six spot exchanges; far out only Coinbase, Kraken and Bitfinex show their book. Orders can be pulled at any time; no signal"),
    ],
    "vp_range": [
        (("box", "rgba(76,141,255,0.42)", "none"), "Volume Profile der letzten 240 Kerzen rechts neben der letzten Kerze (130 Zeilen, Breite 40, Abstand 13), Value Area 70 % kräftiger", "Volume profile of the last 240 candles right of the last candle (130 rows, width 40, offset 13), value area 70 % stronger"),
        (("box", "rgba(245,197,66,0.75)", "none"), "POC gelb; HVN-Spitzen hell, LVN-Täler als gepunktete Linie", "POC yellow; HVN peaks bright, LVN troughs as a dotted line"),
    ],
    "vpoc": [
        (("line", "#1e5cff", "solid"), "VPOC der Kerze: blau = Käuferseite, pink = Verkäuferseite (Delta der POC-Zeile)", "Candle VPOC: blue = buy side, pink = sell side (delta of the POC row)"),
        (("line", "#ff9800", "solid"), "orange = Schwelle überschritten (POC-Zeile hat mind. 50 % des Kerzenvolumens)", "Orange = threshold exceeded (POC row holds at least 50 % of the candle volume)"),
        (("dot", "none", "#ef5350", False), "roter Ring = Trapped VPOC: die Kerze schloss gegen die Seite des VPOC", "Red ring = trapped VPOC: the candle closed against the VPOC's side"),
    ],
    "plans_lagebild": [(("line", PLAN_ENTRY, "solid"), "Trades des Lagebilds: ein Gesamturteil aus Trend, Zone und Orderflow, Gewinner laufen bis zur nächsten großen Zone (nur Papier), Zeichen wie unten",
                        "Market picture trades: one overall verdict from trend, zone and order flow, winners run to the next big zone (paper only), marks as below")],
    "plans_gehirn": [(("line", PLAN_ENTRY, "solid"), "Trades des KI-Gehirns: das Modell urteilt über alle Zutaten (nur Papier, gegen Zufall gezählt)",
                      "AI brain trades: the model judges all inputs (paper only, counted against chance)")],
    "plans_short": [(("line", PLAN_ENTRY, "solid"), "Alte Regel 15m: zählt im Hintergrund weiter, startet ausgeblendet", "Old 15m rule: keeps counting in the background, starts hidden")],
    "plans_mid": [(("line", PLAN_ENTRY, "solid"), "Alte Regel 1h: zählt im Hintergrund weiter, startet ausgeblendet", "Old 1h rule: keeps counting in the background, starts hidden")],
    "plans_long": [(("line", PLAN_ENTRY, "solid"), "Alte Regel 1D: zählt im Hintergrund weiter, startet ausgeblendet", "Old 1D rule: keeps counting in the background, starts hidden")],
    "plans_old": [(("line", PLAN_ENTRY, "dashed"), "frühere Testversionen auf 30m (TIM-, Struktur-, VP-Regel)", "Earlier test versions on 30m (TIM, structure, VP rule)")],
    "gamma": [
        (("line", *GAMMA["call_wall"]), "Call Gamma Wall (blau): größtes Call-Gamma über dem Preis; wandert mit dem Preis", "Call gamma wall (blue): largest call gamma above the price; moves with the price"),
        (("line", *GAMMA["put_wall"]), "Put Gamma Wall (orange): größtes Put-Gamma unter dem Preis; wandert mit dem Preis", "Put gamma wall (orange): largest put gamma below the price; moves with the price"),
        (("line", *GAMMA["oi_call"]), "Call-/Put-OI-Wand (blau/orange gestrichelt): Strike mit dem größten offenen Bestand je Seite (8 h alt), kein Gamma-Level", "Most open calls/puts (blue/orange, dashed): strike with the most open option contracts per side (8 h old), not a gamma level"),
        (("line", *GAMMA["flip"]), "Gamma Flip (gelb): hier wechselt das Modell-GEX das Vorzeichen; die Richtung steht in der Linien-Notiz. Hängt an der Annahme", "Gamma flip (yellow): model GEX changes sign here; the line note says in which direction. Depends on the assumption"),
        (("line", *GAMMA["max_pain"]), "Max Pain (grau gestrichelt)", "Max pain (grey, dashed)"),
        (("line", *GAMMA["em_high"]), "erwartete Spanne oben/unten aus den Optionspreisen (gepunktet)", "Expected move up/down from option prices (dotted)"),
        (("line", *GAMMA["flip"]), "Alles Schätzung aus Deribit (Annahme: Händler long Calls, short Puts); Wirkung auf den BTC-Preis ungetestet. Jede Linie beginnt dort, wo das Level seinen jetzigen Wert bekam", "All estimates from Deribit (assumption: dealers long calls, short puts); effect on the BTC price untested. Each line starts where the level reached its current value"),
    ],
    "reading": [
        (("line", "#5b8cff", "solid"), "TIMs Deutung in Kästen, je mit Linie zur Kerze oder Marke, die sie erklärt (Englisch). Nur nach Anmeldung", "TIM's reading in boxes, each with a line to the candle or level it explains (English). Login only"),
        (("line", "#3ddc97", "dashed"), "Gestrichelt: Widerstand (grün) und Stütze (rot); rotes Band = dünne Zone mit wenig Handel. Beschreibt, was passiert ist; kein Signal", "Dashed: resistance (green) and support (red); red band = thin zone with little trading. Describes what happened; no signal"),
    ],
    "reading_de": [
        (("line", "#5b8cff", "solid"), "Dieselbe Deutung auf Deutsch. Nur nach Anmeldung", "The same reading in German. Login only"),
    ],
    "gamma_ob": [
        (("line", "#ffd24a", "solid"), "Gelbes Band: Gamma-Level, an dem im Orderbuch (Binance Perp, eigene Aufzeichnung) seit mindestens 30 Minuten eine große Auftragsmauer steht", "Yellow band: gamma level with a large order book wall (Binance perp, own recording) standing for at least 30 minutes"),
        (("line", "#ffd24a", "solid"), "Mauer = Preisstufe mit mindestens 5-fach so viel wartenden Aufträgen wie üblich; Aufträge können jederzeit zurückgezogen werden. Nur BTC, nur Anzeige; ob die Zonen halten, wird nur mitgezählt (ohne Vergleichsgruppe, kein Beleg)", "Wall = price step with at least 5 times the usual resting orders; orders can be pulled at any time. BTC only, display only; whether the zones hold is only being counted (no control group, no evidence)"),
    ],
    "gex": [
        (("line", "#4ea8ff", "solid"), "Blau = Calls, Orange = Puts (die Optionsart, nicht Long oder Short). Drei getrennte Spalten rechts, jede mit eigener Einheit und Skala", "Blue = calls, orange = puts (the option type, not long or short). Three separate columns at the right, each with its own unit and scale"),
        (("line", "#ff9f43", "solid"), "OI = offener Bestand in der Einheit des Coins (Deribit, 8 h alt). GEX = Modell-Gamma-Exposure in USD je 1 %. Vol = in 24 h gehandelte Optionen in der Einheit des Coins (Eröffnung oder Schließung unbekannt; große Block-Geschäfte kommen 8 h verspätet)", "OI = open interest in coin units (Deribit, 8 h old). GEX = model gamma exposure in USD per 1 %. Vol = options traded in 24 h in coin units (opening or closing unknown; large block trades arrive 8 h late)"),
        (("line", "#ffb020", "solid"), "Modellannahme, nicht beobachtet: Händler long Calls, short Puts. Das GEX-Vorzeichen und jedes Regime hängen daran. Nur Anzeige, kein Signal", "Model assumption, not observed: dealers long calls, short puts. The GEX sign and every regime depend on it. Display only, no signal"),
    ],
    "liq": [
        (("box", "rgba(253,231,37,0.8)", "rgba(68,1,84,0.8)"), "Heatmap-Bänder: dunkellila = wenig, türkis/grün = mittel, gelb = viel geschätzte Liquidation; bis 1h Kurzfrist-Karte (5 Min, 3 Tage), darüber 4h-Karte", "Heatmap bands: dark purple = little, teal/green = medium, yellow = much estimated liquidation; up to 1h the short-term map (5 min, 3 days), above it the 4h map"),
        (("line", LIQ["above"], "dashed"), "Schätzung: Liquidations-Cluster über dem Kurs (Shorts), orange", "Estimate: liquidation cluster above price (shorts), orange"),
        (("line", LIQ["below"], "dashed"), "Schätzung: Cluster unter dem Kurs (Longs), blau; Modell, keine echten Ereignisse", "Estimate: cluster below price (longs), blue; a model, not real events"),
    ],
    "liqev": [
        (("tri_down", "rgba(239,83,80,0.55)", SELL), "echte Long-Liquidation = Zwangsverkauf (rotes Dreieck nach unten)", "Real long liquidation = forced sell (red triangle pointing down)"),
        (("tri_up", "rgba(38,200,140,0.55)", BUY), "echte Short-Liquidation = Zwangskauf (grünes Dreieck nach oben)", "Real short liquidation = forced buy (green triangle pointing up)"),
        (("tri_down", "none", SELL), "hohles Dreieck = Bybit, gefüllt = Binance; Zahl = Betrag in $", "Hollow triangle = Bybit, filled = Binance; number = size in $"),
    ],
    "cvd": [
        (("line", "#5ec8d8", "solid"), "CVD Spot (hellblau): laufende Summe des Deltas", "CVD spot (light blue): running sum of delta"),
        (("line", "#ffb020", "solid"), "CVD Perp (orange); Spot und Perp nie addiert", "CVD perp (orange); spot and perp never added"),
    ],
    "delta": [
        (("line", "#5b7cfa", "solid"), "Delta je Kerze: blau = mehr Marktkäufe, rot = mehr Marktverkäufe", "Delta per candle: blue = more market buys, red = more market sells"),
        (("line", "#e8ecf3", "solid"), "weiße Linien = Schwelle für ungewöhnlich großes Delta (90 % der Kerzen liegen darunter)", "White lines = threshold for unusually large delta (90% of candles stay below)"),
    ],
    "oi": [
        (("line", "#c3cad6", "solid"), "Open Interest Binance (grau), Band unter dem Chart", "Open interest Binance (grey), band below the chart"),
        (("line", "#f7a35c", "solid"), "Open Interest Bybit (orange), gleiche Skala in BTC", "Open interest Bybit (orange), same scale in BTC"),
        (("bar", "rgba(255,107,61,0.85)"), "Z-Score-Säulen: orange ≥ +2 (ungewöhnlich viel), blau ≤ −2, grau dazwischen", "Z-score columns: orange ≥ +2 (unusually high), blue ≤ −2, grey in between"),
    ],
    "funding": [(("bar", "rgba(255,107,61,0.85)"), "Funding je 8 h: orange = hoch (Longs zahlen viel), blau = negativ, grau = normal", "Funding per 8 h: orange = high (longs pay a lot), blue = negative, grey = normal")],
    "premium": [(("box", "rgba(38,166,154,0.28)", GREEN), "Coinbase-Premium: grün über 0 (US-Käufer zahlen mehr), rot unter 0", "Coinbase premium: green above 0 (US buyers pay more), red below 0")],
    "dominance": [
        (("line", "#f7931a", "solid"), "BTC-Dominanz (orange), täglich", "BTC dominance (orange), daily"),
        (("line", "#26a17b", "solid"), "USDT-Dominanz (grün): steigt meist, wenn Geld aus Krypto in Stablecoins geht", "USDT dominance (green): usually rises when money leaves crypto for stablecoins"),
    ],
    "usdtd_swing": [(("line", "#e6e9ef", "solid"), "USDT.D: Swing-Hoch (Pfeil ab) und Swing-Tief (Pfeil auf) mit Wert, wie im TradingView-Bild", "USDT.D: swing high (arrow down) and swing low (arrow up) with value, as on the TradingView picture")],
    "usdtd_sr": [(("line", "#8a94a6", "dashed"), "USDT.D: letztes Swing-Hoch (Widerstand) und -Tief (Unterstützung), Marke, kein Signal", "USDT.D: latest swing high (resistance) and low (support), a mark, not a signal")],
    "monday": [(_line("monday"), "Hoch und Tief des letzten Wochenendes und des Montags dieser Woche (hellgrün gestrichelt)", "High and low of the last weekend and of this week's Monday (light green, dashed)")],
    "elliott": [
        (("line", "#d9a7ff", "solid"), "Elliott Wave: eine mögliche Zählung (1 bis 5, dann A, B, C) auf 1h, 4h und Tag; gestrichelte Linie = ein Schlusskurs dahinter beendet sie", "Elliott wave: one possible count (1 to 5, then A, B, C) on 1h, 4h and day; dashed line = a close beyond it ends the count"),
        (("line", "#d9a7ff", "dashed"), "Auch Zufallskurse ergeben meist eine Zählung: Zeichenhilfe, ungetestet, kein Signal", "Random prices mostly give a count too: a drawing aid, untested, not a signal"),
    ],
    "overview": [(("box", "rgba(240,207,107,0.30)", "none"), "TIM Gesamtbild: Zone aus mehreren Ebenen (blass: nur eine)", "TIM overview: zone from several layers (pale: only one)")],
    "usdtd_ema": [(("line", "#f5c542", "solid"), "USDT.D: EMA 20 (gelb) und EMA 50 (türkis)", "USDT.D: EMA 20 (yellow) and EMA 50 (teal)")],
    "macro": [
        (("square", "#f0b429"), "US-CPI oder FOMC, bereits veröffentlicht (gelbes Quadrat über der Kerze)", "US CPI or FOMC, already released (yellow square above the candle)"),
        (("square", "#8491a3"), "kommender Termin (graues Quadrat rechts der letzten Kerze, bis 14 Tage voraus)", "Upcoming release (grey square right of the last candle, up to 14 days ahead)"),
    ],
}

# Zeichen, die alle Plan-Ebenen gemeinsam haben.
PLAN_MARKS: list[Mark] = [
    (("line", PLAN_ENTRY, "solid"), "Einstieg (blau; gestrichelt = wartet noch auf Füllung)", "Entry (blue; dashed = still waiting for a fill)"),
    (("line", PLAN_STOP, "dashed"), "Stop-Loss SL (rot gestrichelt)", "Stop loss SL (red, dashed)"),
    (("line", PLAN_TARGET, "dotted"), "Ziele TP1, TP2 … (grün gepunktet)", "Targets TP1, TP2 … (green, dotted)"),
    (("box", "rgba(38,166,154,0.22)", "rgba(38,166,154,0.8)"), "Positionsbox: grün bis zum Ziel, rot bis zum Stop; blass = geschlossen", "Position box: green to target, red to stop; faded = closed"),
    (("arrow_up", PLAN_TARGET), "Pfeil = gefüllt (grün nach oben Long, rot nach unten Short)", "Arrow = filled (green up long, red down short)"),
    (("dot", PLAN_TARGET, PLAN_TARGET, False), "Kreis = geschlossen, mit Ergebnis in R (grün Gewinn, rot Verlust, grau ±0)", "Circle = closed, with result in R (green win, red loss, grey ±0)"),
    (("line", "#ffb020", "solid"), "orange Stufenlinie = nachgezogener Stop (Läufer)", "Orange step line = trailing stop (runner)"),
]

# Ampelfarben der Kacheln (cockpit.tiles.STATES).
STATE_INFO: list[tuple[str, str, str]] = [
    ("ok", "Grün · OK", "geprüft gesund und frisch."),
    ("warn", "Gelb · Prüfen", "bitte ansehen: veraltet, wartet, teilweise oder eingeschränkt. Der Grund steht in der Kachel."),
    ("fail", "Rot · Fehler", "ein gemessener Fehler. Der Grund steht in der Kachel, ein Klick führt zu den Details."),
    ("unknown", "Grau · Keine Daten", "keine Daten oder bewusst aus. Auch hier steht immer der Grund dabei."),
]
STATE_COLOR = {"ok": "#35d39a", "warn": "#f0b429", "fail": "#ff5c6c", "unknown": "#8491a3"}

# Kacheln im Control Center: (id, Name wie in der Kachel, Bereich, was sie zeigt).
# Ids mit {sym} gibt es je Coin (BTC ohne Endung, sonst _eth, _sol …).
TILES: list[tuple[str, str, str, str]] = [
    ("runtime", "TIM-Laufzeit", "System", "Läuft TIMs Hauptprozess, seit wann, und welche Prüfungen gerade scheitern."),
    ("market_data", "Marktdaten", "System", "Wie alt die letzten Binance-Spot-Daten sind; gelb/rot, wenn der Datenstrom stockt."),
    ("database", "Datenbank", "System", "Ist PostgreSQL verbunden."),
    ("watchdog", "Watchdog", "System", "Ergebnis des Wächters, der TIM alle 30 s prüft und bei drei roten Runden neu startet."),
    ("deploy", "Deploy-Stand", "System", "Welcher Commit läuft und ob der Dashboard-Agent ihn sauber nachgezogen hat."),
    ("ci", "CI-Test", "System", "Ergebnis des letzten vollen Testlaufs zum laufenden Stand (grün/rot gezählt)."),
    ("backup", "Backup", "System", "Größe und Alter der letzten Sicherung; gelb, wenn sie zu alt ist."),
    ("price", "BTC-Preis", "Markt", "Letzter BTC-Schlusskurs aus TIMs Kerzen."),
    ("market_state", "Marktzustand", "Markt", "Was TIMs Analyse auf 30m sieht (z. B. Trend, Range) und der Auktionszustand."),
    ("setup", "Setup-Pfad", "Markt", "Entscheidung der 30m-Pipeline: Plan, warten oder kein Trade, und was noch fehlt."),
    ("block", "Nächste Sperrzeit", "Markt", "Nächste Handelssperre um die NY-Eröffnung (15 min davor bis 30 min danach)."),
    ("bias", "Übergeordneter Bias", "Markt", "Richtung aus der Vorbereitung: 1h-Struktur, Tages- und Wochen-Value."),
    ("orderflow", "Orderflow", "Markt", "Live-Orderflow-Lage: Delta, Absorption, Imbalances der letzten Kerzen (nur Beobachtung)."),
    ("barometer", "Makro-Barometer", "Markt", "Wochenlage der Makro-Treiber (Realzins, Dollar, Liquidität …): wie viele waren bis 2024 Rückenwind oder Gegenwind für BTC, dazu der nächste Termin (nur Beschreibung, kein Signal)."),
    ("plan_journal", "Plan-Journal", "Journale", "Papier-Pläne von TIM: offen, gefüllt, Ergebnis in R. Rot = Ereignislog beschädigt."),
    ("trader_journal", "Trader-Journal", "Journale", "Deine eigenen eingetragenen Trades."),
    ("own_data", "Eigene Daten", "System", "Zusammenfassung von TIMs eigener Datensammlung (Trades, OI, Gamma, Bybit)."),
    ("own_perp{sym}", "Perp-Orderflow", "Betrieb", "Sammler der Binance-Perp-Trades je Coin: Tage gespeichert, Neuverbindungen."),
    ("own_oi{sym}", "Open Interest 1h", "Betrieb", "Gespeicherte Stunden Open Interest je Coin."),
    ("own_bybit", "Bybit-Orderflow (Bubbles)", "Betrieb", "Sammler der Bybit-Perp-Trades für die hohlen Bubbles: Tage gespeichert, Neuverbindungen in 24 h."),
    ("own_monkey", "Monkey Bands (Orderbuch)", "Betrieb", "Sammler für das Übergewicht im Orderbuch von sechs Spot-Börsen (alle 2 min)."),
    ("own_liq_{venue}", "Liquidationen Binance / Bybit", "Betrieb", "Rohdaten der echten Liquidationen je Börse (Quelle der Dreiecke im Chart)."),
    ("own_gamma", "Gamma-Walls", "Betrieb", "Gespeicherte Schnappschüsse von Call/Put Wall und Gamma Flip (alle 5 min)."),
    ("own_backup", "Kopie eigene Daten", "Betrieb", "Tägliche Kopie der eigenen Daten: wann zuletzt, wie groß, ob vollständig."),
    ("own_recorder_copy", "Kopie Recorder-Tage", "Betrieb",
     "Abgeschlossene Tagesdateien der Recorder (Orderbuch, Bitunix, Options-Flow), einmal kopiert: neu, vorhanden, fehlende Quelle."),
    ("own_gaps", "Datenlücken (Nachholer)", "Betrieb", "Offene Lücken in den eigenen Daten und ob der Nachholer sie füllt."),
    ("hermes", "TIM-KI (Hermes)", "Cockpit", "Läuft der lokale KI-Agent Hermes (liest TIM nur, kann nicht handeln)."),
    ("hermes_mcp", "TIM-Anbindung", "TIM-KI", "Ob Hermes TIMs Daten lesen kann."),
    ("hermes_model", "Modell", "TIM-KI", "Welches Sprachmodell Hermes gerade nutzt."),
    ("worker", "Issue-Worker", "Mac", "Der Mac-Worker, der GitHub-Issues abarbeitet: frei, arbeitet, hängt."),
    ("ci_runner", "CI-Runner", "Mac", "Ob auf dem Mac gerade ein Testlauf läuft."),
    ("queue", "Warteschlange", "Mac", "Issues, die bereit sind, und alle offenen."),
    ("server_model", "Server-Modell", "Mac", "Qwen-Modell auf dem Server: erreichbar, installiert, geladen (warm) oder kalt, mit Tunnel-Zustand."),
    ("triage", "Triage-Aufrufe (24 h)", "Mac", "Wie oft Claude in den letzten 24 Stunden offene Issues geprüft hat (höchstens 30 pro Tag)."),
    ("last_done", "Zuletzt erledigt", "Mac", "Letztes vom Worker erledigtes Issue mit PR."),
    ("model", "Lokales Modell", "Mac", "Lokales Sprachmodell (Ollama) des Workers."),
    ("trading_team", "Trading-Team", "Mac", "Papier-Trading-Team: offene Papier-Trades und Schatten-Einträge."),
    ("validator", "Validator", "Mac", "Forschungs-Validator: letzter Prüflauf der Research-Fälle."),
    ("server_health", "Server-Health", "Mac", "Sammelbericht der Systemprüfungen (CPU, Speicher, Dienste)."),
    ("history_recovery", "Lückenreparatur", "Mac", "Holt fehlende Kerzen nach Ausfällen nach."),
    ("readiness_inputs", "Readiness-Eingaben", "Mac", "Eingaben der früheren V2-Bereitschaft (Archiv)."),
    ("dashboard_refresh", "Dashboard-Agent", "Mac", "Zieht nach einem Merge den neuen Stand auf den Mac und startet die Seiten neu."),
]


# --- Zeichnen ------------------------------------------------------------------

_DASH = {"solid": "", "dashed": " stroke-dasharray='5 3'", "dotted": " stroke-dasharray='1.5 2.5'"}


def swatch(spec: Swatch) -> str:
    """Kleines SVG-Zeichen (28 × 14) für eine Legendenzeile."""
    kind = spec[0]
    c = [_safe(str(v)) for v in spec[1:]]
    if kind == "line":
        inner = f"<line x1='1' y1='7' x2='27' y2='7' stroke='{c[0]}' stroke-width='2'{_DASH.get(spec[2], '')}/>"
    elif kind == "box":
        inner = f"<rect x='3' y='2' width='22' height='10' rx='1' fill='{c[0]}' stroke='{c[1]}'/>"
    elif kind == "bar":
        inner = f"<rect x='10' y='2' width='8' height='11' fill='{c[0]}'/>"
    elif kind == "candle":
        inner = f"<line x1='14' y1='0' x2='14' y2='14' stroke='{c[0]}'/><rect x='10' y='3' width='8' height='8' fill='{c[0]}'/>"
    elif kind == "dot":
        dash = " stroke-dasharray='3 2'" if spec[3] else ""
        inner = f"<circle cx='14' cy='7' r='5.5' fill='{c[0]}' stroke='{c[1]}' stroke-width='1.3'{dash}/>"
    elif kind in ("tri_up", "tri_down"):
        points = "14,2 20,12 8,12" if kind == "tri_up" else "14,12 20,2 8,2"
        inner = f"<polygon points='{points}' fill='{c[0]}' stroke='{c[1]}' stroke-width='1.3'/>"
    elif kind in ("arrow_up", "arrow_down"):
        points = "14,1 20,8 16,8 16,13 12,13 12,8 8,8" if kind == "arrow_up" else "14,13 20,6 16,6 16,1 12,1 12,6 8,6"
        inner = f"<polygon points='{points}' fill='{c[0]}'/>"
    elif kind == "square":
        inner = f"<rect x='9' y='2' width='10' height='10' fill='{c[0]}'/>"
    elif kind == "state":
        inner = f"<circle cx='14' cy='7' r='5' fill='{c[0]}'/>"
    else:  # text
        inner = f"<text x='14' y='11' text-anchor='middle' font-size='10' font-weight='700' fill='{c[0]}'>{c[1]}</text>"
    return f"<svg class='lg-sw' width='28' height='14' viewBox='0 0 28 14' aria-hidden='true'>{inner}</svg>"


def _rows(marks: list[Mark], en: bool) -> str:
    return "".join(f"<li>{swatch(sw)}<span>{_safe(text_en if en else text_de)}</span></li>" for sw, text_de, text_en in marks)


def _layer_title(key: str, en: bool) -> str:
    if en:
        from src.dashboard.public_en import GROUPS_EN

        return GROUPS_EN.get(key, key)
    return GROUP_NAMES.get(key, key)


def chart_blocks(lang: str = "de") -> str:
    """Alle Chart-Abschnitte als Liste von Blöcken (für Chart-Legende und Seite /legende)."""
    en = lang == "en"
    blocks = [f"<div class='lg-block'><h4>{'Basics' if en else 'Grundlagen'}</h4><ul>{_rows(BASICS, en)}</ul></div>"]
    for key in GROUP_NAMES:
        blocks.append(f"<div class='lg-block'><h4>{_safe(_layer_title(key, en))}</h4><ul>{_rows(LAYERS[key], en)}</ul></div>")
        if key == "plans_old":
            title = "TIM plans: marks" if en else "TIM-Pläne: Zeichen"
            blocks.append(f"<div class='lg-block'><h4>{title}</h4><ul>{_rows(PLAN_MARKS, en)}</ul></div>")
    return "".join(blocks)


def chart_legend(lang: str = "de") -> str:
    """Aufklappbare Legende unter dem Chart; zu, damit sie am Handy nicht im Weg ist."""
    en = lang == "en"
    if en:
        head = "Legend: what every line, colour and symbol means"
        foot = (f"Terms such as delta, imbalance or absorption: <a href='{GLOSSARY}' rel='noopener noreferrer'>orderflow glossary</a>. "
                "Display only, no orders.")
    else:
        head = "Legende: was jede Linie, Farbe und jedes Symbol bedeutet"
        foot = ("Ganze Legende mit Ampelfarben und Kacheln: <a href='/legende'>Legende</a>. "
                "Begriffe wie Delta, Imbalance, Absorption: Orderflow-Glossar <code>docs/knowledge/ORDERFLOW_BEGRIFFE.md</code>.")
    return (f"<details class='cc-section tc-lgd' id='legende'><summary>{head}</summary>"
            f"<div class='lg-grid'>{chart_blocks(lang)}</div><p class='cc-note'>{foot}</p></details>")


def render_legend_page() -> str:
    """Seite /legende im Control Center: Ampel, Kacheln, Chart."""
    from src.dashboard.layout import _layout

    states = "".join(
        f"<li>{swatch(('state', STATE_COLOR[key]))}<span><b>{_safe(name)}</b>: {_safe(text)}</span></li>" for key, name, text in STATE_INFO)
    tiles = "".join(
        f"<tr><td><b>{_safe(label)}</b></td><td>{_safe(area)}</td><td>{_safe(text)}</td></tr>" for _, label, area, text in TILES)
    body = (
        "<div class='hero'><div><h1>Legende</h1><p>Was die Farben, Kacheln, Ebenen und Symbole in Control Center und TIM-Chart bedeuten. "
        "Begriffe wie Delta, Imbalance oder Absorption sind im Orderflow-Glossar definiert "
        "(<code>docs/knowledge/ORDERFLOW_BEGRIFFE.md</code>).</p></div></div>"
        "<section class='cc-section'><h2>Ampelfarben</h2><p class='cc-note'>Jede Kachel und jeder Punkt im Control Center folgt derselben Regel. "
        "Eine Kachel, die nicht grün ist, nennt immer den Grund; zu alte Daten machen sie mindestens gelb.</p>"
        f"<ul class='lg-list'>{states}</ul></section>"
        "<section class='cc-section'><h2>Kacheln</h2><p class='cc-note'>Wert oben, Grund darunter, Quelle und Alter klein. "
        "Ein Klick auf die Kachel öffnet die Detailseite.</p>"
        f"<div class='table-wrap lg-tiles'><table><thead><tr><th>Kachel</th><th>Bereich</th><th>Was sie zeigt</th></tr></thead><tbody>{tiles}</tbody></table></div></section>"
        "<section class='cc-section'><h2>TIM-Chart</h2><p class='cc-note'>Jede Ebene lässt sich über die Haken über dem Chart ein- und ausblenden. "
        "Spot/Perp wählt, aus welchen Trades Profil, Footprint und Delta kommen. Nur Anzeige, keine Order.</p>"
        f"<div class='lg-grid'>{chart_blocks('de')}</div></section>"
    )
    return _layout("Legende", "Legende", body, refresh=False)
