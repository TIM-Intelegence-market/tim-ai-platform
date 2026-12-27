# S62: Sagt das Gamma-Vorzeichen, ob BTC ruhig oder wild wird? (Entwurf)

Stand 27.12.2026, Version 0.3, **Entwurf, nicht eingefroren, zählt nichts**. Auftrag Uzi 26.12. 02:21 Ortszeit: „entwickele ebenfalls an
unserer Gamma Strategie weiter“. **Reine Beobachtung:** keine Papier-Trades, kein Echtgeld, kein Signal, keine Änderung an TIM.

## Warum diese Frage

- S60, S61 und die Januar-Zählung prüfen, ob der Kurs an Gamma-Marken dreht, also Richtung. Sie bleiben unverändert.
- Die Theorie sagt über Gamma zuerst etwas anderes: Bei negativem Vorzeichen müssten Händler Bewegungen hinterherhandeln, der Markt würde
  wilder. Bei positivem würden sie bremsen. Das betrifft die Schwankung, nicht die Richtung.
- Schwankung konnte TIM bisher belegbar vorhersagen (S1, S15), Richtung nicht. Die Prognose von S15 kennt Gamma nicht.

## Schon bekannt

- **November-Prüfung** (14 Tage, `of_optionen_gamma/LITERATUR_EVIDENZ.md`, T5): Vorzeichen zu 87 % negativ, es folgt der Rendite der letzten
  72 Stunden (r 0,41), 4-Stunden-Spanne ohne belastbaren Unterschied. Das spricht eher gegen H1.
- **S33, Regel V2** (Entwurf, nichts gerechnet): dieselbe Idee für 24 Stunden, aber ohne diese Kontrollen. Vorschlag: S62 **ersetzt V2** und
  bleibt in derselben Familie von acht Tests. Dafür müssen Regelkatalog und S33 beim Einfrieren angepasst werden.
- **`GAMMA_VORWAERTS_REGEL.md`**, Messgröße 2 („Bewegungstempo“): derselbe Vergleich ohne Kontrollen. Sie braucht beim Einfrieren eine neue
  Version, die diese Messgröße bis zum Ergebnis von S62 sperrt. Vorher klären, ob sie schon ausgewertet wurde.

## Eine Frage

**H1:** Ist BTC in den nächsten 4 Stunden stärker in Bewegung, als die bekannten Größen erwarten lassen, wenn das Gamma-Vorzeichen negativ
ist, verglichen mit positivem Vorzeichen?

## Daten (laufende TIM-Aufnahmen, nur gelesen)

- **Vorzeichen:** Feld `regime` in `gamma_levels.jsonl`, nur BTCUSDT und `schema` = `tim_gamma_levels/2`. Alles außer positiv und negativ ist
  **unbekannt** und wird nie geraten. Beim Einfrieren werden die Prüfsummen der sechs beteiligten Dateien notiert (`SOURCES` in `s62.py`). Ändert sich die
  Rechnung danach, endet die Zählung dort oder beginnt neu.
- **Kurs:** BTCUSDT-Perp von Binance, 5-Minuten-Kerzen für die Messung, daraus zusammengesetzte 4-Stunden-Kerzen für die Prognose.
- **Prognose h:** `vol_4h.forecast_variance` mit den festen S15-Werten, 4-Stunden-Reihe ab 08.12.2026 (Beginn der freien Vorwärtsdaten), mindestens
  180 Perioden vorher. Eine fehlende Periode geht mit ihrem Erwartungswert ein; liegt sie in den sieben Tagen vor dem Start, zählt der
  Fall nicht.
- **DVOL:** letzter Stand aus der Options-Aufnahme vor dem Start, höchstens 2 Stunden alt; Antworten, deren jüngste
  Kerze älter als 2 Stunden ist, zählen nicht.

## Ein Fall

- Feste Startzeiten 00, 04, 08, 12, 16 und 20 Uhr UTC, die Messfenster überlappen sich nicht.
- Es gilt die letzte Gamma-Zeile **vor** dem Start, höchstens 15 Minuten alt. Das meint den Empfang: Die Quelle kann dabei bis zu 20 Minuten
  älter sein, die offenen Kontrakte zusätzlich rund 8 Stunden.
- Es zählt nur, was beim Start bekannt war. Fehlt eine Eingangsgröße oder eine der 48 Fünf-Minuten-Kerzen, zählt der Fall nicht.
- Es zählen nur Starts **nach dem Einfrieren** (Version 1.0, Datum wird dort eingetragen).

## Messung

- **Zielgröße:** ln(gemessene Varianz / h). Gemessene Varianz = Summe der 48 quadrierten 5-Minuten-Renditen (Prozent, logarithmisch,
  erste Rendite Schluss gegen Eröffnung).
