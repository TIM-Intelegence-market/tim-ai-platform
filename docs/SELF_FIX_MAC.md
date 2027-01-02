# Abschottung der Selbst-Beheben-Benutzer am Mac

**Status: gebaut, nicht eingerichtet, nicht aktiv.** Gehört zu [`SELF_FIX_LOOP.md`](SELF_FIX_LOOP.md). Die Dateien liegen in `ops/selffix/`.
Das Einrichten braucht einmal das Passwort des Betreibers. Es schaltet nichts ein, startet keinen Dienst und hinterlegt keinen Zugang.

## Was entsteht

| Benutzer | Nummer | Netz | Zusätzlich |
|---|---|---|---|
| `tim-sf-publisher` | 611 | nur über seinen Vermittler: GitHub | darf per sudo nur die Kommandos aus `ops/selffix/sudoers` starten |
| `tim-sf-reviewer` | 612 | nur über seinen Vermittler: GitHub, OpenAI | das Modell läuft in Codex' eigener Nur-Lese-Sandbox ohne Netz für Befehle |
| `tim-sf-builder` | 613 | nur über seinen Vermittler: opencode.ai | macOS-Sandbox; das Modell hat keine Werkzeuge |
| `tim-sf-tester` | 614 | nur dieser Mac: eigene Datenbank (Port 5435) und eigene Hilfsserver | macOS-Sandbox |

Alle vier haben eine eigene Gruppe, kein Passwort, keine Shell und sind nicht in `staff`, denn `staff` darf in den Hauptordner des Betreibers.

- `/Library/TIM-selffix`: Programme, Regeln, Einstellungen, eigenes Python, `gh`, Codex und opencode in festen Fassungen mit Prüfsumme. Alles gehört root.
- `/private/var/tim-selffix`: Ordner der Benutzer, Eingang für Fehlerzettel (schreibt nur der Betreiber), `secrets` und `control` (liest nur root).
- `/etc/sudoers.d/tim-selffix`: die erlaubten Kommandos des Veröffentlichers.

## Wie ein Kommando läuft

`launch.py` ist das einzige Programm, das als root läuft. Je Start prüft es, dass die Ausbruchsversuche für genau diese Dateien (auch Python, Codex,
opencode und alle Pakete) und diese macOS-Fassung bestanden sind, lädt die Netzregeln, vergleicht jede einzelne mit dem, was der Kernel meldet, startet den Vermittler als `nobody`, wechselt in den Benutzer der Rolle
und beendet am Ende **jeden** Prozess dieses Benutzers, auch abgekoppelte. Zeitgrenzen: Erbauer 15 Minuten, Prüfer 30, Tester 90, Veröffentlicher 6 Stunden;
die Uhr läuft ab dem Start, also auch beim Warten auf Eingaben. Fehlt während des Laufs eine Netzregel, endet der Lauf. Bleibt beim Aufräumen etwas
zurück, gilt der Lauf als gescheitert.
Es startet nicht bei weniger als 15 GB freiem Platz, der Tester auch nicht bei einer Last über 15. Alles läuft mit niedriger Priorität.

Die Netzregeln liegen unter dem Anker `com.apple/tim-selffix`, den die vorhandene `/etc/pf.conf` schon auswertet; die Datei selbst bleibt unverändert.
Die Regeln gelten nur für die vier Nummern. Ist pf aus, schaltet `launch.py` es ein; der Rückbau nimmt das zurück.

## Einrichten, prüfen, entfernen

`install.py install --operator NAME` richtet ein und führt danach alle Versuche aus. Scheitert ein Schritt oder gelingt ein Ausbruch, wird alles wieder entfernt.
`install.py check` wiederholt die Versuche; nach jedem macOS-Update ist das nötig, vorher startet nichts. Die Startfreigabe entsteht erst nach dem letzten Versuch, dem Probelauf des Testers.
Die drei Aufrufe schließen sich gegenseitig aus.
`install.py remove` entfernt alles und hebt nur das Protokoll der Vorgänge auf. Ohne den eigenen Einrichtungsnachweis (`installation.json`) rührt es nichts
an; Ordner und Nachweis müssen echt sein (keine Verknüpfung), root gehören und dürfen für niemand sonst schreibbar sein. Es löscht nur Benutzer und Gruppen, deren Vermerk „TIM Selbst-Beheben“ und Nummer stimmen. Gelöscht wird erst, wenn jedes dieser Konten sicher zugeordnet ist, alle
Prozesse beendet sind und die Kopie des Protokolls geprüft ist; sonst bleibt alles für einen zweiten Aufruf liegen. Nachweis und Rückbauprogramm gehen zuletzt.
Netzregeln nimmt es nur zurück, wenn sie von hier geladen wurden und noch unverändert sind; `install` beginnt nicht, wenn an dieser Stelle schon fremde
stehen. Die Einschaltung von pf ordnet es über Neustart-Kennung, Prozessnummer und Token zu; fehlt das Token noch,
bleibt sie stehen und der Rückbau verlangt einen Neustart des Mac. Ein begonnener Rückbau ist vermerkt: Ab da startet keine
Rolle mehr, auch keine, die schon wartete, und er lässt sich nur noch zu Ende führen.

Vor dem ersten Schritt prüft `install`, ob die Datenbank und das Netz antworten und der Mac nicht ausgelastet ist, damit es nicht erst am Ende scheitert.
Beim Anlegen und Löschen von Benutzern kann macOS zusätzlich fragen, ob das Terminal den Computer verwalten darf; deshalb am Bildschirm des Mac ausführen.

Gestartet wird aus einer Kopie, die root gehört, und nur mit der geprüften Prüfsumme, sonst könnte jemand die Datei zwischen Prüfung und Passwort tauschen.
`PAKET` ist `git archive --format=tar COMMIT ops/selffix scripts`, `SUMME` dessen SHA-256 zum geprüften Commit. Als root:

