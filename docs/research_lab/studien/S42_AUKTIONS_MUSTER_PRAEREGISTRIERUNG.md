# S42 – Auktions-Muster als Handelsregel nach Kosten (Präregistrierung 1.0)

Auftrag Uzi (04.12.2026, "go auktion"): Nicht den Kurs vorhersagen, sondern lesen, was Orderflow und Orderbuch sagen, und
bestimmte Auktions-Situationen mit klarem Einstieg, Stop und Ausstieg mitnehmen. Nicht jede einzelne Order: aggregierte
Daten reichen, jede Menge wird **relativ zum zuletzt üblichen Volumen** gemessen, nie mit festen Schwellen.

**Eingefroren 04.12.2026 (Uzis "go auktion"; Einfrieren ohne weiteres Wort vereinbart). Stand beim Einfrieren: kein Ergebnis gesehen, kein R gerechnet, keine Fallzahl gezählt.** Vorab unabhängig geprüft (studien-pruefer): Einstieg nach Datenlücke, Stop-Lücke, Maker-Ziel, Stresstest doppelte Kosten, Zähllauf ohne 2024 eingearbeitet. Ab dem Einfrieren ändert sich nichts an Regeln,
Parametern, Kosten oder Messlatten. Jede Änderung nach einem Blick auf Zahlen ist eine neue Studie (eigene Nummer).

## 1. Frage und Abgrenzung

Bringen drei Auktions-Muster aus dem Kursmaterial (Axia Footprint Course: Strategy 01 Absorption and Auctioning,
Strategy 03 Failed Break of Support/Resistance, Strategy 05 Exhaustion High and Low / Strategy 07 Key Auction Reversals)
auf BTCUSDT-Perp als **feste Handelsregel** nach realistischen Bitunix-Kosten einen Vorteil?

Die Kurs-Videos sind stumm (Abschrift nur "Thank you"); Einstieg, Stop und Ziel sind dort kaum belegt. Die Regeln unten
sind deshalb eine vorab gesetzte Lesart der Bilder und Titel, keine Wiedergabe gesprochener Regeln.

Vorgänger, auf denen S42 aufbaut und die nicht doppelt gerechnet werden:

| Studie | Nähe zu S42 | Befund |
|---|---|---|
| S35a | Level-Abpraller/-Ausbruch mit Minuten-Delta | brutto −0,06…+0,06 R, netto −0,25…−0,41 R |
| S36 | SFP (≈ Fehlausbruch) | brutto +0,10 R, Kosten 0,15 R, netto negativ |
| S37 | Absorption (1,5× Volumen, kleine Spanne) an VAL/VAH | n 1–5, keine Aussage |
| S31/S31b | Bootcamp-Regeln B1–B8, M1–M7 | alle n < 100 |
| E5 (Konsolidierung) | enge Stops → Kosten fressen jeden Brutto-Vorteil | negativ |

**Was S42 anders macht (und nur das wird geprüft):** (a) echtes Volumen je Preisstufe (Footprint aus Perp-aggTrades,
Stufe 0,02 % des Preises) statt Minuten-Delta; (b) relatives Volumen je Tageszeit (Median derselben halben Stunde der
letzten 20 Tage); (c) 30-Minuten-Kerzen und Mindest-Stop 0,6 % (Kosten höchstens rund 0,2 R); (d) Ziel an der nächsten
Zone statt fester Mehrfach-R.

Nicht-Ziele: kein Live-Handel, kein Echtgeld, kein Eingriff in laufende Dienste, keine Suche über Parametervarianten.

## 2. Zeiträume

- Training 2020-01-01 bis 2023-12-31, Validierung 2024-01-01 bis 2024-12-31 (einmal, nur für im Training bestandene Muster).
- Holdout ab 2025-01-01 wird nicht gelesen (Sperre im Lader und in `Market`).
- Markt: nur BTCUSDT (Uzis Handelsmarkt). Reicht die Fallzahl nicht, wird **nicht** nachträglich um ETH/SOL erweitert.

## 3. Daten

- Binance USD-M BTCUSDT aggTrades, Tagesarchive von data.binance.vision, geprüft gegen die offizielle `.CHECKSUM`
  (`src/research_lab/studies/s42_daten.py`). Je Tag: Minutenkerzen und 30-Minuten-Kerzen mit aggressivem Kauf-/Verkaufs-
  volumen je Preisstufe (Stufe = 0,02 % des ersten Tagespreises). Rohdateien werden nicht aufbewahrt.
