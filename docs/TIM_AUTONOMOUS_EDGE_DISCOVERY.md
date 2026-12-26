# TIM – Autonomous Edge Discovery & Agent Intelligence

**Plan v1.0 · 24.12.2026 · Forschungsentwurf · Paper only**

TIM soll eine Frage nachvollziehbar beantworten können. Verbessert eine vorab bekannte Gamma-Zone die simulierte Nettoausbeute eines BTC-Setups gegenüber einer vergleichbaren Situation ohne Gamma-Information? Die erste Studie trennt den Beitrag von Optionsdaten, Orderbuch und aggressivem Handelsfluss. Ein negatives Ergebnis ist ein verwertbares Forschungsergebnis.

Diese Roadmap dokumentiert das Zielbild aus der TIM-Mindmap. Sie startet keine Dienste, erteilt keine Implementierungs- oder Handelsfreigabe und ändert keine laufende Studie. Es gelten die [TIM-Regeln](TIM_REGELN.md). `TRADING_AUTHORIZED=NO`, INFRA-09 bleibt auf HOLD, D/E auf STOP. Keine Orders, Produktionsänderungen, neuen Discord-Abläufe oder Zugriffe auf Schlüssel. Keine Nutzung des Prüfjahrs 2025.

## 1. Ausgangslage und Beleggrenzen

| Beobachtung | Bedeutung für den Plan |
|---|---|
| BTCUSDT-Zonenjournal vom 11. bis 24.12.2026, letzter erfasster Stand 16:15:24 UTC | 1.856 Einträge, davon 1.617 mit `ok=true`. 741 Einträge enthielten mindestens eine Zone. Das sind getrennte Zählungen und keine unabhängigen Handelsfälle. |
| 1.683 Einträge mit gamma-orderbuch/1.2 und 173 mit 1.4 | Versionen getrennt untersuchen. Ohne reproduzierbare Zuordnung keine gemeinsame Auswertung. |
| [Gamma-Zonen](../src/dashboard/gamma_zones.py) und [Optionsdaten](../src/dashboard/gamma_data.py) | Anzeige und Beobachtung sind vorhanden. Eine ruhende Wand kann vor Kontakt verschwinden. |
| [S41-Status](research_lab/studien/S41_STATUS_NICHT_VALIDIERT.md) | Größtes Call-Open-Interest und größtes Call-Gamma-Exposure lagen laut Bericht in 1.980 von 8.271 Logzeilen am selben Strike, rund 24 %. S41 bleibt gesperrt. Weder Ergebnisse noch Signale übernehmen. |
| Lokaler Gamma-Preistrigger und Beobachtungstafel | Bestehende Logik für vorab gespeicherte Marken prüfen. Ein Fünf-Minuten-Trigger belegt keine sekundengenaue Reaktion. |
| Separater Offline-Pilot mit sechs Rollen | Sieben synthetische Tests bestanden. Geprüft wurden Eingangsdaten, Duplikate, Veto, Kontrollgruppen, Orderflow, Kosten und fehlender Kontakt. Keine Integration oder Marktvalidierung. |

Die Journalzählung ist eine lokale Bestandsaufnahme. Rohdaten und Pilot sind nicht Teil dieses Dokuments. P0 muss die Zählung reproduzieren und die Abdeckung von Trades, Quotes, Orderbuch und Optionsständen je Zeitraum ausweisen.

## 2. Wie TIM einen Vorteil misst

Eine Einheit R entspricht dem vorab definierten Risiko bis zum geplanten Stopp. Für jede Simulation sind Gewinn und Verlust in derselben Einheit auszuweisen. Bei zwei Ausgängen gilt mit positiven Beträgen für Gewinn und Verlust:

**Nettoerwartungswert = Gewinnwahrscheinlichkeit × mittlerer Bruttogewinn − Verlustwahrscheinlichkeit × mittlerer Bruttoverlust − mittlere Kosten.**

| Rechenbeispiel | Treffer | Gewinn | Verlust | Kosten | Netto je Versuch |
|---|---:|---:|---:|---:|---:|
| A | 70 % | 0,5 R | 1 R | 0,08 R | −0,03 R |
| B | 40 % | 3 R | 1 R | 0,08 R | +0,52 R |

