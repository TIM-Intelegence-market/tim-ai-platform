# S59 Bericht: Schwankung verkaufen, nicht bestanden

Stand 24.12.2026. Regeln: `S59_SCHWANKUNG_PREIS_PRAEREGISTRIERUNG.md`, Version 1.0, eingefroren (17:50 Ortszeit) vor dem einen
Trainingslauf 2020–2022. Code: `src/research_lab/studies/s59.py` (sha256 ca76c815…).

## Urteil

**H1 und H2 verworfen.** 2023–2024 wurde nach Regel nicht geöffnet, 2025 bleibt gesperrt.

| Ergebnis je Tag, % des Nennwerts in BTC | H1 jeden Tag | H2 nur teure Tage | übrige Tage |
|---|---|---|---|
| Tage | 1.044 | 288 | 340 |
| Brutto (Geld-Brief-Spanne schon bezahlt) | +0,05 | +0,04 | +0,17 |
| Netto | −0,02 | −0,04 | +0,09 |
| Netto Stress | −0,18 | −0,19 | −0,06 |
| Tage im Plus | 62 % | 63 % | 63 % |
| Schlechtester Tag | −38,8 | −17,7 | −9,6 |
| Größter Rückgang (Summe) | −84 | −50 | −36 |
| p Netto > 0 | 0,60 | 0,58 | nicht getestet |

H1 je Jahr netto: 2020 −0,18, 2021 +0,12, 2022 −0,01. H2 minus übrige Tage: −0,13 (p 0,73), also das falsche Vorzeichen.

## Einordnung

- Optionen mit einem Tag Laufzeit waren etwa fair bepreist. Der kleine Rest vor Gebühren reicht nicht. Auch ganz ohne die
  Liefergebühr von 0,015 % bliebe H1 im Mittel unter null.
- 62 % Gewinntage täuschen: Ein einzelner Tag kostete 39 % des Nennwerts.
- TIMs Prognose erkannte die günstigen Tage nicht.
- **Nur beschreibend:** Die Prognose trennt die **Stärke** gut: An Tagen mit hoher Prognose bewegte sich der Kurs im Mittel 3,1 %,
  sonst 2,2 %. Die **Richtung** ist nicht belegt: 53 % gegen 47 % steigende Tage, ein Unterschied im Zufallsbereich.
- Die übrigen Tage und die Variante mit der einfachen 14-Tage-Schwankung (+0,17 an teuren Tagen) sehen besser aus. Das ist
  nachträglich abgelesen, war kein Test und ist kein Kandidat.

Keine anderen Uhrzeiten, Laufzeiten, Strikes oder Schwellen auf denselben Jahren.
