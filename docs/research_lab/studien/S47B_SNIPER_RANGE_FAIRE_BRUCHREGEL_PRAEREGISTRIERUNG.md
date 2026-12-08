# S47b – Sniper-Einstiege mit fairer Bruchregel (Präregistrierung 1.0)

Uzi hat am 07.12.2026 auf der Karte „nochmal“ gewählt. Diese Präregistrierung wurde eingefroren, bevor ein Ergebnis von
S47b vorlag. Der Code ist `src/research_lab/studies/s47.py` mit `--variante b`.

## Einzige Änderung gegenüber S47 1.0

In S47 schaltete jeder Bruch der Range den Range-Modus für 24 h ab. Ein Bruch heißt: zwei 15-m-Schlüsse in Folge
jenseits der Randzone, mit Delta in Bruchrichtung. So war die Range nur 2,5 % der Zeit aktiv, und der Plan wurde kaum
getestet.

**S47b:** Nach einem Bruch bleibt der Range-Modus aus, bis ein 15-m-Schluss wieder innerhalb der aktuellen Value Area
liegt (VAL ≤ Schluss ≤ VAH). Die Range gilt dann schon ab der 5-m-Kerze dieses Schlusses wieder.

Alles andere ist wörtlich S47 1.0: Daten, Range, Setups A, B, C, Basis, Ausführung, Kosten und Hürden.

## Mehrfachtest und Vorbelastung

- Die Trainingsjahre 2020–2022 sind durch S47 schon gesehen. Holm rechnet deshalb über **6 Versuche** (3 Setups S47 +
  3 Setups S47b), nicht über 3.
- Die Bruchregel wurde nach dem S47-Ergebnis geändert, weil sie die Idee fast nie aktiv ließ. An den Hürden wurde nichts
  geändert, und es wurde kein Setup-Schwellwert nach Ergebnis angepasst.
- 2023–2024 wird nur für Setups geöffnet, die das Training bestehen. 2025 bleibt zu.

## Danach

Uzi hat am 07.12. geschrieben: „danach live test mit aktiver verbesserung“. Unabhängig vom Ergebnis folgt ein
Vorwärts-Papierlauf auf Live-Daten. Dort kommen auch Orderbuch, Nachlegen und echte Warteschlange dazu. Die
Hauptregel ist eingefroren und zählt. Verbesserungen laufen als vorab festgelegte Schattenvarianten daneben, wie bei R3.
Übernommen wird eine Variante nur mit neuer Zählung. Echtgeld bleibt gesperrt.

Lauf:
```
python -m src.research_lab.studies.s47 train --variante b --daten … --funding … --out s47b_train.json
python -m src.research_lab.studies.s47 valid --variante b --daten … --funding … --train-result s47b_train.json --out s47b_valid.json
```

## Ergebnis Training 2020–2022 (07.12.2026, Code 5ce8bc3, PS5; nach dem Einfrieren angehängt)

**Kein Setup bestanden, 2023–24 nicht geöffnet.** Range aktiv 61 % der Zeit, vorher in S47 waren es 2,5 %.

| Setup | n | Netto R | Brutto R | Kosten R | PF | Vorteil vs. Basis | Holm (6) | Maker n / netto |
|---|---|---|---|---|---|---|---|---|
| Basis | 5371 | −0,81 | +0,01 | 0,82 | 0,39 | – | – | 197 / −0,72 |
| A Sweep + Reclaim | 783 | −0,24 | +0,13 | 0,37 | 0,67 | +0,57 | 0,0006 | 181 / −0,09 |
| B Absorption | 41 | −0,31 | +0,21 | 0,52 | 0,62 | +0,50 | 0,32 | 2 / – |
| C Divergenz + Stack | 272 | −0,33 | −0,04 | 0,29 | 0,47 | +0,48 | 0,003 | 81 / −0,24 |

- **Befund:** A und C schlagen die Basis deutlich, nach Holm über 6 Versuche. Die Orderflow-Bestätigung trennt also
  bessere von schlechteren Rand-Einstiegen.
- A hat vor Kosten einen kleinen Vorsprung (+0,13 R). Nach Bitunix-Taker-Kosten ist kein Setup im Plus, und kein Jahr
  ist positiv, außer B 2021 mit n = 12.
- Median-MAE: A 0,90 R, C 0,66 R. Die Einstiege laufen also erst deutlich gegen die Position.
- Maker-Einstieg (A): nur 23 % gefüllt, netto −0,09 R. Weniger Kosten helfen, reichen aber nicht.

Folge: S47b ist als Rückblick beendet. Wie Uzi am 07.12. wollte, geht es als Vorwärts-Papierlauf weiter.