Die Zahlen illustrieren die Rechnung. Für die Studie alle realisierten Nettoergebnisse einschließlich Nullausgängen direkt mitteln. Trefferquote, Zahl der Versuche, Abdeckung, Drawdown, Verlustserien und Unsicherheit separat berichten. Zusätzlich je zulässiger Gelegenheit rechnen, damit seltene Filter fair vergleichbar bleiben. Fehlende Ergebnisse niemals als Null verbuchen.

## 3. Forschungsablauf

```mermaid
flowchart TD
    A["Beobachtung"] --> B["Hypothese und Kontrollen festlegen"]
    B --> C["Regeln und Datenstand einfrieren"]
    C --> D["Replay auf Reihenfolge und Kosten prüfen"]
    D --> E["Neue Ereignisse vorwärts beobachten"]
    E --> F{"Evidenz belastbar?"}
    F -->|Unklar| G["Bis zur festgelegten Grenze sammeln"]
    G --> E
    F -->|Nein| H["Befund und Grenzen archivieren"]
    F -->|Ja| I["Unabhängige Prüfung und Paper-Betrieb"]
    I --> J{"Wirkung stabil?"}
    J -->|Ja| I
    J -->|Nein| K["Aussetzen und neue Version prüfen"]
    K --> B
```

Neue Ideen gemäß TIM-Regeln nur vorwärts auf Papier testen. Der frühestmögliche Datenbeginn ist der 08.12.2026. Für bestätigende Tests zählt ausschließlich der Zeitraum **nach** dem dokumentierten Einfrieren der jeweiligen Hypothese. Bereits gesichtete Daten dienen der Diagnose und Replay-Prüfung. Das Nachspielen eines bekannten Verlaufs erzeugt keine unabhängige Bestätigung.

## 4. Erste Studie – BTC-Gamma-Zonen

### Ereignis und Vergleich

1. Zunächst Annäherungen von unten an eine Call-Gamma-Marke im BTCUSDT-Perpetual untersuchen. Put-Seite und andere Märkte bekommen eigene Studien. Call-OI separat kennzeichnen. Keine Annahme über Händlerpositionen aus dem Vorzeichen allein ableiten.
2. Vor dem Kontakt bekannte Marke mit Zeitstempel, Quelle, Verfall, Indexpreis und Umrechnung auf den Perpetual sichern. Den vorab bekannten Stand verwenden, auch wenn die Marke später springt. Keine nachträgliche Auswahl anhand der Kursreaktion.
3. Eine Episode je unabhängiger Annäherung erfassen. Vorab Distanz für erneute Aktivierung, Wartezeit, Zusammenfassung benachbarter Marken und Umgang mit überlappenden Horizonten festlegen. Wiederholte Snapshots liefern keine zusätzlichen Versuche.
4. Als Ausgangshypothese eine Ask-Wand von mindestens 5× dem vorab definierten typischen Bestand, mindestens 30 Minuten Bestand und höchstens 0,3 % Abstand prüfen. Referenzfenster, Preisraster und Unterbrechungen vorab festlegen. Diese Vorschläge sind keine validierten Schwellen.
5. Kontrolllevel vor Kenntnis des Ausgangs nach Distanz, Tageszeit, Volatilität, Liquidität, runden Preisen und Verfallsnähe vergleichbar wählen. Überlappungen kennzeichnen. Ohne ausreichende Kontrollen bleibt der Befund offen.
6. Reaktion am Level und handelbares Ergebnis getrennt messen. Eine Abweisung vor der frühestmöglichen simulierten Ausführung ist kein realisierter Gewinn.

### Varianten und Zusatznutzen

| ID | Variante | Prüffrage |
|---|---|---|
| G01 | Vergleichbare Kontrolllevel ohne beide Merkmale | Wie häufig entsteht die Reaktion ohnehin? |
| G02 | Gamma allein | Was erklärt das Optionslevel? |
| G03 | Orderbuch-Wand allein | Was erklärt sichtbare Liquidität? |
| G04 | Gamma und Wand | Liefert Gamma gegenüber G03 zusätzlichen Nutzen? |
| G05 | G04 plus Absorption | Treffen aggressive Käufe auf begrenzten Preisfortschritt? |
| G06 | Zusätzlich CVD-Divergenz | Verbessert die Abweichung zwischen Delta und Preis das Ergebnis? |
| G07 | Zusätzlich Volume Profile | Welche Rolle spielt die Lage im Volumenprofil? |
| G08 | Zusätzlich VWAP | Verbessert der Abstand zum volumengewichteten Preis die Auswahl? |
| G09 | Zusätzlich Marktregime | Bleibt die Wirkung in verschiedenen Marktphasen erhalten? |
| G10 | Vollständiger Plan mit Ausstiegen | Welcher Nettoertrag bleibt nach simulierter Ausführung? |