- Funding: Binance USD-M Monats-fundingRate (S40-Lader), tatsächliche Raten je Trade.
- Fehlende Tage werden im Ergebnis gelistet; an solchen Tagen gibt es keine Signale (keine Auffüllung).
- Bitunix-Daten gibt es rückwirkend nicht; Binance-Perp dient als Ersatz für die Preis- und Flussdaten.

## 4. Regeln (alle Zahlen fest)

Gemeinsam: Kerzen 30 m (UTC). ATR = Mittel der wahren Spanne der letzten 14 Kerzen bis einschließlich der Signalkerze.
Relatives Volumen RV = Volumen der Kerze / Median des Volumens derselben halben Stunde der letzten 20 Tage (mindestens
10 Werte, sonst kein Signal). Delta-Anteil DS = (Kauf − Verkauf) / (Kauf + Verkauf) der Kerze.

**Zonen** (vor Tagesbeginn bekannt): Vortages-Hoch (PDH), Vortages-Tief (PDL), Vortages-VAH/VAL (70-%-Wertbereich aus dem
Footprint des Vortags), Vorwochen-Hoch/-Tief (ISO-Woche). Vortages-POC dient nur als Ziel. Berührung mit Toleranz
0,1 × ATR.

**M1 Absorption an der Zone** (Long; Short gespiegelt): Kerze öffnet über der Zone Z und erreicht sie (Tief ≤ Z + Toleranz),
RV ≥ 2,0, DS ≤ −0,15 (aggressive Verkäufer), Schluss ≥ Z, Tief nicht tiefer als Z − 0,5 ATR, und die Preisstufe mit dem
meisten Volumen liegt im unteren Drittel der Kerze (Volumen am Tief wird aufgefangen). Einstieg: Markt zur Eröffnung der
nächsten Kerze (fehlt deren erste Minute oder öffnet sie jenseits des Stops, entfällt der Trade). Stop: Kerzentief − 0,1 ATR.

**M2 Fehlausbruch** (Long nach falschem Bruch nach unten; Short gespiegelt): Ausbruchskerze öffnet ≥ Z und schließt
< Z − Toleranz, RV ≥ 1,5, DS ≤ −0,10. Innerhalb der nächsten 2 Kerzen schließt eine Kerze wieder ≥ Z. Einstieg: Markt zur
Eröffnung der Kerze danach. Stop: tiefstes Tief von Ausbruchs- bis Rückkehrkerze − 0,1 ATR.

**M3 Erschöpfung am Extrem** (Short am Hoch; Long am Tief gespiegelt): Hoch der Kerze liegt mindestens 3 ATR über dem
tiefsten Tief der 16 Kerzen davor und der Signalkerze, ist neues Tageshoch (mindestens 4 Kerzen des Tages davor), die oberste Preisstufe hat
höchstens 25 % des mittleren Stufenvolumens der Kerze (dünnes Extrem), DS ≤ 0, und die Kerze berührt eine Zone (Hoch
höchstens 0,5 ATR von Z entfernt oder Z innerhalb Eröffnung…Hoch). Einstieg: Stop-Order eine Stufe unter dem Kerzentief,
gültig für die nächsten 2 Kerzen. Stop: Kerzenhoch + 0,1 ATR.

**Für alle:** Stop mindestens 0,6 % vom Einstieg (sonst auf 0,6 % geweitet). Ziel: nächste Zone (inkl. Vortages-POC) in
Handelsrichtung mit mindestens 1 R Abstand, höchstens 2 R; gibt es keine, 2 R. Zeitausstieg nach 24 h zum Minutenschluss.
Ausstieg auf Minutenkerzen; berühren Stop und Ziel dieselbe Minute, zählt der Stop; öffnet eine Minute jenseits
des Stops, wird zum Eröffnungskurs ausgestoppt; das Ziel (Maker) gilt nur, wenn der Preis es durchhandelt (nicht bloß berührt); bei M3 zählt der Stop auch in der
Füll-Minute. Je Muster höchstens eine offene Position; Signale während einer offenen Position entfallen.

## 5. Kosten (Bitunix-Futures, wie S34–S36)