- **Hauptmessung:** Vorfaktor von „negativ“ in einer festen linearen Regression (kleinste Quadrate) mit diesen Kontrollen:
  - ln h, ln DVOL und ln der gemessenen Varianz der letzten 4 Stunden, 24 Stunden und 7 Tage, weil S15 je nach Marktphase falsch liegen kann;
  - Rendite der letzten 24 und 72 Stunden, je getrennt in Anstieg und Rückgang, weil das Vorzeichen dem Kurs folgt und Rückgänge oft
    wilder machen;
  - Startzeit (sechs) und Wochenende (Start am Samstag oder Sonntag UTC).
- **Was die Kontrollen wegnehmen:** Hält ein Unterschied tagelang an, steckt er auch in der Schwankung der letzten Tage und wird zum Teil von den
  Kontrollen erklärt. Gemessen wird nur, was darüber hinausgeht. Bei erfundenen Daten bleibt von 0,4 rund 0,25 übrig.
- **Unsicherheit:** Bootstrap mit ganzen Wochen (Montag 00:00 UTC, nur volle Wochen, 10.000 Ziehungen, Seed 62). Ziehungen, in denen ein Vorzeichen
  fehlt, zählen als Unterschied null. Weil S62 einer von acht Tests der Familie ist, gilt einseitig **0,625 %** (5 % / 8).
- **Der Wochen-Bootstrap ist hier zu großzügig** (siehe Trennschärfe). Geprüft wird deshalb t = Unterschied / Bootstrap-Streuung gegen
  eine feste Grenze. `s62.py power` bestimmt sie mit den echten Phasenlängen aus dem blinden Zähllauf: die strengste aus zwölf erfundenen Welten
  ohne Zusammenhang (Vorzeichen frei oder dem Kurs folgend, Gedächtnis der Schwankung 2, 10 oder 40 Tage, Phasen so lang wie gezählt oder doppelt
  so lang; wo das Vorzeichen dem Kurs folgt, dauern sie mindestens so lang), nie unter 2,50. Der Wert steht dann
  fest in Version 1.0.
- **Gegenprobe Verschiebung:** Vorzeichen-Reihe im Kreis um 7, 14, 21 … Tage verschoben, höchstens bis Gesamtlänge minus 7 Tage; Startzeit und
  Wochentag bleiben dadurch gleich. Der echte Wert muss größer sein als alle verschobenen. Das räumt die Störgrößen oben nicht aus.
- **Forschung, ohne Urteil:** 24 Stunden, Stärke des Gammas, Trennung nach Tages-Ampel, steigende gegen fallende letzte 24 Stunden, Verfallstage.

## Wann ausgewertet wird

- **Einmal, an einem festen Tag: 30.06.2027.** Vorher gibt das Programm nur Fallzahlen aus.
- **Kein Urteil**, wenn dann eine dieser Mindestzahlen fehlt: 20 volle Wochen, davon 8 mit mindestens je 5 Fällen beider Vorzeichen; 100 Fälle je Vorzeichen;
  6 Phasen je Vorzeichen (eine Phase hat mindestens 6 bekannte Fälle gleichen Vorzeichens; Lücken und kürzere Gegenphasen teilen sie nicht); höchstens
  20 % unbekannte oder fehlende Fälle. Für 20 volle Wochen muss die Zählung spätestens am 08.02.2027 beginnen.
- **Belegt**, wenn der Unterschied mindestens 0,20 beträgt nach Abzug der Kontrollen (rund 10 % mehr Schwankung), die Grenze einhält und die Verschiebung besteht. Sonst
  **nicht belegt**, was nicht „widerlegt“ heißt.
- „Belegt“ heißt nur: Bei negativem Vorzeichen war BTC wilder als erwartet. Ob Gamma eine Prognose oder die Tages-Ampel verbessert, braucht eine
  eigene Studie. Es ist keine Richtung, keine Handelsregel und keine Freigabe.

## Trennschärfe (nur erfundene Daten, 26.12.2026)

180 Tage, Streuung 0,7, vereinfacht ohne Kontrollen, 600 Läufe je Zeile. „Seltenes Vorzeichen“ ist der Anteil der Minderheit, „Phase“ deren mittlere Dauer,
„träge“ der Anteil der Streuung, der über Tage anhält. Erkannt = Anteil der Läufe, die einen echten Unterschied bei 0,625 % finden würden, wenn die
Grenze stimmt.

