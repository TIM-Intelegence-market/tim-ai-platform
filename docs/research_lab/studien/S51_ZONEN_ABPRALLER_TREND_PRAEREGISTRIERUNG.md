# S51: Zonen-Abpraller mit Tagestrend auf fünf Jahren BTC (Vorab-Regeln)

Stand 08.12.2026, Uzi: "recherchiere und teste so lange, bis du einen guten Befund und eine Studie hast, die uns
profitabel macht". Runde 1 eines Programms in festen Runden. Diese Regeln stehen fest, bevor ein Ergebnis gelesen
wurde. Status: **Rückblick Training/Validierung**, Holdout 2025 bleibt zu, kein Echtgeld, nichts live.

## Warum diese Regel

Einzige wiederkehrende Spur in TIMs Messungen ist der Trend: S7b (Trendfolge 4h, +0,24 R, Evidenz unzureichend),
Trendfilter auf den Live-Zonenbesuchen 08.12. (später Einstieg mit Tagestrend +51 R / 89 Trades, gegen −88 R, aber
nur 4 Wochen Abwärtsmarkt), S50 P_T (+2 R / 14). Frühere Level-Studien (S22–S30) prüften Level-Reaktionen ohne
Tagestrend und ohne TIMs Zonen. Offen ist also: **trägt "TIMs Zone hält, Einstieg in Richtung Tagestrend" über
mehrere Jahre und beide Marktrichtungen?**

## Daten

- Binance USD-M BTCUSDT 5-Minuten-Bars 2020-01-01 bis 2024-12-31 aus eigenen aggTrades-Archiven (S40,
  Prüfsumme geprüft, 1.827 Tage). Perp statt Spot (Spot-Kerzen dieser Jahre liegen nur als 1h vor); Unterschied zum
  Live-Spot-Kurs ist klein, wird als Grenze genannt.
- Training 2020–2022, Validierung 2023–2024. 2025 wird nicht geladen (Sperre im Code).

## Motor (Nachbau der Live-Level-Übersicht `level-uebersicht/1.2`)

- Alle 5 Minuten (Schluss eines 5m-Bars) `level_overview.build` mit den jeweils letzten 500 geschlossenen 5m-,
  15m- und 1h-Kerzen (15m/1h aus 5m gebaut), wie die Laufzeit 500 Kerzen je Zeitebene hält. Aktueller Kurs = Schluss
  des letzten 5m-Bars (live: 1m-Kerze; hier gröber). Kein Orderflow (keine Absorption-Markierung).
- `level_overview.track` unverändert: Besuch beginnt, wenn der Kurs in einer Zone steht und die Herkunftsseite
  bekannt ist; endet, wenn der Kurs mehr als `pad` außerhalb liegt: auf der Herkunftsseite `abgelehnt`, sonst
  `akzeptiert`.

## Trade-Regel

Jeder `abgelehnt`-Besuch ist ein Kandidat: von unten abgelehnt = SHORT, von oben = LONG.

- Einstieg: Schluss des 5m-Bars, an dem der Besuch endet (Taker).
- Stop: weitester Punkt des Besuchs (Hoch/Tief der 5m-Bars im Besuch) plus 0,1 %, mindestens `M` vom Einstieg.
- Ziel 1 bei 1,5 R (halbe Position, danach Stop auf Einstieg), Ziel 2 bei 3 R, höchstens 24 Stunden; gefolgt auf
  5m-Bars ab dem nächsten Bar; liegen Stop und Ziel im selben Bar, zählt der Stop.
- Kosten nach Protokoll (`protocol.BASE_COSTS`): 0,05 % Gebühr + 0,03 % Schlupf je Seite, 0,05 % Stop-Schlupf auf
  Stop-Ausgängen; Stress = doppelt. Funding nicht gerechnet (höchstens 24 Stunden), als Grenze genannt.
- Höchstens ein offener Trade je Richtung.
- Tagestrend: Schluss des letzten **abgeschlossenen** UTC-Tages über/unter seinem EMA20 (Tagesschlüsse aus den
  5m-Bars). "mit" = LONG über bzw. SHORT unter dem EMA20.

## Hypothesen (zwei Tests, Holm)

- **H1**: Kandidat + Tagestrend "mit", `M` = 0,25 % (wie das Live-Zonen-Urteil).
- **H2**: Kandidat + Tagestrend "mit", `M` = 0,6 % (Kostenlehre aus S24/S42/S47: enge Stops fressen die Kosten).

Nur berichtet, kein Test: alle Kandidaten ohne Filter und "gegen Trend", je für beide `M`.

## Ablauf und Erfolgskriterium (vorab)

1. **Zähllauf** (ergebnisblind): nur Zahl der Besuche und Trades je Jahr und Hypothese. Weiter nur, wenn jede
   Hypothese im Training mindestens 50 Trades hat.
2. **Training 2020–2022**: bestanden, wenn Mittel netto R > 0 und die einseitige Untergrenze (Wochen-Bootstrap,
   10.000 Ziehungen, Seed 51) bei der Holm-Stufe (2,5 % für die bessere, 5 % für die zweite) über 0 liegt.
3. **Validierung 2023–2024** nur für im Training bestandene Hypothesen: mindestens 30 Trades, Mittel netto R > 0,
   Untergrenze (5 %, Holm über die geprüften) über 0, und Mittel unter Stresskosten > 0.
4. Bestanden in Validierung = **Kandidat**. Dann: Uzi wird gefragt, ob der Holdout 2025 einmalig geöffnet wird, und
   die Regel läuft als Papier-Schatten. Nichts davon ändert TIMs Trades ohne Uzis Wort.

Durchgefallen = Runde 1 sauber gescheitert, keine Nachbesserung derselben Regel auf denselben Jahren.

## Bekannte Schwächen (vorab)

- Die Idee stammt aus Live-Daten Nov./Dez. 2026 (nicht im Rückblick-Zeitraum, also keine Überlappung), wurde aber
  dort im Nachhinein gefunden.
- 5m statt 1m: Besuche beginnen und enden gröber, Einstieg bis zu 5 Minuten später als live.
- Perp-Kurse statt Spot; TIMs Zonen selbst kommen live aus Spot-Kerzen.
- Trend-Regeln gehören zum Cluster TREND (S7b); ein Erfolg hier ist keine unabhängige zweite Quelle.