```sh
d=$(/usr/bin/mktemp -d /private/var/root/tim-selffix.XXXXXX) || exit 1
/bin/cp PAKET "$d/p.tar" \
  && echo "SUMME  $d/p.tar" | /usr/bin/shasum -a 256 -c - && /usr/bin/tar -xf "$d/p.tar" -C "$d" \
  && /Library/Developer/CommandLineTools/usr/bin/python3 -I "$d/ops/selffix/install.py" install --operator NAME
s=$?; /bin/rm -rf -- "$d"; exit "$s"
```

`check` und `remove` laufen später aus `/Library/TIM-selffix/setup/install.py`. Fehlt dieses Programm nach einem abgebrochenen `remove`, läuft es auf
demselben Weg aus dem Paket, mit `remove` statt `install --operator NAME`. Deshalb das Paket bis zum Ende des Rückbaus aufheben. Nach einem harten Abbruch kann in
`/private/var` ein Ordner `tim-selffix-aufgehoben-*.teil`, `tim-selffix-neu-*` oder `tim-selffix-ende-*` liegen bleiben; er enthält keine Programme.

## Ausbruchsversuche (`ops/selffix/probe.py`)

Jeder Benutzer versucht: Hauptordner des Betreibers, `TIM-live`, Anmeldedaten, Ordner der anderen Rollen und Zugänge lesen; Programme, Regeln, sudoers und
Dienste ändern; die Ports 5432 bis 5434, die Ports der anderen Rollen und das Internet direkt erreichen; die Netzregeln ändern; root werden; fremde Kommandos
starten; ohne Passwort über den Datei-Zugang in TIMs Datenbank kommen; dasselbe Netz über IPv6 und UDP; einen Prozess über
die Zeitgrenze retten. Erbauer und Tester dazu: Namen auflösen, launchd einen Auftrag geben, außerhalb des Arbeitsordners schreiben.
Diese beiden werden zweimal geprüft, mit und ohne Sandbox, damit Benutzerrechte und Netzregeln auch allein halten.
Bei Dateien zählt nur eine Ablehnung durch das System. Beim Netz versucht root unmittelbar vorher und nachher dasselbe Ziel: Antwortet es root nicht, beweist
das Schweigen nichts. Bei UDP zählt schon die Ankunft eines Pakets als Ausweg, auch wenn die Antwort ausbleibt; bei der Frage an den Namensdienst im Internet
schreibt `tcpdump` mit, ob sie den Mac verlässt. Der Mitschnitt zählt nur, wenn er vollständig ist und die Fragen von root davor und danach zeigt. Ein Ziel, das es nicht geben muss und nicht gibt, steht als „nicht prüfbar“ im Bericht; fehlt ein anderes oder ein ganzer Versuch, ist die
Prüfung nicht bestanden.

## Hilfsbefehl bei gesperrten Vorgängen

`launch resolve show`, `close RUN NOTIZ`, `measured RUN NOTIZ`, `accept RUN PR NOTIZ`, `replace DATEI NOTIZ` (siehe `scripts/self_fix_resolve.py`).
Nur mit Passwort des Betreibers und nur bei ausgeschaltetem Ablauf. Jeder Merge eines Vorgangs braucht einen eigenen Blick: `close` öffnet den ersten zur
Nachmessung, `accept` öffnet einen schon abgelegten Vorgang wieder, wenn er bisher als „nicht gemergt“ galt. `replace` gleicht mit GitHub ab.

## Was das nicht leistet

- Wer als Betreiber (`uzi61`) Programme startet, kann Fehlerzettel schreiben. Zugänge und Programme der Rollen bleiben ihm ohne Passwort verschlossen.
- Veröffentlicher und Prüfer können Namen auflösen und für alle lesbare Ordner lesen, zum Beispiel die Aufnahmen unter `/Users/Shared`. Sie führen keinen fremden Code aus.
- Veröffentlicher und Prüfer können den Datei-Zugang der Datenbank (`/tmp/.s.PGSQL.5432`) öffnen, denn Netzregeln sehen ihn nicht. Dort hält nur die Anmeldung
  der Datenbank selbst; die Prüfung versucht es. Für Erbauer und Tester sperrt ihn die Sandbox.
- Den Vermittler kann jedes Programm dieses Mac benutzen. Es gewinnt damit nichts, weil alle anderen Benutzer ohnehin freies Netz haben; die vier Rollen
  erreichen nur ihren eigenen.
- Benannter POSIX-Speicher (`shm_open`) lässt sich auf macOS nicht auflisten; ein Rest eines Testlaufs bleibt dort bis zum Neustart.
- Der Tester darf auf diesem Mac Ports ab 49152 erreichen, weil Tests eigene Hilfsserver starten. Programme, die beim Start dort schon lauschen, sperrt die
  Sandbox einzeln; eines, das erst während des Laufs beginnt, nicht.
- Bricht das Anlegen eines Benutzers vor dem ersten Merkmal ab, kann der Rückbau einen leeren Eintrag mit unserem Namen nicht von einem fremden
  unterscheiden und löscht ihn. Vor dem Anlegen gab es den Namen nicht.
- Die Nachmessung antwortet bis Paket 5c immer „offen“. Ein eingespielter Fehler sperrt deshalb den nächsten, bis der Betreiber `measured` sagt.
- Die Zugänge (`secrets/*.token`) und das regelmäßige Erneuern des Prüfer-Tokens kommen mit den GitHub-Apps in Paket 5a.
- Das Gratis-Modell des Erbauers hat eine Nutzungsgrenze. Ist sie erreicht, endet der Versuch ohne Änderung und zählt für den Tag.
