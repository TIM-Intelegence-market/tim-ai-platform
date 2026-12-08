# S49: Früher Einstieg bei Erschöpfung am Zonenrand (Vorab-Regeln)

Stand 08.12.2026, Uzi: "TIM muss bessere Entrys finden" und "der heutige Short-Call war gut, aber ich hab ihn
früher gesehen". Diese Regeln stehen fest, bevor ein Ergebnis gelesen wurde (Commit dieser Datei vor dem ersten
Lauf). Status: **Papier-Schatten + Rückblick**, keine Änderung am Zonen-Urteil, kein Echtgeld.

## Frage

Das Zonen-Urteil steigt erst ein, wenn der Kurs die Zone verlassen hat (spät). "Einfach früher rein" ist widerlegt
(346 Besuche seit 12.11.: früh am Zonenrand −134 R, spät −37 R). Gefragt ist **früher, wenn es einen Beleg gibt**:
Bringt ein Einstieg noch in der Zone, sobald die drückende Seite erschöpft ist, nach Kosten mehr als der späte
Einstieg?

Referenzfall (nur zur Einordnung, nicht zum Einstellen): Short 08.12., Zone 48.058–48.496, Hoch 13:18 Ortszeit bei
48.147, große Käufe versiegt (6 BTC statt 238 BTC beim Ausbruch), Delta kippt 13:20, TIM-Einstieg erst 13:31 bei
47.808.

## Regel `zonen-frueh/1`

Geprüft wird nur während eines offenen Zonenbesuchs der Level-Übersicht (`tim_level_watch`), dessen
Herkunftsseite bekannt ist. Von unten = Käufer drücken = Kandidat SHORT; von oben = Verkäufer drücken = LONG.

Prüfpunkte: jede volle 5-Minuten-Grenze `t` nach Besuchsbeginn. Entschieden wird bei `t + 3 Minuten`
(Footprint-Eimer bis `t` sind dann vollständig gelesen; die Laufzeit liest alle 2 Minuten). Alle drei Bedingungen:

1. **Druck da** (wie `gescheitert` im Zonen-Urteil): große Orders (Taker ≥ 100.000 USD, gleiche Quelle wie die
   Chart-Kreise) der drückenden Seite im Zonenpreis seit Besuchsbeginn bis `t` > 0 und mindestens doppelt so viel
   wie die der Gegenseite.
2. **Erschöpfung** (`signal-kontext/1` Punkt 6, unverändert übernommen, am 08.12. vor jeder Auswertung festgelegt):
   große Orders der drückenden Seite in den 15 Minuten vor `t` höchstens halb so viel wie in den 15 Minuten davor
   (davor > 0), **und** das Footprint-Delta der 15 Minuten vor `t` steht gegen die drückende Seite (Abdeckung
   mindestens 80 % der 5-Minuten-Eimer).
3. **Noch am Rand**: der Schluss der letzten geschlossenen 1-Minuten-Kerze bei `t + 3` liegt innerhalb Zone ± Puffer
   (Besuch nicht schon vorbei).

Erster Treffer je Besuch = ein Papier-Trade:

- Einstieg: Schluss dieser 1-Minuten-Kerze (Taker).
- Stop: weitester Punkt des Besuchs bis zum Einstieg (Dochte der 1-Minuten-Kerzen) plus 0,1 %, mindestens 0,25 %
  vom Einstieg. Ziele 1,5 R (halbe Position, danach Stop auf Einstieg) und 3 R, höchstens 24 Stunden,
  Kosten 0,05 % + 0,02 % Schlupf je Seite. Alles wie `zonen-urteil/1.3`, damit nur der Einstieg verschieden ist.
- Höchstens ein offener Früh-Trade je Richtung.

Zwei vorab festgelegte Gruppen (zwei Tests, Bonferroni):

- **F**: alle Treffer.
- **F_T**: nur Treffer mit dem Tagestrend (Tagesschluss über/unter EMA20 der geschlossenen Tageskerzen,
  `signal_akte.trend`, Grundlage: Trendfilter-Messung 08.12.).

## Rückblick

- Daten: alle geschlossenen Besuche im `tim_level_watch` des Mac (seit 12.11.2026), 1-Minuten- und Tageskerzen und
  aggTrades (Footprint-Eimer, große Orders, je Tag die 2.000 größten wie in der Laufzeit) aus der eigenen Datenbank.
  Kein Holdout 2025 berührt (nur Live-Daten Nov./Dez. 2026).