| Seltenes Vorzeichen | Phase | träge | Fehlalarm des Bootstraps statt 0,625 % | erkannt bei 0,2 | bei 0,3 | bei 0,4 |
|---|---|---|---|---|---|---|
| 35 % | 2 Tage | 5 % | 1,2 % | 89 % | 100 % | 100 % |
| 35 % | 7 Tage | 20 % | 2,8 % | 24 % | 58 % | 86 % |
| 13 % | 2 Tage | 5 % | 1,5 % | 50 % | 89 % | 99 % |
| 13 % | 7 Tage | 20 % | 7,7 % | 8 % | 21 % | 40 % |

Bei seltenen, langen Phasen bringt die Studie also fast nichts. Kontrollen, die mit dem Vorzeichen zusammenhängen, senken die Werte weiter. Zusätzlich
verlangt das Urteil mindestens 0,20 gemessen; ein wahrer Unterschied von 0,20 besteht deshalb fast nie, weil die
Kontrollen einen Teil davon wegnehmen.

**Mit dem fertigen Programm** (27.12.2026, `power`, mit allen Kontrollen, 22 Wochen, 5 % Ausfall, 400 Datensätze je Welt, also nur grob; vor dem
Einfrieren mindestens 1.000). Phasenlängen in Startzeiten zu 4 Stunden, frei gewählt. Erkannt: schwächste bis stärkste der sechs Welten.

| Phasen positiv / negativ | Grenze für t | Fehlalarm höchstens | kein Urteil | erkannt bei 0,2 | bei 0,3 | bei 0,4 |
|---|---|---|---|---|---|---|
| 6, 18 / 12, 24 | 3,2 | 0,3 % | 0 % | 4–29 % | 16–90 % | 42–100 % |
| 6, 18, 42 / 12, 42, 84 | 3,2 | 0,5 % | 0–1 % | 2–18 % | 10–54 % | 28–85 % |
| 4, 8, 12 / 40, 80, 120 | 3,4 | 0,5 % | 17–93 % | 0–7 % | 1–34 % | 0–49 % |

In keinem der drei Beispiele erreicht die schwächste Welt die verlangten 60 %. **Nach heutigem Stand wird S62 so wahrscheinlich nicht begonnen.**
Entscheidend sind die echten Phasenlängen im Januar. Die Abbruchregel wird dafür nicht gelockert; ein späterer Auswertungstag wäre eine neue Version.

## Vor dem Einfrieren

1. **Blinder Zähllauf** über mindestens 3 bis 4 Wochen V2-Aufnahme (Beginn 24.12.2026), also frühestens **Mitte bis Ende Januar**: Anteil positiv, negativ, unbekannt, Zahl und
   Länge der Phasen. Nur das Vorzeichen, ohne Kurse danach.
2. **Abbruch vor dem Start:** Zeigt die Trennschärfe mit diesen echten Phasenlängen weniger als 60 % für einen Unterschied von 0,4 (schwächste der
   sechs Welten mit gezählten Längen), wird S62 nicht begonnen.
3. Prüfen, ob DVOL lückenlos aufgenommen wird. Sonst entfällt diese Kontrolle vor dem Einfrieren und steht als Grenze im Text.
4. Grenze mit `power` festlegen und mit Startdatum und Prüfsummen in `s62.py` eintragen; unabhängige Prüfung; S33, Regelkatalog, Vorwärtsregel und Logbuch anpassen.
5. Uzis Wort zum Einfrieren.

## Grenzen

- Wer auf welcher Seite der Optionen steht, ist eine Annahme. Unter der Annahme, dass Händler alle Optionen verkauft haben, gibt es kein wechselndes Vorzeichen (T6).
- Offene Kontrakte sind rund 8 Stunden alt, und Deribit ist nur ein Teil des Marktes.
- Wenige lange Phasen können zufällig mit wilden Wochen zusammenfallen. Die Gegenproben mindern das, sie beseitigen es nicht.
- Kein Blick in Kurse nach Gamma-Zeilen vor dem Einfrieren. Daten von 2025 werden nicht gebraucht.

## Prüfung

Version 0.1 wurde am 26.12.2026 unabhängig geprüft (nur gelesen): NACHBESSERN, 12 Befunde, eingearbeitet in 0.2. Version 0.3 und das Programm `s62.py`
wurden am 27.12.2026 unabhängig geprüft (nur gelesen): im Messteil kein Rechenfehler und kein Blick in die Zukunft, in der Grenzrechnung
NACHBESSERN. Alle Befunde dazu sind behoben. Eine zweite Prüfung am selben Tag fand sechs kleinere bis mittlere Punkte (Zählung der Phasen, Mindestlänge des
Zähllaufs, Prüfung auf Perp-Dateien, Streuung, Text), ebenfalls behoben und mit Tests belegt, danach nicht noch einmal geprüft. Die angenommene Streuung
von 0,7 ist nicht an echten Daten belegt. „Einmal auswerten“ ist eine Absprache, das Programm schützt nur die Ausgabedatei.
