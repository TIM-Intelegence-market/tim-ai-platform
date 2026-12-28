"""Guide to the layouts of the TIM chart, in English and German (Uzi 28.11.2026).

Plain words for a reader with little trading knowledge: how to pick a layout, how to keep an own one, and what each
TIM layout shows. The page is open (no login), like the chart itself. One entry per layout in ``tim_chart.js``
(``TIM_LAYOUTS``); ``tests/test_layout_guide.py`` fails when a layout is added there without an entry here.
"""

from __future__ import annotations

from src.dashboard.helpers import _safe

# Layout id in tim_chart.js -> (English name on the page, German name, English: what you see, German, English: good for, German)
# Out of the chart's menu since 28.12.2026 (Uzi: "aufräumen") and so out of the guide; SHOW_MIXED in tim_chart.js brings them back.
HIDDEN = frozenset(f"tim:{name}" for name in ("read", "trades", "pro", "exo", "exovp", "exotpo", "usdtd", "gammazones", "desk", "ai",
                                                "tape", "mine", "nasdaq", "order", "standard"))
LAYOUTS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    ("tim:overview", "TIM overview", "TIM Gesamtbild",
     "The next zones above and below the price, where important prices of several layers lie close together (bright: several "
     "layers, pale: one). Above the chart one arrow per layer (auction, TPO, volume profile, VWAP, orderflow) and the sum in one line.",
     "Die nächsten Zonen über und unter dem Preis, an denen wichtige Preise mehrerer Ebenen dicht beieinander liegen (hell: "
     "mehrere Ebenen, blass: eine). Über dem Chart ein Pfeil je Ebene (Auktion, TPO, Volume Profile, VWAP, Orderflow) und die Summe in einer Zeile.",
     "Everything at a glance; the chart starts here.", "Start: alles auf einen Blick."),
    ("tim:quarter", "15 minutes: who is pushing", "15 Minuten: wer drückt",
     "The overview for today with order flow: large orders as bubbles, places hit again and again, real forced closes, US dates, and below "
     "buying minus selling per candle, summed up (CVD) and open positions.",
     "Das Gesamtbild für heute mit Orderflow: große Orders als Blasen, mehrfach getroffene Preise, echte Zwangsschließungen, US-Termine und unten "
     "Kauf minus Verkauf je Kerze, aufsummiert (CVD) und offene Positionen.",
     "The timing: who is pushing right now.", "Das Timing: wer macht gerade Druck."),
    ("tim:hour", "1 hour: today", "1 Stunde: heute",
     "The overview for today: the next zones, where most was traded each day (bars), large orders as bubbles, real forced closes, US dates; "
     "below buying minus selling, CVD and open positions.",
     "Das Gesamtbild für heute: die nächsten Zonen, wo an jedem Tag am meisten gehandelt wurde (Balken), große Orders als Blasen, echte "
     "Zwangsschließungen, US-Termine; unten Kauf minus Verkauf, CVD und offene Positionen.",
     "The view for today.", "Der Blick auf heute."),
    ("tim:four", "4 hours: this week", "4 Stunden: diese Woche",
     "The overview for the week: zones from last week, this week and the month, breaks of the structure (BOS / MSS), one possible Elliott "
     "count, large orders as bubbles, US dates; below buying minus selling, CVD and open positions.",
     "Das Gesamtbild für die Woche: Zonen aus Vorwoche, dieser Woche und dem Monat, Strukturbrüche (BOS / MSS), eine mögliche "
     "Elliott-Zählung, große Orders als Blasen, US-Termine; unten Kauf minus Verkauf, CVD und offene Positionen.",
     "The view for the next days.", "Der Blick auf die nächsten Tage."),
    ("tim:daily", "Day: month and quarter", "Tag: Monat und Quartal",
     "The overview from far away: zones from last month, last quarter and the average prices, structure, one possible Elliott count, US "
     "dates (CPI, FOMC); below buying minus selling per day (about two weeks back), open positions and funding.",
     "Das Gesamtbild aus der Ferne: Zonen aus Vormonat, Vorquartal und den Durchschnittspreisen, Struktur, eine mögliche "
     "Elliott-Zählung, US-Termine (CPI, FOMC); unten Kauf minus Verkauf je Tag (etwa zwei Wochen zurück), offene Positionen und Funding.",
     "The big direction.", "Die große Richtung."),
    ("tim:auction", "Auction", "Auktion",
     "High, low and fair-price area of yesterday and last week, the trading hours of Asia, London and New York, the first 90 minutes, last weekend and Monday.",
     "Hoch, Tief und Bereich des fairen Preises von gestern und der Vorwoche, Handelszeiten von Asien, London und New York, die ersten 90 Minuten, letztes Wochenende und Montag.",
     "Seeing whether the price is inside or outside its old range.", "Sehen, ob der Preis in seiner alten Spanne liegt oder draußen."),
    ("tim:tpo", "TPO", "TPO",
     "Day profiles made of letters: where the price spent how much time, plus the same for this and last month as lines.",
     "Tagesprofile aus Buchstaben: wo der Preis wie lange war, dazu dasselbe für diesen und den letzten Monat als Linien.",
     "Where the market finds its \"fair\" price.", "Wo der Markt seinen \"fairen\" Preis findet."),
    ("tim:vp", "Volume profile", "Volume Profile",
     "How much was traded at each price (bars for each day), the running price with the most trading and old ones not reached again (naked POC).",
     "Wie viel an jedem Preis gehandelt wurde (Balken je Tag), der laufende Preis mit dem meisten Handel und alte, die noch nicht wieder erreicht wurden (naked POC).",
     "Important prices with a lot of trading.", "Wichtige Preise mit viel Handel."),
    ("tim:vwap", "VWAP", "VWAP",
     "The average price of the week, month, quarter and year, with bands around the week.",
     "Der Durchschnittspreis von Woche, Monat, Quartal und Jahr, mit Bändern um die Woche.",
     "Seeing whether the price is dear or cheap against its average.", "Sehen, ob der Preis über oder unter seinem Durchschnitt liegt."),
    ("tim:orderflow", "Orderflow", "Orderflow",
     "Large single orders as bubbles, buying minus selling per candle and summed up (CVD), open positions (open interest), real forced closes (liquidations).",
     "Große Einzelorders als Blasen, Kauf minus Verkauf je Kerze und aufsummiert (CVD), offene Positionen (Open Interest), echte Zwangsschließungen (Liquidationen).",
     "Seeing who is pushing right now.", "Sehen, wer gerade Druck macht."),
    ("tim:footprint", "Footprint", "Footprint",
     "Buying minus selling at each price inside every candle, zoomed in, large orders, the sum per candle and open positions at the bottom.",
     "Kauf minus Verkauf an jedem Preis in jeder Kerze, nah herangeholt, große Orders, unten die Summe je Kerze und offene Positionen.",
     "Understanding the market candle by candle.", "Kerze für Kerze verstehen."),
    ("tim:monkey", "Monkey Bands", "Monkey Bands",
     "Bitcoin, coloured zones 1 to 10 % away from the price: green below where more buy orders wait, red above where more sell orders wait, "
     "the brighter the stronger. The record starts on 28 December 2026 and grows from there.",
     "Bitcoin, farbige Zonen 1 bis 10 % neben dem Preis: grün darunter, wo mehr Kaufaufträge warten, rot darüber, wo mehr Verkaufsaufträge warten, "
     "je heller, desto stärker. Die Aufzeichnung beginnt am 28. Dezember 2026 und wächst ab dann.",
     "Seeing which side of the order book is heavier. Orders can be pulled, no signal.",
     "Sehen, welche Seite im Orderbuch schwerer wiegt. Aufträge können verschwinden, kein Signal."),
    ("tim:elliott", "Elliott wave", "Elliott Wave",
     "One possible wave count (1 to 5, then A, B, C) on 1 hour, 4 hours or day, and the price at which it ends. Random prices mostly give a count too.",
     "Eine mögliche Wellenzählung (1 bis 5, dann A, B, C) auf 1 Stunde, 4 Stunden oder Tag und der Preis, an dem sie endet. Auch Zufallskurse ergeben meist eine Zählung.",
     "A drawing aid, not proof.", "Zeichenhilfe, kein Beweis."),
    ("tim:structure", "Structure", "Struktur",
     "Marks when the trend goes on or turns (BOS / MSS) and trend lines.",
     "Markierungen, wenn der Trend weiterläuft oder kippt (BOS / MSS) und Trendlinien.",
     "Seeing the trend and where it would turn.", "Trend sehen und wo er kippen würde."),
    ("tim:gex", "GEX", "GEX",
     "Bitcoin 1 h perp, options view: three separate columns per price step at the right edge (open interest, model gamma, "
     "options traded in 24 hours; calls blue, puts orange), plus the option lines (flip, call gamma wall, put gamma wall, max pain, "
     "expected move) and the zones where an option line meets a wall in the perp order book. The dealer position is an assumption, no signal.",
     "Bitcoin 1 Std Perp, Options-Ansicht: drei getrennte Spalten je Preisstufe am rechten Rand (offener Bestand, Modell-Gamma, "
     "in 24 Stunden gehandelte Optionen; Calls blau, Puts orange), dazu die Options-Linien (Flip, Call-Gamma-Wand, Put-Gamma-Wand, "
     "Max Pain, erwartete Spanne) und die Zonen, an denen eine Options-Linie auf eine Wand im Perp-Orderbuch trifft. Die Händler-Position ist eine Annahme, kein Signal.",
     "Seeing where the options sit and whether swings get amplified or dampened.",
     "Sehen, wo die Optionen liegen und ob Ausschläge verstärkt oder gedämpft werden."),
    ("tim:positioning", "Positioning", "Positionierung",
     "Open positions, funding (shows whether too many bet on rising or falling prices), the price gap of US buyers "
     "(Coinbase premium), a liquidation map (an estimate only) and real liquidations.",
     "Offene Positionen, Funding (zeigt, ob zu viele auf steigende oder fallende Kurse setzen), Preisunterschied bei "
     "US-Käufern (Coinbase-Premium), Liquidations-Karte (nur Schätzung) und echte Liquidationen.",
     "How the other traders are placed.", "Wie die anderen Händler aufgestellt sind."),
    ("tim:macro", "Macro", "Makro",
     "The share of Bitcoin and USDT in the crypto market, important US dates (inflation CPI, rate decision FOMC), quarter and year lines.",
     "Anteil von Bitcoin und USDT am Kryptomarkt, wichtige US-Termine (Inflation CPI, Zinsentscheid FOMC), Quartals- und Jahreslinien.",
     "The big picture and the dates when prices can jump.", "Großes Bild und Termine, an denen es knallen kann."),
    ("tim:read", "Read", "Lesen",
     "The basic lines, the trading hours of Asia, London and New York, the average price (VWAP) and TIM's 1-hour plans.",
     "Grundlinien, Handelszeiten von Asien, London und New York, Durchschnittspreis (VWAP), TIMs Pläne auf 1 Stunde.",
     "A calm look at the basic lines.", "Ruhiger Blick auf die Grundlinien."),
    ("tim:trades", "TIM's trades", "TIMs Trades",
     "TIM's paper plans for short (15 min), mid (1 hour) and long (1 day). Visible after logging in.",
     "TIMs Papier-Pläne für kurz (15 Min), mittel (1 Std) und lang (1 Tag). Sichtbar nach dem Anmelden.",
     "Seeing where TIM would have entered (paper only, no real money).", "Sehen, wo TIM eingestiegen wäre (nur Papier, kein Echtgeld)."),
    ("tim:pro", "Orderflow Pro", "Orderflow Pro",
     "Bitcoin 15 min perp: buying and selling as a profile in the candle, large orders, trading per price, buying or "
     "selling pressure, open positions.",
     "Bitcoin 15 Min Perp: Kauf und Verkauf als Profil in der Kerze, große Orders, Handel je Preis, Kauf- oder "
     "Verkaufsdruck, offene Positionen.",
     "A close look at Bitcoin in the short run.", "Genauer Blick auf Bitcoin kurzfristig."),
    ("tim:exo", "Exo workspace", "Exo-Workspace",
     "Bitcoin 15 min perp without the basic lines: average price with bands, large orders, liquidations, open positions, buying and selling.",
     "Bitcoin 15 Min Perp ohne Grundlinien: Durchschnittspreis mit Bändern, große Orders, Liquidationen, offene Positionen, Kauf und Verkauf.",
     "A copy of the Exo template.", "Nachbau der Exo-Vorlage."),
    ("tim:exovp", "Exo profile", "Exo-Profil",
     "Bitcoin 15 min perp: trading per price over the last 240 candles, the price with the most trading in each candle, large orders.",
     "Bitcoin 15 Min Perp: Handel je Preis über die letzten 240 Kerzen, Preis mit dem meisten Handel je Kerze, große Orders.",
     "The Exo template, seen as a profile.", "Nachbau der Exo-Vorlage, Profil-Blick."),
    ("tim:exotpo", "Exo TPO", "Exo-TPO",
     "Bitcoin 30 min perp: letter profiles, trading hours, open trading prices, trading per price.",
     "Bitcoin 30 Min Perp: Buchstaben-Profile, Handelszeiten, offene Handelspreise, Handel je Preis.",
     "The Exo template, seen in time.", "Nachbau der Exo-Vorlage, Zeit-Blick."),
    ("tim:usdtd", "USDT.D", "USDT.D",
     "The share of the stablecoin USDT in the crypto market (1 hour): highs and lows with their value, two average lines, "
     "the latest floor and ceiling.",
     "Anteil der Stablecoin USDT am Kryptomarkt (1 Std): Hochs und Tiefs mit Wert, zwei Durchschnittslinien, letzte "
     "Unter- und Obergrenze.",
     "The mood of the whole crypto market: when USDT.D rises, people often take money out of crypto.",
     "Stimmung im ganzen Kryptomarkt: steigt USDT.D, ziehen Leute oft Geld aus Krypto ab."),
    ("tim:gammazones", "Gamma zones", "Gamma-Zonen",
     "Bitcoin 30 min perp: yellow bands at option prices where a large wall of orders stands in the order book, thin "
     "option lines, the day lines as next targets, buying and selling per candle.",
     "Bitcoin 30 Min Perp: gelbe Bänder an Options-Preisen, an denen im Orderbuch eine große Wand aus Orders steht, "
     "dünne Options-Linien, Tageslinien als nächste Ziele, Kauf und Verkauf je Kerze.",
     "Seeing how the price reacts at these zones.", "Sehen, wie der Preis an diesen Zonen reagiert."),
    ("tim:desk", "Market read", "Markt-Read",
     "Bitcoin 1 h, perp: each day's volume profile (does the fair price move or do days overlap), untouched POCs, VWAP, "
     "option walls, estimated liquidation clusters and real liquidations, and underneath net buying and selling (CVD), "
     "open interest and funding. The page \"Market read\" opens on it, with TIM's reading above the chart.",
     "Bitcoin 1 Std, Perp: Volumenprofil je Tag (wandert der faire Preis oder überlappen Tage), unberührte POCs, VWAP, "
     "Options-Wände, geschätzte Liquidations-Cluster und echte Liquidationen, darunter Netto-Kauf und -Verkauf (CVD), "
     "Open Interest und Funding. Die Seite \"Markt-Read\" öffnet darauf, mit TIMs Lesart über dem Chart.",
     "Reading price, auction and flow in one view.", "Preis, Auktion und Flow in einem Blick lesen."),
    ("tim:ai", "TIM AI overlay", "TIM-KI-Deutung",
     "Bitcoin 30 min: TIM's explanation as boxes right on the chart, plus buying and selling per candle and option lines. "
     "Only a logged-in visitor sees the boxes.",
     "Bitcoin 30 Min: TIMs Erklärung als Kästen direkt im Chart, dazu Kauf und Verkauf je Kerze und Options-Linien. "
     "Die Kästen sieht nur, wer angemeldet ist.",
     "Understanding how TIM reads the chart.", "TIMs Lesart des Charts verstehen."),
    ("tim:tape", "Tape & order book", "Tape & Orderbuch",
     "Bitcoin 1 min, perp: plain candles, big market orders as bubbles, zones where several big orders hit one price "
     "(count, side and size) and the live order book at the right edge (red sell orders above, green buy orders below).",
     "Bitcoin 1 Min, Perp: schlichte Kerzen, große Market Orders als Blasen, Zonen, an denen mehrere große Orders denselben "
     "Preis trafen (Anzahl, Seite und Menge), und das Orderbuch live am rechten Rand (rot Verkauf oben, grün Kauf unten).",
     "Watching where big orders hit and where orders wait, minute by minute.", "Sehen, wo große Orders einschlagen und wo Aufträge warten, Minute für Minute."),
    ("tim:mine", "My trading", "Mein Trading",
     "Bitcoin 15 min, perp: the day's high and low, option zones, places where several big orders hit (green buyers, "
     "red sellers, with count and size), the order book at the right edge with only the important orders and how long "
     "they have been waiting, buying minus selling per candle at the bottom, TIM's short plans. Switch to 4 h for the big picture.",
     "Bitcoin 15 Min, Perp: Tageshoch und -tief, Options-Zonen, Stellen, an denen mehrere große Orders einschlugen (grün "
     "Käufer, rot Verkäufer, mit Anzahl und Menge), rechts das Orderbuch nur mit wichtigen Aufträgen und wie lange sie "
     "schon stehen, unten Kauf minus Verkauf je Kerze, TIMs kurze Pläne. Für den Überblick auf 4 Std. umschalten.",
     "Trading from zone to zone: where is the zone, who hits it, where do orders wait.",
     "Von Zone zu Zone handeln: wo ist die Zone, wer schlägt ein, wo warten Aufträge."),
    ("tim:nasdaq", "Nasdaq", "Nasdaq",
     "Nasdaq-100 5 min, only during US trading hours: the day's and week's high and low, sessions with the first hour, "
     "VWAP, the day's volume profile and buying minus selling per candle. Volume profile and buying/selling are estimated "
     "from 1-minute candles, because there are no single Nasdaq trades. No option zones yet: TIM has no Nasdaq option data.",
     "Nasdaq-100 5 Min, nur zu US-Handelszeiten: Tages- und Wochenhoch und -tief, Sessions mit der ersten Stunde, VWAP, "
     "das Volumenprofil des Tages und Kauf minus Verkauf je Kerze. Volumenprofil und Kauf/Verkauf sind aus 1-Minuten-Kerzen "
     "geschätzt, weil es keine einzelnen Nasdaq-Trades gibt. Noch keine Options-Zonen: TIM hat keine Nasdaq-Optionsdaten.",
     "Following the Nasdaq next to Bitcoin: where are the day's levels, where did volume trade.",
     "Den Nasdaq neben Bitcoin verfolgen: wo liegen die Tageslevel, wo wurde gehandelt."),
    ("tim:order", "My order", "Meine Reihenfolge",
     "Bitcoin 30 min perp, the layers in a fixed order of reading: the day's levels with the fair-price area and untouched "
     "POCs (auction), the letter profile of the day (TPO), trading per price (volume profile), VWAP with its bands, then "
     "order flow: large market orders, buying minus selling per candle and summed up (CVD). Elliott wave has a layout of its "
     "own.",
     "Bitcoin 30 Min Perp, die Ebenen in fester Lese-Reihenfolge: Tageslevel mit dem Bereich des fairen Preises und "
     "unberührten POCs (Auktion), das Buchstaben-Profil des Tages (TPO), Handel je Preis (Volume Profile), VWAP mit Bändern, "
     "dann Orderflow: große Market Orders, Kauf minus Verkauf je Kerze und aufsummiert (CVD). Elliott Wave hat ein "
     "eigenes Layout.",
     "Reading the market top down, always in the same order.", "Den Markt von oben nach unten lesen, immer in derselben Reihenfolge."),
    ("tim:standard", "TIM standard", "TIM Standard",
     "Every standard layer at once.", "Alle Standard-Ebenen auf einmal.",
     "A large screen; too full on a phone.", "Großer Bildschirm; am Handy zu voll."),
)