Primärvergleich vorab festlegen, vorgeschlagen ist G04 gegen G03 bei identischer Ausstiegslogik. G04 gegen G02 misst den Beitrag der Wand. G05 bis G09 auch einzeln gegen G04 prüfen, damit die Reihenfolge der Filter das Ergebnis nicht verdeckt. Für G10 separat die Wirkung des Ausstiegs bei konstantem Einstieg untersuchen. Alle geprüften Varianten protokollieren und Mehrfachtests berücksichtigen.

### Vor dem ersten bestätigenden Ereignis festschreiben

- Version, Hypothese, Primärmetrik, wirtschaftlich relevante Mindestwirkung, Zielstichprobe, maximalen Zeitraum und Entscheidungstermine dokumentieren. Stichprobenbedarf anhand gewünschter Präzision und Abhängigkeiten begründen.
- Signalzeit, Bestätigungsfenster, früheste Ausführung, Ordertyp, Größe, Stopp, Ziel, Teilgewinn, Break-even, Zeitablauf und Abbruchregeln definieren. Bis dahin bleibt die Studie im Entwurf.
- Tatsächlich verfügbare Trades und Geld-/Briefkurse in Empfangsreihenfolge verwenden. VWAP aus Summe Preis mal Menge geteilt durch Gesamtmenge. Keine OHLC-Mittelwerte als Ersatz. Unklare Reihenfolge von Stopp und Ziel innerhalb einer Kerze als unentscheidbar markieren.
- Gebühren, Spread, Slippage, Latenz, Teilausführungen, fehlende Fills und gegebenenfalls Funding modellieren. Bereits im Ausführungskurs enthaltener Spread wird nur einmal belastet. Kosten und Verzögerung zusätzlich unter Stress testen.
- Zeitlich getrennte Entwicklungs- und Prüfintervalle mit Abstand für überlappende Ergebnisse vorsehen. Unsicherheit des Nettoertrags und der Differenz zur Kontrolle mit zeitlichen Blöcken schätzen. Abhängige Kontakte gemeinsam behandeln.
- Positiver Nettoertrag und belastbarer Zusatznutzen müssen die vorab definierten Grenzen auf neuen Daten erreichen. Unvollständige Quellen, zu wenige Fälle oder instabile Resultate bleiben offen. Ein Fristablauf ist kein Beweis gegen die Hypothese.

## 5. Sechs Rollen und ein Koordinator

| Rolle | Aktivierung | Verantwortung und Ergebnis |
|---|---|---|
| Data Agent | kontinuierlich | Prüft Quellen, Aktualität, Sequenz, Plausibilität, Lücken und Rechenwege. Sperrt Entscheidungen bei fehlender Evidenz. |
| Alarm Agent | kontinuierlich | Erkennt Annäherung, Erstkontakt und ungewöhnliche Aktivität. Übergibt eine eindeutige Episode mit gespeicherter Marke. |
| Orderflow Pro | bei Kontakt | Untersucht Footprint, Delta, CVD, Absorption, Erschöpfung, Liquidationen und Wandveränderungen. Kennzeichnet indirekte Hinweise etwa auf Icebergs als unsicher. |
| Trading Agent | bei ausreichenden Daten | Beschreibt These, Gegenargument, fehlende Bestätigung, Ungültigkeit, simulierten Einstieg und Ausstieg oder begründeten Verzicht. |
| Risk Engine | vor jeder Simulation und während des Verlaufs | Hat unabhängiges Vetorecht. Prüft Risiko, Kosten und feste Grenzen. Bei Ausfall keine neue Simulation. |
| Quant Analyst | periodisch | Vergleicht alle Fälle inklusive Ablehnungen, Kosten und Kontrollgruppen. Berichtet getrennt über Woche, Monat und Jahr, soweit Daten reichen. |
| Orchestrator | kontinuierlich | Koordiniert Aufgaben, Kontext, Laufzeiten, Wiederanlauf und Ressourcen. Kann das Veto nicht überstimmen. |

