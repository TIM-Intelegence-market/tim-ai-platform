# S58: Fibonacci-Rücksetzer nach großen Schwüngen (Vorab-Regeln)

Stand 24.12.2026, Version 1.0, **eingefroren** vor dem ersten Ergebnislauf. Anlass: Uzi 24.12., Fibonacci werde in TIM „nicht richtig“ genutzt, und sein Wort
„fibonacci“ (17:16 Ortszeit) für diesen Test auf 2020–2024. Rückblick, keine Papier-Trades, kein Echtgeld, nichts live.
Ab 2025 wird keine Datei geöffnet (`HOLDOUT_LOCK.json`).

## Frage

Bringt ein Einstieg am Fibonacci-Rücksetzer 0,618 oder 0,786 eines großen Schwungs nach Kosten etwas, und ist er besser als
derselbe Einstieg an beliebigen Marken daneben? In TIM nie als Regel getestet (Register EXT-SG-001 „ungeprüft“). Vorwissen
skeptisch: an drei Aktienindizes prallten Kurse an Fibonacci-Marken nicht öfter ab als anderswo
(https://www.sciencedirect.com/science/article/abs/pii/S0957417421012495).

## Daten

Binance USDⓈ-M BTCUSDT, ETHUSDT, SOLUSDT (SOL ab September 2020): Kerzen 4h und 1d für die Schwünge, 1h für Einstieg und
Ausstieg, historische Funding-Raten. **Training 2020–2022, Prüfung 2023–2024** (Protokoll 3.2). Die Prüfung öffnet nur nach
bestandenem Training, einmal. Dieselben Jahre wurden in vielen früheren Studien benutzt; Bestehen heißt deshalb nur „Kandidat“.
Eigene Familie außerhalb des Registers.

## Regel

- **Schwung:** Eine Wende gilt, wenn der Kurs 3 ATR(14) vom Extrem zurückläuft (ATR ohne die laufende Kerze), bekannt ab
  Schluss dieser Kerze. Macht eine Kerze zugleich ein neues Extrem, gilt die Wende frühestens mit der nächsten. Bis zur
  Bestätigung muss der Schwung weniger als halb zurückgelaufen sein, damit alle Marken noch vor dem Kurs liegen. Daraus
  folgt von selbst eine Mindestgröße von gut 6 ATR.
- **Einstieg:** Limit an der Marke in Richtung des Schwungs (Long nach Aufwärts-, Short nach Abwärtsschwung), ein Trade je
  Schwung. Abweichung von Protokoll 4.1: Trades desselben Coins aus verschiedenen Schwüngen dürfen sich überlappen,
  weil hier die Marke gemessen wird und kein Konto. Wird zuerst das Schwungende wieder erreicht, verfällt der Auftrag.
- **Stop** am Start des Schwungs, **Ziel** am Ende des Schwungs.
- Stop und Ziel in derselben Stunde zählen als Stop. Das Ziel in der Einstiegsstunde zählt nicht.
- **Kosten** Protokoll 4.4 als Taker: 0,16 % hin und zurück, 0,18 % bei Stop, plus tatsächliches Funding. Stress: doppelte
  Gebühr und Schlupf, Funding nie als Gewinn.
- Trades und Aufträge, die am Ende des Abschnitts noch offen sind, zählen nicht (Abschnittsregel 3.2).
- Fehlt mehr als 1 % der Stunden oder Funding-Zeitpunkte, bricht der Lauf ab.

**Vier Tests:** 0,618 und 0,786, je auf 4h und 1d.
**Vergleich:** dieselben Schwünge mit derselben Regel an den Marken 0,066 davor und dahinter (0,552 und 0,684; 0,720 und
0,852), brutto in R, nicht erreichte Marken zählen 0. Bei reinem Zufall ohne Trend liegt jede Marke
brutto nahe 0 R (an künstlichen Zufallskursen geprüft).

## Bestehen (vorab)

1. **Zähllauf, ergebnisblind:** je Test mindestens 40 Trades im Training, sonst **kein Urteil**.
   Gezählt am 24.12.2026 ohne Ergebnis: 4h 116 (0,618) und 92 (0,786) aus 264 Schwüngen, 1d 15 und 12 aus 42.
   Damit sind nur die beiden 4h-Tests prüfbar; Holm rechnet trotzdem mit vier.
2. **Training:** mittleres Netto über 0 R, Monats-Bootstrap (alle Coins gemeinsam, 10.000 Ziehungen, Seed 58, einseitig) mit
   Holm über alle vier Tests (5 %, zu kleine Tests zählen als nicht bestanden), und brutto besser als die Vergleichsmarken. Der p-Wert des Vergleichs wird berichtet;
   ist er über 5 %, heißt das Ergebnis höchstens „Rücksetzer-Vorteil“, nicht „Fibonacci-Vorteil“. Grenze: Trades auf 1d
   können über Monate laufen, ihr p-Wert ist deshalb eher zu günstig.
3. **2023–2024:** nur bestandene Tests, mindestens 20 Trades, Netto über 0 R und besser als die Vergleichsmarken.

Durchgefallen heißt verworfen. Keine anderen Marken, Schwunggrößen, Stops oder Ziele auf denselben Jahren.
