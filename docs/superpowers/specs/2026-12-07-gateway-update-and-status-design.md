# Gateway: Update über GitHub (Over the Air)

Datum: 2026-12-07. Stand: Entwurf, vom Nutzer freigegeben (Variante C, nur Update).

Die ursprünglich geplante Statusmeldung an den Server ist **zurückgestellt** (Entscheidung des Nutzers). Gedanken dazu
stehen am Ende, damit sie später nicht neu erarbeitet werden müssen.

## Wozu

Gateways stehen unbeaufsichtigt bei Kunden. Heute braucht jede neue Version einen Besuch oder eine Anleitung. Ziel: das
Gateway kann sich wie der Client aus den GitHub-Releases aktualisieren, auf Wunsch von selbst und nur nachts.

## Ziele

- Gleiche Sicherheit wie beim Client: Signatur der Prüfsummen (Ed25519, derselbe Schlüssel), Prüfsumme des Installers,
  nur https zu GitHub, Größenlimit.
- Automatisches Installieren ist **aus**, solange es nicht eingeschaltet wird (Variante C).

## Keine Ziele

- Keine Statusmeldung an den Server (zurückgestellt), kein Fernzugriff, kein VPN.
- Keine Voreinstellungen im Installer.
- Kein Update des Clients oder der SIP-Brücke; der Client behält sein Verhalten.

## Gegenbild (wäre ein Fehlschlag, auch wenn es technisch läuft)

- Ein Gateway installiert tagsüber mitten in einer Sendung.
- Ein Update wird installiert, dessen Signatur nicht stimmt.
- Nach einem automatischen Update bleibt das Gateway aus und niemand merkt es.

## Ansatz

Die Update-Logik läuft im **Hintergrunddienst** (`gateway run`), nicht im Fenster: Der Dienst läuft auch bei geschlossenem
Fenster und kann allein unbeaufsichtigt installieren. Das Fenster zeigt den Stand an und kann „Jetzt installieren“
auslösen. (Verworfen: Logik im Fenster wie beim Client – bei geschlossenem Fenster geschähe nie etwas.)

## Entwurf

- Suche beim Start nach ca. 1 Minute und dann alle 6 Stunden, nur wenn „Automatisch suchen“ an ist (Standard: an).
  Quelle: GitHub-Releases von `omegator77/intercom-gateway`, Tag `gateway-v<Version>`, Dateien
  `intercom-gateway-<Version>-setup.exe`, `SHA256SUMS.txt`, `SHA256SUMS.txt.sig`.
- Prüfung und Download wie `intercom_client/updates.py`. Der sicherheitsrelevante Teil wird nur einmal gepflegt: die
  Client-Logik wird parametrisiert (Repo, Tag-Präfix, Installer-Name) und von beiden genutzt; die Client-Tests bleiben grün.
- Der geladene Installer liegt im Zustandsordner des Gateways. Der Stand (`none` / `available` / `downloading` / `ready` /
  `error`, Version) steht im Statusbericht des Dienstes; das Fenster zeigt eine Leiste wie der Client.
- „Jetzt installieren“ im Fenster (mit Rückfrage: Leitungen werden getrennt) löst über den Steuerkanal den Start aus.
- **Automatisch installieren** (Schalter, Standard aus): der Dienst installiert nur im Zeitfenster (Standard 03:00–05:00
  Ortszeit, einstellbar), ohne weitere Bedingung an die Leitungen, weil diese im Dauerbetrieb meist verbunden sind. Ein
  Update trennt sie ca. 30 s.
- Der Installer läuft still (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`), schließt das laufende Gateway selbst
  (`CloseApplications=yes`) und startet es danach **wieder** (heute tut er das bei stiller Installation nicht,
  `skipifsilent`). Nach einem automatischen Update läuft das Gateway innerhalb einer Minute wieder.
- Scheitert Download, Prüfung oder Start: nichts wird installiert, der Fehler steht im Protokoll und im Status; die alte
  Version läuft weiter.

**Einstellungen:** neuer einklappbarer Abschnitt „Wartung“ im Einstellungsdialog: „Automatisch nach Updates suchen“ (an),
„Automatisch installieren“ (aus) mit Zeitfenster von/bis. Konfig: `[updates] check, auto_install, window_start,
window_end`; Standardwerte werden nicht in die Datei geschrieben.

**Veröffentlichung:** `dev/release_client.py sign` signiert auch `intercom-gateway-<v>-setup.exe` (derselbe Schlüssel);
Release auf GitHub mit Tag `gateway-v<Version>`. Die erste Version mit Updater (0.4.0) muss auf bestehenden Gateways einmal
von Hand installiert werden.

## Dem Bauenden überlassen

Dateiaufteilung, Namen der Steuerkanal-Aufrufe, Aufbau der Update-Leiste im Fenster (analog Client), Tests.

## Meine eigenen Entscheidungen (bitte gegenlesen)

Update-Logik im Dienst; Suchintervall 6 h; Fenster 03:00–05:00; keine Bedingung an die Leitungen im Fenster; gemeinsamer
Update-Code für Client und Gateway statt Kopie; Version 0.4.0.

## Zurückgestellt: Statusmeldung

Ein Gateway kann sich bei Uptime Kuma kein Token selbst anlegen (Monitore legt nur ein Admin an). Bevorzugte spätere
Lösung (Variante A): das Gateway meldet sich mit seiner vorhandenen Leitungs-Anmeldung jede Minute an eine neue
Manager-Adresse (mit selbst erzeugter Gateway-ID); der Manager führt die Liste im Arbeitsspeicher, eine öffentliche
Zustandsadresse („alles gut“ / „n Gateways fehlen“, ohne Namen) wird von **einem** Kuma-Monitor überwacht, Details gibt
es für Super-Admins. Aufwand: neuer Manager-Code mit eigenem Deploy. Alternative (Anmeldedienst, der Kuma-Monitore
anlegt) verworfen: Kuma hat keine saubere Schnittstelle und der Dienst bräuchte das Kuma-Admin-Passwort.