TEXT = {
    "en": {
        "title": "Layout guide",
        "intro": "How to use the layouts of the TIM chart and what each one shows. In plain words.",
        "what_h": "What is a layout?",
        "what": ["A layout is a ready-made set of lines and displays for the chart. Instead of ticking many boxes yourself, "
                 "you pick a layout and get, with one click, everything that belongs to one question, for example "
                 "\"Who is buying right now, who is selling?\"."],
        "pick_h": "How to pick a layout",
        "pick": ["Open the <a href='/chart'>chart</a>.",
                 "Above the chart there is <b>Layout</b> with a drop-down list. Tap it and choose a layout.",
                 "Some layouts switch coin, timeframe or market by themselves (for example to Bitcoin, 15 minutes, perp). "
                 "That is on purpose, so the picture fits.",
                 "On your very first visit the chart starts with the layout <b>TIM overview</b>."],
        "market": "<b>Spot or perp:</b> spot is buying Bitcoin itself, perp are futures (trading with leverage). Some "
                  "displays look different on perp, because other people trade there.",
        "own_h": "Change and keep your own layout",
        "own": ["<b>Change single layers:</b> open \"Edit layout\" and switch ticks on or off. The list then says \"changed, not saved\".",
                "<b>Save your own layout:</b> \"Save as…\" and give it a name. It then shows under \"My layouts\". "
                "Rename and Delete work only for your own layouts.",
                "<b>Note:</b> your own layouts live only in this browser. Phone and computer have separate layouts, "
                "and clearing the browser data removes them.",
                "<b>Footprint button next to the layout:</b> switches how buying and selling inside a candle are drawn "
                "(numbers, bars or profile).",
                "<b>2 charts:</b> opens a second chart next to the first, with its own coin, timeframe and layout.",
                "<b>Untick all</b> empties the chart, <b>Reset lines</b> brings back the default."],
        "base_h": "What Reset lines brings back",
        "base_intro": "The layouts under \"By timeframe\" and \"By topic\" show only their own subject. \"Reset lines\" also brings these:",
        "base": ["<b>Important prices of the day, week and month</b>, for example high, low and the price with the most trading.",
                 "<b>Open trading prices</b> (naked POC): prices where a lot was traded before and that the price has not "
                 "reached again since. The price often comes back to them.",
                 "<b>Structure</b> (BOS / MSS): marks when the trend goes on or turns.",
                 "<b>Trend lines</b>."],
        "base_note": "The mixed layouts from before are no longer in the list. Every single layer is still under \"Edit layout\".",
        "table_h": "All layouts at a glance",
        "cols": ("Layout", "What you see", "Good for"),
        "know_h": "Good to know",
        "know": ["<b>No layout is a buy or sell signal.</b> The layouts show and explain.",
                 "The <b>legend</b> below the chart (tap to open) explains every colour and symbol.",
                 "<b>Controls:</b> mouse wheel = zoom, drag = move. Phone: two fingers = zoom, one finger = move. "
                 "\"Go to now\" jumps to the last candle, \"Show all\" shows the whole history.",
                 "<b>Tip to start:</b> TIM overview for the whole picture, then the view of your timeframe."
                 " The topic views go into detail."],
    },
    "de": {
        "title": "Layout-Anleitung",
        "intro": "Wie man die Layouts im TIM-Chart benutzt und was jedes zeigt. In einfachen Worten.",
        "what_h": "Was ist ein Layout?",
        "what": ["Ein Layout ist eine fertige Zusammenstellung von Linien und Anzeigen für den Chart. Statt viele einzelne "
                 "Haken zu setzen, wählst du ein Layout und bekommst mit einem Klick alles, was zu einer Frage gehört, "
                 "zum Beispiel \"Wer kauft gerade, wer verkauft?\".",
                 "Die Knöpfe im Chart sind englisch. Die englischen Namen stehen hier in Klammern."],
        "pick_h": "So wählst du ein Layout",
        "pick": ["Öffne den <a href='/chart'>Chart</a>.",
                 "Über dem Chart steht <b>Layout</b> mit einem Auswahlfeld. Antippen und ein Layout wählen.",
                 "Manche Layouts stellen selbst Münze, Zeitrahmen oder Markt um (zum Beispiel auf Bitcoin, 15 Minuten, "
                 "Perp). Das ist gewollt, damit das Bild passt.",
                 "Beim allerersten Besuch startet der Chart mit dem Layout <b>TIM Gesamtbild</b> (TIM overview)."],
        "market": "<b>Spot oder Perp:</b> Spot ist der normale Kauf von Bitcoin, Perp sind die Futures (Handel mit Hebel). "
                  "Manche Anzeigen sehen auf Perp anders aus, weil dort andere Leute handeln.",
        "own_h": "Selbst anpassen und speichern",
        "own": ["<b>Einzelne Ebenen ändern:</b> \"Layout bearbeiten\" (Edit layout) aufklappen und Haken an- oder ausmachen. "
                "Danach steht im Auswahlfeld \"geändert, nicht gespeichert\" (changed, not saved).",
                "<b>Eigenes Layout speichern:</b> \"Speichern unter…\" (Save as…) und einen Namen geben. Es erscheint dann "
                "unter \"Eigene Layouts\" (My layouts). Umbenennen und Löschen geht nur bei eigenen Layouts.",
                "<b>Achtung:</b> Eigene Layouts liegen nur in diesem Browser. Handy und Computer haben getrennte Layouts, "
                "und wer die Browserdaten löscht, verliert sie.",
                "<b>Footprint-Knopf neben dem Layout:</b> wechselt die Darstellung der Kauf- und Verkaufszahlen in der "
                "Kerze (Zahlen, Balken oder Profil).",
                "<b>2 Charts</b> (2 charts): öffnet einen zweiten Chart daneben, mit eigener Münze, eigenem Zeitrahmen und eigenem Layout.",
                "<b>Alles abwählen</b> (Untick all) macht den Chart leer, <b>Linien zurücksetzen</b> (Reset lines) holt die Grundeinstellung zurück."],
        "base_h": "Was Linien zurücksetzen zurückholt",
        "base_intro": "Die Layouts unter \"Nach Zeit\" und \"Nach Thema\" zeigen nur ihr eigenes Thema. \"Linien zurücksetzen\" holt zusätzlich diese:",
        "base": ["<b>Wichtige Preise von Tag, Woche und Monat</b>, zum Beispiel Hoch, Tief und der Preis mit dem meisten Handel.",
                 "<b>Offene Handelspreise</b> (naked POC): Preise, an denen früher sehr viel gehandelt wurde und die der "
                 "Kurs seitdem nicht mehr erreicht hat. Der Kurs läuft oft dorthin zurück.",
                 "<b>Struktur</b> (BOS / MSS): Markierungen, wenn der Trend weiterläuft oder kippt.",
                 "<b>Trendlinien</b>."],
        "base_note": "Die gemischten Layouts von früher stehen nicht mehr in der Liste. Jede einzelne Ebene gibt es weiter unter \"Layout bearbeiten\".",
        "table_h": "Alle Layouts auf einen Blick",
        "cols": ("Layout", "Was du siehst", "Gut für"),
        "know_h": "Wichtig zu wissen",
        "know": ["<b>Kein Layout ist ein Kauf- oder Verkaufssignal.</b> Die Layouts zeigen und erklären.",
                 "Die <b>Legende</b> unter dem Chart (aufklappen) erklärt jede Farbe und jedes Symbol.",
                 "<b>Bedienung:</b> Mausrad = zoomen, ziehen = verschieben. Am Handy: zwei Finger = zoomen, ein Finger = "
                 "verschieben. \"Zu jetzt\" (Go to now) springt zur letzten Kerze, \"Alles zeigen\" (Show all) zeigt den ganzen Verlauf.",
                 "<b>Tipp zum Start:</b> TIM Gesamtbild für den Überblick, danach die Ansicht deines Zeitrahmens. "
                 "Die Ansichten nach Thema gehen ins Detail."],
    },
}