- Vergleich S (spät): für dieselben Besuche das Zonen-Urteil in Rohform (Urteil `gescheitert` aus dem ganzen
  Besuch, Einstieg 1-Minuten-Schluss beim Besuchsende, sonst gleiche Regeln, ohne die 1.3-Beobachtungsfilter).
- Berichtet je Gruppe: Zahl, Summe und Mittel netto R, brutto R, Kosten in R, Trefferquote, Anteil Treffer in
  Zonen, die später durchbrochen wurden, gepaarter Vergleich mit S je Besuch.

## Erfolgskriterium (vorab)

Eine Gruppe gilt als **Kandidat**, wenn alle drei gelten:

1. mindestens 30 Trades,
2. Mittel netto R > 0 mit Tages-Bootstrap (10.000 Ziehungen, Seed 49), einseitige Untergrenze bei 1,25 %
   (2,5 % / 2 Tests) über 0,
3. Summe netto R höher als S im selben Zeitraum.

Sonst: verworfen als Regel, läuft weiter nur als Schatten. Auch ein Kandidat ändert das Zonen-Urteil **nicht**:
Er muss sich zuerst live im Schatten an mindestens 30 neuen Trades bestätigen (gleiche Schwelle), und nur Uzi
entscheidet über eine Übernahme.

## Bekannte Schwächen (vorab genannt)

- Der Zeitraum ist fast nur Abwärtsmarkt; die Besuche wurden schon für die Einstiegsverzug-Messung benutzt
  (gleiche Daten, neue Regel). Deshalb zählt der Rückblick nur als Hinweis, die Live-Zählung entscheidet.
- Enge Stops nahe am Extrem machen die Kosten je R groß (S47, R-ABS, SNIPE-1). Das wird ausgewiesen, nicht
  weggerechnet.
- Die Rückblick-Besuche stammen aus dem Live-Takt der Laufzeit; Besuchsbeginn und -ende sind so ungenau wie dort.

## Nachtrag 1.1 (08.12.2026, nach der Studienprüfung, vor dem ersten gelesenen Ergebnis)

Ein erster Rückblick-Lauf am Mac war schon gestartet, sein Ergebnis wurde nicht gelesen und zählt nicht.
Geändert nach den bestätigten Prüfbefunden:

- Große Orders im Rückblick: alle ab 100.000 USD, nicht die 2.000 größten des ganzen Tages (die Tagesliste kennt
  Orders, die erst später am Tag kamen).
- Ein offener Trade je Richtung wird nach Einstiegszeit angewendet, nicht nach Besuchsbeginn.
- Vergleich S: Einstieg zur letzten geschlossenen 1-Minuten-Kerze beim Besuchsende (wie live), Stop nur aus Kerzen,
  die bis dahin geschlossen waren.
- Live-Schatten: Einstieg zum Kurs beim Laufzeit-Schritt der Entscheidung (höchstens 2 Minuten nach `t + 3`),
  nicht rückwirkend zum Kurs bei `t + 3`. Der Rückblick bucht bei `t + 3` (kann den Takt nicht kennen).
- Kriterium 3: F und F_T jeweils gegen S (wie oben vorab festgelegt); S_T nur zusätzlich berichtet.
- Kosten: zusätzlich mit den Protokoll-Kosten (0,05 % + 0,03 % je Seite, 0,05 % Stop-Schlupf) und Stress
  (doppelt). Kandidat nur, wenn die Untergrenze auch mit Protokoll-Kosten über 0 liegt. Funding fehlt (höchstens
  24 Stunden), als Schwäche vermerkt.
- Der 08.12. (Referenzfall, Herkunft der Regel) zählt nicht ins Urteil, er wird getrennt berichtet.
- Trades, deren Kerzen vor dem Ende ausgehen (`DATENENDE`), zählen nicht ins Urteil.

Weiter offen und so benannt: Der Rückblick nutzt Live-Daten ab Nov. 2026. Nach `protocol.py` liegt alles ab 2025 im
Holdout-Abschnitt der historischen Studien; diese Live-Mitschnitte wurden aber schon für die Einstiegsverzug- und
Trendfilter-Messung benutzt, sind also kein unberührter Prüfbestand. Deshalb gilt der Rückblick nur als Hinweis
(gleiche Daten wie frühere Varianten derselben Familie: früh am Rand, spät, Bestätigungskerze, Trendfilter, USDT.D);
das Urteil fällt an mindestens 30 neuen Live-Trades im Schatten. F_T nutzt einen Filter, der auf denselben Besuchen
gefunden wurde, und ist im Rückblick deshalb besonders schwach belegt.