**BTC-Reihenfolge:** ATM → TPO → Volume Profile → VWAP → Orderflow → RTHYM → Elliott Wave. Die Bezeichnungen ATM und RTHYM bleiben bis zur fachlichen Klärung erhalten. Jede Stufe dokumentiert ihren Beitrag und fehlende Daten. Die Reihenfolge der Forschungsvarianten G01–G10 ändert diese Analysefolge nicht.

**Beispielablauf.** Alarm meldet einen Erstkontakt. Data prüft den damals verfügbaren Datenstand. Orderflow bewertet die Reaktion. Trading formuliert einen Paper-Plan oder verzichtet. Risk gibt ausschließlich eine Simulation frei oder blockiert sie. Quant wertet später den tatsächlichen Verlauf aus. Abgelehnte Ideen bleiben als getrennte Vergleichsrechnung sichtbar und werden niemals der Paper-Bilanz zugeschlagen.

### Risikoregeln und Verhalten

Positions- und Gesamtrisiko, Verlustserien, Abkühlzeiten, Handelsfrequenz und Notabschaltung als feste Grenzen versionieren. Planänderungen nach Verlusten, Risikoerhöhungen, verpasste Einstiege und wiederholtes Hinterherlaufen separat protokollieren. Kein psychologisches Urteil aus einem einzelnen Ereignis ableiten. Teilgewinne und Nachziehen auf Break-even gegen feste Ausstiege nach Kosten testen. Kein Modell darf Grenzen selbstständig lockern.

## 6. Gemeinsames Wissen und Market Sight

Das Journal verbindet jede Entscheidung mit einem reproduzierbaren Datenstand. Mindestfelder sind Ereignis-ID, Markt, Börse, Zeitbasis, Empfangs- und Verfügbarkeitszeiten, Quellversionen, Regelversion, Datenqualität, Merkmale, Vergleichsgruppe, Begründung, Veto und Kostenmodell. Nachträgliche Ergebnisse getrennt und mit eigenem Zeitstempel ergänzen. Ein Neustart darf weder Fälle verlieren noch doppelt zählen.

| Wissensbereich | Inhalt |
|---|---|
| Grundlagen | Freigegebenes Lehrmaterial und Marktmechanik mit Herkunft |
| Analysen | Eigene und modellgestützte Thesen mit Gegenargumenten |
| Markt | Referenzen auf historische Trades, Quotes, Orderbuch und Optionen |
| Forschung | Studienprotokolle, Varianten, Unsicherheit und unabhängige Prüfungen |
| Erfahrung | Entscheidungen, Fehler, Ablehnungen und tatsächliche Paper-Ergebnisse |

Jede Aussage erhält Quelle, Gültigkeitsbereich, Version und Status. Mögliche Zustände sind Hypothese, in Prüfung, unter Bedingungen bestätigt, widerlegt oder veraltet. Änderungen an Schwellen werden als neue Hypothese gegen eine eingefrorene Referenz geprüft. Frühere Ergebnisse bleiben erhalten.

Das Dashboard zeigt Marktbeobachtung, Datenalter je Quelle, Auktionskontext, Interpretation, Evidenz, Gegenargument, Entscheidung und späteres Ergebnis. Für jede Rolle sind letzter erfolgreicher Lauf, Rückstand, Fehler und Sperrgrund sichtbar. Fehlende, alte und leere Daten unterscheiden. Keine scheinpräzisen Wahrscheinlichkeiten ohne Kalibrierungsnachweis.

## 7. Betrieb und Leistung