# Made-up example for the volume profile section: (price, volume), highest price first.
VP_ROWS: tuple[tuple[int, int], ...] = ((110, 30), (109, 50), (108, 90), (107, 130), (106, 190), (105, 150), (104, 110),
                                        (103, 100), (102, 70), (101, 50), (100, 30))

VP_TEXT: dict[str, dict] = {
    "en": {
        "h": "Volume profile, POC and value area explained",
        "p": ["A candle shows how the price moved over time. A <b>volume profile</b> sorts the same trading by price: one "
              "bar per price, and the longer the bar, the more was traded there.",
              "<b>POC</b> (point of control) is the price with the most trading. The <b>value area</b> is the range around "
              "it that holds about 70 % of the trading. Its upper edge is called <b>VAH</b>, its lower edge <b>VAL</b>."],
        "svg": "Made-up volume profile for the prices 100 to 110: POC at 106, value area from 103 to 108",
        "cap": "Made-up example with 1000 units: yellow = POC, blue = value area, grey = outside.",
        "steps_h": "How TIM works out the value area",
        "steps": ["Start at the POC: 106 with 190 of 1000. The target is 70 %, so 700.",
                  "Look at the next price above and the next price below, and add the one with more trading. If both are "
                  "equal, TIM takes the upper one.",
                  "Here that adds 105, 107, 104, 103 and 108, one after the other. That makes 770, the target is reached.",
                  "The last bar always counts in full, so the share can end a little above 70 % (here 77 %)."],
        "note": "<b>Not a buy or sell signal.</b> It only shows where trading took place in the past. The 70 % are a "
                "convention, and other programs may put the edges a little differently."},
    "de": {
        "h": "Volume Profile, POC und Value Area einfach erklärt",
        "p": ["Eine Kerze zeigt, wie sich der Preis über die Zeit bewegt hat. Ein <b>Volume Profile</b> sortiert denselben "
              "Handel nach dem Preis: ein Balken je Preis, und je länger der Balken, desto mehr wurde dort gehandelt.",
              "<b>POC</b> (Point of Control) ist der Preis mit dem meisten Handel. Die <b>Value Area</b> ist der Bereich "
              "darum herum, in dem etwa 70 % des Handels lagen. Ihr oberer Rand heißt <b>VAH</b>, ihr unterer <b>VAL</b>."],
        "svg": "Erfundenes Volume Profile für die Preise 100 bis 110: POC bei 106, Value Area von 103 bis 108",
        "cap": "Erfundenes Beispiel mit 1000 Stück: gelb = POC, blau = Value Area, grau = außerhalb.",
        "steps_h": "So rechnet TIM die Value Area aus",
        "steps": ["Start beim POC: 106 mit 190 von 1000. Das Ziel sind 70 %, also 700.",
                  "Den nächsten Preis darüber und den nächsten darunter ansehen und den mit mehr Handel dazunehmen. Bei "
                  "Gleichstand nimmt TIM den oberen.",
                  "Hier kommen so nacheinander 105, 107, 104, 103 und 108 dazu. Das sind 770, das Ziel ist erreicht.",
                  "Der letzte Balken zählt immer ganz mit, deshalb kann der Anteil etwas über 70 % liegen (hier 77 %)."],
        "note": "<b>Kein Kauf- oder Verkaufssignal.</b> Es zeigt nur, wo in der Vergangenheit gehandelt wurde. Die 70 % sind "
                "eine Gewohnheit, andere Programme setzen die Ränder manchmal etwas anders."},
}