Einstieg Markt: Taker 0,06 % + 0,03 % Rutschen; Einstieg Stop-Order: Taker + 0,05 %. Ziel: Maker 0,02 %. Stop: Taker +
0,05 %. Zeitausstieg: Taker + 0,03 %. Dazu tatsächliches Funding. Netto-R = Brutto-R − Kosten in R − Funding in R.
Cross-Margin und Hebel ändern das Ergebnis in R nicht; der Stop liegt am Level.

## 6. Messlatten (vorab)

Erst Zähllauf (`count`): nur Fallzahlen je Muster und Jahr im Training, kein R; 2024 wird dabei nicht gelesen. Muster mit weniger als 100 Trades im Training sind
"nicht prüfbar" und werden nicht weiter gerechnet.

Training besteht, wenn gleichzeitig: n ≥ 100, mittleres Netto-R > +0,15, untere Grenze des einseitigen 90-%-Bootstrap
(Blöcke = ISO-Wochen, 10 000 Ziehungen) > 0, Zufallskontrolle Holm-adjustiert (m = 3) p ≤ 0,01, und das Mittel bleibt
> 0, wenn ein beliebiges Jahr weggelassen wird, und das mittlere Netto-R bleibt mit doppelten Kosten > 0 (Stresstest).

Zufallskontrolle: gleiche Zahl, Richtung, Stop- und Zielabstand; Einstieg zum Schluss einer zufälligen 30-m-Kerze im
Zeitraum; Ausstieg auf 30-m-Kerzen (Stop zuerst, 48 Kerzen); die echten Trades werden für diesen Vergleich mit derselben
30-m-Methode nachgerechnet; 1000 Ziehungen, Seed 42.

Validierung 2024 (einmal, nur bestandene Muster): n ≥ 30, Netto-R > +0,15, Bootstrap-Untergrenze > 0, mit doppelten Kosten > 0.
Die Validierung schreibt den SHA-256 der Trainings-Ergebnisdatei mit.

Mehrfachtest: Holm gilt innerhalb von S42 (m = 3). Dieselbe Ideenfamilie wurde schon in S35a, S36, S37 geprüft; ein
Bestehen hier ist deshalb nur ein Hinweis, der vorwärts (Papier) bestätigt werden muss, kein Beleg.

Nur ein Muster, das Training und Validierung besteht, darf als Papier-/Schattenregel vorwärts laufen. Echtgeld bleibt gesperrt.

## 7. Orderbuch (Teil B, nur beschreibend)

Binance `bookDepth` (grobe Tiefe in Prozent-Stufen) gibt es erst ab 2023. Für M1 wird beschreibend berichtet, ob eine
Wand hinter der Zone (Tiefe bis 1 % auf der Zonenseite ≥ 1,5× ihr Median der letzten 7 Tage) mit besserem Netto-R einhergeht
(2023 / 2024 getrennt). Dafür entsteht nach dem Training ein eigenes, kleines Skript; es ändert nichts an Teil A. Das ist **keine** Hypothese mit Bestehen/Durchfallen und zählt nicht zu Holm.
Feinere Orderbuch-Historie gibt es nicht kostenlos (nur Probetage, z. B. Tardis erster Tag je Monat); sie wird nicht
gekauft. Feine Orderbuch-Merkmale laufen nur vorwärts als Schatten über den eigenen Recorder.

## 8. Ablauf und Nachweise

1. Daten laden (PS5): `python -m src.research_lab.studies.s42_daten laden --ziel ~/tim-research/data/s42 --jobs 6`
2. Zähllauf: `python -m src.research_lab.studies.s42 count --daten … --funding … --out s42_count.json`
3. Training: `… s42 train …`; Validierung nur bei bestandenem Training: `… s42 valid --train-result …`
4. Bericht `S42_BERICHT.md` mit allen Läufen (auch fehlgeschlagenen), Datensatz-Hashes und Code-Stand.

Register: wie S34–S41 kein Eintrag in `REGISTER.jsonl` (dessen Hash-Kette braucht Datensatz-Hash und Gate-Bericht aus dem Zähllauf); Nachweis des Einfrierens ist der Git-Commit dieser Datei. Der Bericht nennt Datensatz-Hash und Code-Stand.

Tests: `tests/test_research_lab_s42.py` (Lader, Holdout-Sperre, Wertbereich, Stop/Ziel, M1-Erkennung).