- Rust übernimmt zeitkritische Marktdaten und Berechnungen, Python Forschung und Replay, PostgreSQL strukturierte Zustände. Lokale Modelle wie Qwen nur bei Bedarf für Kontext. Claude unterstützt Entwicklung, Codex prüft unabhängig. Dauerbetrieb benötigt keine permanenten Modellaufrufe.
- Ziel sind zwei Sekunden vom Börsenereignis bis zur nutzbaren Marktansicht. Börsenzeit, Empfang, Speicherung, Berechnung und Anzeige einzeln messen. Uhrabweichung, p50, p95, p99, Überschreitungen, Lücken und Rückstau unter Last ausweisen. Das Alter eines Optionsstands und die Dauer eines fachlichen Bestätigungsfensters separat anzeigen.
- Hardwarevorschlag aus der Mindmap prüfen. PS5 als möglicher primärer Rechenknoten, zweite PS5 später für Redundanz, PS4 als Backup-Kandidat, Mac mini M1 mit 16 GB und 1 TB für Steuerung und Dashboard, Tower für Archiv und Replay. Erst nach Tests zu Kompatibilität, Last, Wiederanlauf, Speicher und Wiederherstellung zuordnen. Kein automatischer Wechsel im laufenden Betrieb.

## 8. Arbeitspakete und Abnahme

| Paket | Ergebnis | Erforderlicher Nachweis |
|---|---|---|
| P0 | Ist-Zustand und Lücken | Codepfade, Git-Stände, laufende Dienste, Datenabdeckung, Tests und Widersprüche je Rolle dokumentiert |
| P1 | Sechs Rollen und Orchestrator | Isolierter Durchlauf mit Kontakt, Verzicht, Veto, Ausfall und Neustart ohne Doppelzählung |
| P2 | Gemeinsames Journal und Wissen | Entscheidung aus damaligem Stand reproduziert, spätere Ergebnisse technisch getrennt |
| P3 | Gamma-Forschung | G01–G10 definiert, Primärvergleich eingefroren, OI und Gamma getrennt, S41-Sperre geprüft |
| P4 | Replay und Validierung | Identische Eingaben ergeben gleiche Entscheidungen. Negativtests für Zeitfehler, Lücken, Duplikate und unbekannte Reihenfolge |
| P5 | Paper-Ausführung | Nachrechenbare Fills und Kosten, keine Orderverbindung, vollständige Ablehnungsbilanz |
| P6 | Kalibrierung und Überwachung | Neue Version getrennt geprüft, Verschlechterung erkannt, Aussetzung und Rückkehr zur geprüften Version getestet |
| P7 | Dashboard und Betrieb | Entscheidungskette, Quellenalter, Ausfälle, Ressourcen und Latenz am Zielgerät belegt |
| P8 | Unabhängige Gesamtprüfung | Je Paket Commit, Testbefehl, Ergebnis, Gegenprobe, offene Punkte und Urteil durch unabhängigen Reviewer |

P0 beginnt mit dem Abgleich von Repository, tatsächlichem Betrieb und paralleler Rust-Mission. Vorhandene Komponenten wiederverwenden. Vor einem Dauerbetrieb sind isolierte Tests und eine separate Betriebsentscheidung erforderlich. Offene Nachweise bleiben offen, auch wenn ein einzelner Test grün ist.

## 9. Weitere Forschung nach dem Gamma-Pilot

| Priorität | Hypothese |
|---|---|
| 1 | Gamma-Zone mit sichtbarer Liquidität verbessert die Reaktion nach Kosten. |
| 2 | Absorption begrenzt den Preisfortschritt trotz aggressiven Volumens. |
| 3 | Thin Areas begünstigen beschleunigte Bewegungen. |
| 4 | Eine gescheiterte Auktion begünstigt die Rückkehr in die Value Area. |
| 5 | Nach einem Liquiditätssweep steigt die Häufigkeit einer Gegenbewegung. |
| 6 | Der Abstand zum VWAP erklärt einen Teil der Rückkehrbewegung. |
| 7 | CVD-Divergenzen liefern Zusatzinformation gegenüber dem Preis allein. |
| 8 | Auf Liquidationskaskaden folgt unter definierten Bedingungen Erschöpfung. |
| 9 | Marktphasen wiederholen sich zu bestimmten Zeiten. |
| 10 | Eine vorab reproduzierbare Elliott-Wave-Zuordnung verbessert einfachere Vergleichsmodelle. |

Alle zehn Ideen starten unbestätigt. Der nächste konkrete Schritt ist die P0-Bestandsaufnahme für BTC. Erst danach wird die erste Studienversion mit vollständigen Mess- und Abbruchregeln eingefroren.