def value_area(rows: tuple[tuple[int, int], ...], share: float = 0.70) -> tuple[int, int, int, list[int]]:
    """(POC, VAH, VAL, prices in the order they were added) for rows sorted from high to low; same rule as the chart."""
    top = bottom = max(range(len(rows)), key=lambda i: rows[i][1])
    poc, inside, added = rows[top][0], rows[top][1], []
    while inside < share * sum(volume for _, volume in rows):
        above = rows[top - 1][1] if top > 0 else -1
        below = rows[bottom + 1][1] if bottom < len(rows) - 1 else -1
        if above >= below:
            top -= 1
            index = top
        else:
            bottom += 1
            index = bottom
        inside += rows[index][1]
        added.append(rows[index][0])
    return poc, rows[top][0], rows[bottom][0], added


def _profile_svg(title: str) -> str:
    poc, vah, val, _ = value_area(VP_ROWS)
    widest = max(volume for _, volume in VP_ROWS)
    parts = []
    for i, (price, volume) in enumerate(VP_ROWS):
        y = 6 + i * 24
        color = "#e0b23a" if price == poc else "#4c8dff" if val <= price <= vah else "#5d6878"
        tag = {poc: "POC", vah: "VAH", val: "VAL"}.get(price, "")
        parts.append(f"<text x='38' y='{y + 14}' text-anchor='end'>{price}</text>"
                     f"<rect x='46' y='{y}' width='{round(volume / widest * 220)}' height='18' rx='2' fill='{color}'/>"
                     + (f"<text x='{54 + round(volume / widest * 220)}' y='{y + 14}'>{tag}</text>" if tag else ""))
    return (f"<svg viewBox='0 0 320 {len(VP_ROWS) * 24 + 8}' role='img' aria-label='{_safe(title)}' "
            f"width='100%' height='280' fill='#c3cad6' font-size='13'>{''.join(parts)}</svg>")


def profile_section(lang: str) -> str:
    """Volume profile, POC and value area in plain words with a made-up example (Uzi 25.12.2026)."""
    t = VP_TEXT["de" if lang == "de" else "en"]
    return (f"<section class='cc-section' id='volume-profile'><h2>{t['h']}</h2>" + "".join(f"<p>{p}</p>" for p in t["p"])
            + f"{_profile_svg(t['svg'])}<p>{t['cap']}</p><p><b>{t['steps_h']}</b></p><ol>"
            + "".join(f"<li>{step}</li>" for step in t["steps"]) + f"</ol><p>{t['note']}</p></section>")


def guide_body(lang: str) -> str:
    """The page body (without the frame) in English or German; any other value gives English."""
    de = lang == "de"
    t = TEXT["de" if de else "en"]

    def tab(code: str, label: str, current: bool) -> str:
        return (f"<a class='pj-tab{' pj-tab--active' if current else ''}' href='/guide?lang={code}'"
                + (" aria-current='page'" if current else "") + f"><b>{label}</b></a>")

    def items(rows: list[str], tag: str = "ul") -> str:
        return f"<{tag}>" + "".join(f"<li>{row}</li>" for row in rows) + f"</{tag}>"

    switch = ("<nav class='pj-tabs pj-tabs--small' aria-label='Language'>"
              + tab("en", "English", not de) + tab("de", "Deutsch", de) + "</nav>")
    # One card per layout instead of a table: a table needs sideways scrolling on a phone.
    cards = ""
    see_label, good_label = t["cols"][1], t["cols"][2]
    for layout, name_en, name_de, see_en, see_de, good_en, good_de in LAYOUTS:
        if layout in HIDDEN:
            continue
        name = _safe(name_en)
        if de:
            name = _safe(name_de) + (f" ({_safe(name_en)})" if name_en.lower() != name_de.lower() else "")
        cards += (f"<div class='detail'><h3>{name}</h3><p><b>{_safe(see_label)}:</b> {_safe(see_de if de else see_en)}</p>"
                  f"<p><b>{_safe(good_label)}:</b> {_safe(good_de if de else good_en)}</p></div>")
    paragraphs = "".join(f"<p>{text}</p>" for text in t["what"])
    return (
        f"<div class='hero'><div><h1>{_safe(t['title'])}</h1><p>{_safe(t['intro'])}</p></div></div>"
        f"<section class='cc-section'>{switch}<h2>{t['what_h']}</h2>{paragraphs}</section>"
        f"<section class='cc-section'><h2>{t['pick_h']}</h2>{items(t['pick'], 'ol')}<p>{t['market']}</p></section>"
        f"<section class='cc-section'><h2>{t['own_h']}</h2>{items(t['own'])}</section>"
        f"<section class='cc-section'><h2>{t['base_h']}</h2><p>{t['base_intro']}</p>{items(t['base'])}<p>{t['base_note']}</p></section>"
        f"<section class='cc-section'><h2>{t['table_h']}</h2><div class='detail-grid'>{cards}</div></section>"
        + profile_section(lang) +
        f"<section class='cc-section'><h2>{t['know_h']}</h2>{items(t['know'])}</section>"
    )
