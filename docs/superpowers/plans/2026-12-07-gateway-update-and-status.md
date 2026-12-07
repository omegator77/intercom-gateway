# Gateway: Update über GitHub (Over the Air) – Umsetzungsplan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Der Gateway-Hintergrunddienst sucht Updates auf GitHub (signiert, wie der Client) und installiert sie auf Wunsch von Hand oder im Zeitfenster von selbst.

**Architecture:** Die Prüf- und Download-Logik des Clients wird in ein gemeinsames Modul `gateway/update_core.py` gezogen (je Produkt parametrisiert), der Client behält seine Schnittstelle. Der Dienst (`gateway run`) bekommt eine Hintergrundaufgabe (`UpdateService`), stellt den Update-Stand im Steuerkanal bereit und nimmt dort den Installationsbefehl an. Das Fenster zeigt eine Update-Leiste und einen Einstellungsabschnitt „Wartung“.

**Tech Stack:** Python 3.11, asyncio, httpx, cryptography (Ed25519), PySide6, pytest, Inno Setup, PyInstaller.

**Spec:** `docs/superpowers/specs/2026-12-07-gateway-update-and-status-design.md` (die Statusmeldung darin ist zurückgestellt und nicht Teil dieses Plans)

## Global Constraints

- Gleiche Prüfung wie der Client: Ed25519-Signatur der `SHA256SUMS.txt`, Prüfsumme des Installers, nur https zu `api.github.com`, `github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`, Größenlimits wie bisher.
- Repo `omegator77/intercom-gateway`; Tag `gateway-v<Version>`; Dateien `intercom-gateway-<Version>-setup.exe`, `SHA256SUMS.txt`, `SHA256SUMS.txt.sig`; derselbe Signaturschlüssel (`PUBLIC_KEY`) wie beim Client.
- Standardwerte: `[updates] check = true, auto_install = false, window_start = "03:00", window_end = "05:00"`. Standardwerte werden nicht in die Datei geschrieben.
- Suche 60 s nach Start, dann alle 6 h.
- Stiller Installer: `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`.
- Texte im Fenster auf Deutsch, Protokoll und Code-Kommentare auf Englisch wie bisher.
- Version 0.4.0 (`gateway/__init__.py`, `pyproject.toml`).
- Nichts wird committet oder gepusht, bevor der Nutzer es sagt; die Commit-Schritte unten sind lokal.

## Review Focus

- Zeitfenster über Mitternacht (`22:00`–`02:00`) und `start == end` (leeres Fenster = nie): Verhalten wie ein Mensch es erwartet.
- `check = false`: keinerlei Verbindung zu GitHub, auch nicht durch die Automatik.
- Installer lässt sich nicht starten oder die geladene Datei fehlt: Zustand `error`, das Gateway läuft weiter, die nächste Suche versucht es neu.
- Zweimal „Installieren“ (Klick im Fenster und Automatik gleichzeitig): der Installer startet genau einmal.
- Fehler in `[updates]` der Konfiguration (`window_start = "25:99"`) ergeben eine lesbare `ConfigError`-Meldung.
- Ein Dienst einer älteren Version (Status ohne `update`-Schlüssel) lässt das neue Fenster nicht abstürzen.

---

### Task 1: Gemeinsamer Update-Kern

**Files:**
- Create: `gateway/update_core.py`
- Modify: `intercom_client/updates.py` (wird dünner Aufsatz), `tests/test_client_updates.py` (eine Zeile, siehe Schritt 3)
- Test: `tests/test_update_core.py`

**Interfaces:**
- Produces (alle in `gateway/update_core.py`):
  - `@dataclass(frozen=True) class Product: repo: str; tag_prefix: str; installer_template: str; user_agent: str` (`installer_template` z. B. `"intercom-gateway-{version}-setup.exe"`).
  - `GATEWAY = Product("omegator77/intercom-gateway", "gateway-v", "intercom-gateway-{version}-setup.exe", "intercom-gateway-update-check")` und `CLIENT = Product("omegator77/intercom-gateway", "client-v", "intercom-client-{version}-setup.exe", "intercom-client-update-check")`.
  - `latest_release(product: Product, current_version: str, client: httpx.Client | None = None) -> UpdateInfo | None`, `download_update(info, progress=None, *, public_key=None, client=None, dest_dir=None) -> Path`, `UpdateError`, `UpdateInfo` (Felder unverändert), `parse_version`, `is_newer`, `verify_signature`, `expected_checksum`, `PUBLIC_KEY`, `ALLOWED_HOSTS`, `MAX_INSTALLER_BYTES`, `MAX_SMALL_BYTES`.
- Produces (in `intercom_client/updates.py`): dieselben öffentlichen Namen wie heute; `latest_release(current_version, client=None)` ruft den Kern mit `CLIENT` auf. Alles andere wird aus dem Kern re-exportiert.

- [ ] **Step 1: Failing test** `tests/test_update_core.py::test_gateway_release_is_found_by_its_own_tag_and_the_client_ignores_it` – ein gemocktes GitHub (wie `serving()` in `tests/test_client_updates.py`) liefert ein Release `gateway-v0.4.1` mit den drei Dateien. Erwartung: `latest_release(GATEWAY, "0.4.0")` liefert Version `0.4.1` und Installername `intercom-gateway-0.4.1-setup.exe`; `latest_release(CLIENT, "0.1.0")` liefert `None`; mit `client-v0.2.0` daneben bleibt jedes Produkt bei seinem Tag.
- [ ] **Step 2:** `.venv\Scripts\python.exe -m pytest tests/test_update_core.py -q` → schlägt fehl (Modul fehlt).
- [ ] **Step 3: Kern anlegen.** Inhalt von `intercom_client/updates.py` nach `gateway/update_core.py` verschieben; Konstanten `TAG_PREFIX`, `RELEASES_URL`, `USER_AGENT` entfallen zugunsten von `Product` (`RELEASES_URL = f"https://api.github.com/repos/{product.repo}/releases"`, `_get` bekommt `user_agent`). `intercom_client/updates.py` re-exportiert die Namen und bindet `latest_release` an `CLIENT`. In `tests/test_client_updates.py` zielt `monkeypatch.setattr(updates, "MAX_INSTALLER_BYTES", 1000)` jetzt auf `gateway.update_core` (Import oben ergänzen); alle anderen Zeilen bleiben unverändert.
- [ ] **Step 4:** `pytest tests/test_update_core.py tests/test_client_updates.py tests/test_client_ui_updates.py -q` → grün.
- [ ] **Step 5: Commit** `refactor: share the signed-update code between client and gateway`.

---

### Task 2: Konfiguration `[updates]`

**Files:**
- Modify: `gateway/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class UpdatesCfg: check: bool = True; auto_install: bool = False; window_start: str = "03:00"; window_end: str = "05:00"`; `Config.updates: UpdatesCfg = UpdatesCfg()` (nach `debug`); `def in_window(now: datetime.time, start: str, end: str) -> bool` (halboffen `[start, end)`, über Mitternacht gültig, `start == end` → immer `False`).

- [ ] **Step 1: Tests** in `tests/test_config.py`: Standardwerte bei fehlendem Abschnitt; gültige Werte werden gelesen; `window_start = "25:99"`, `"3:00"`, `check = "yes"` → `ConfigError` mit dem Namen des Feldes; `in_window(time(3,0), "03:00", "05:00")` wahr, `time(5,0)` falsch, `time(23,30)` mit `"22:00"–"02:00"` wahr, `time(3,0)` dort falsch, `start == end` immer falsch.
- [ ] **Step 2:** Tests laufen lassen → fehlschlagen.
- [ ] **Step 3: Implement** Parser in `parse_config` (Format `HH:MM` per `re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", …)`, Bool-Felder streng wie bei `stereo`) und `in_window`.
- [ ] **Step 4:** `pytest tests/test_config.py -q` → grün.
- [ ] **Step 5: Commit** `feat(gateway): config for updates`.

---

### Task 3: Update-Dienst im Hintergrund

**Files:**
- Create: `gateway/updater.py`
- Test: `tests/test_updater.py`

**Interfaces:**
- Consumes: `update_core` (Task 1), `UpdatesCfg`/`in_window` (Task 2), `gateway.__version__`.
- Produces: `class UpdateService` mit
  - `__init__(self, cfg: UpdatesCfg, home: Path, current_version: str, *, product=GATEWAY, launch: Callable[[Path], None] | None = None, now: Callable[[], datetime] = datetime.now, check_every_s: float = 6*3600, first_check_s: float = 60.0, public_key: str | None = None, client_factory: Callable[[], httpx.Client] | None = None)`;
  - `def state(self) -> dict` → `{"state": "none"|"available"|"downloading"|"ready"|"error", "version": str|None, "notes": str, "error": str}`; `version` ist gesetzt ab `available`;
  - `async def run(self, on_install: Callable[[], None]) -> None` – wartet `first_check_s`, sucht, lädt bei Fund sofort herunter (`downloading` → `ready`), schläft `check_every_s`; jede Minute prüft eine zweite Schleife `auto_install and state == "ready" and in_window(now().time(), …)` und ruft dann `install()`; kehrt sofort zurück, wenn `not cfg.check`; blockierende httpx-Aufrufe laufen über `asyncio.to_thread`;
  - `def install(self) -> bool` – `True`, wenn der Installer gestartet wurde; `False` (Zustand unverändert), wenn nichts `ready` ist oder schon ein Start läuft (Sperre, genau einmal); bei Fehler beim Start Zustand `error`; nach erfolgreichem Start wird `on_install()` aufgerufen (der Dienst beendet sich).
  - Standard-`launch`: `subprocess.Popen([str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], close_fds=True, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)` (Konstanten wie in `gateway/launcher.py`).

- [ ] **Step 1: Tests** (gemocktes GitHub aus Task 1, `launch` als Spion, `first_check_s=0`, eigene `now`-Uhr, `public_key=` Testschlüssel): Fund → Zustand erreicht `ready`, Installer liegt unter `home/updates/`; kein neueres Release → `none`; falsche Signatur → `error`, nichts im Ordner; `check=False` → `run` kehrt zurück und `client_factory` wird nie aufgerufen; `auto_install=False` und Fenster offen → `launch` nicht aufgerufen; `auto_install=True` und `now` 03:30 → `launch` einmal mit dem Installerpfad, `on_install` einmal; `now` 12:00 → nicht; zwei `install()`-Aufrufe nacheinander/parallel → `launch` genau einmal; `launch` wirft `OSError` → Zustand `error`, `install()` gibt `False`; Installer-Datei vorher gelöscht → `error`.
- [ ] **Step 2:** Tests laufen lassen → fehlschlagen.
- [ ] **Step 3: Implement** `UpdateService` wie beschrieben; `download_update(info, dest_dir=home/"updates")`; alte Dateien in `updates/` beim Start löschen, damit der Ordner nicht wächst.
- [ ] **Step 4:** `pytest tests/test_updater.py -q` → grün.
- [ ] **Step 5: Commit** `feat(gateway): the service looks for, downloads and installs signed updates`.

---

### Task 4: Steuerkanal und Dienst verdrahten

**Files:**
- Modify: `gateway/control.py`, `gateway/__main__.py`
- Test: `tests/test_control.py`

**Interfaces:**
- Consumes: `UpdateService.state()/install()/run()` (Task 3), `cfg.updates`.
- Produces:
  - `ControlServer.__init__(..., install_update: Callable[[], bool] | None = None)`; neue Route `POST /update/install` → `202 {"installing": true}` wenn der Callback `True` liefert, sonst `409 {"error": "no update ready"}`; ohne Callback `404`.
  - `def request_update_install(info: dict, timeout: float = 5.0) -> bool` (Client-Seite in `control.py`; `False` bei 409).
  - `full_status()` in `cmd_run` enthält zusätzlich `"update": updater.state()`.

- [ ] **Step 1: Tests** in `tests/test_control.py`: `POST /update/install` mit falschem Token → 401 und Callback nicht aufgerufen; mit Token und Callback `True` → 202 und aufgerufen; Callback `False` → 409 und `request_update_install` gibt `False`; ohne Callback → 404; der Status liefert weiter, was der `status`-Callback liefert.
- [ ] **Step 2:** Tests laufen lassen → fehlschlagen.
- [ ] **Step 3: Implement** Route und Client-Funktion. In `cmd_run`: `updater = UpdateService(cfg.updates, home, __version__)`; `full_status` ergänzt `update`; `control = ControlServer(..., install_update=updater.install)`; Hintergrundaufgabe `asyncio.ensure_future(updater.run(on_install=stop_all))`, im `finally` wie `reporter` abgebrochen; `stop_all` = `[w.stop() for w in workers]` über `loop.call_soon_threadsafe`.
- [ ] **Step 4:** `pytest tests/test_control.py tests/test_updater.py -q`, danach `pytest -q` → grün.
- [ ] **Step 5: Commit** `feat(gateway): wire the update service into the running gateway`.

---

### Task 5: Fenster – Update-Leiste und Abschnitt „Wartung“

**Files:**
- Modify: `gateway/ui/window.py`, `gateway/ui/settings.py`
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: Status-Schlüssel `update` (Task 4), `request_update_install` (Task 4), `tomlio` (Rohdaten).
- Produces: in `gateway/ui/window.py` eine `UpdateBar(QFrame)` nach Vorbild `intercom_client/ui/window.py:323` (Signal `install_clicked`, Methode `show_state(update: dict | None, installed: str)`); sichtbar bei `available`/`downloading` (nur Text, Knopf aus), `ready` (Knopf „Jetzt installieren“, „Später“ blendet bis zum nächsten Zustandswechsel aus), `error` (rote Zeile mit Meldung); in `SettingsDialog` ein einklappbarer Abschnitt „Wartung“ (`CollapsibleBox`) mit: Häkchen „Automatisch nach Updates suchen“ (an); Häkchen „Automatisch installieren“ (aus) und zwei Zeitfelder „von“/„bis“ (`QTimeEdit`, `HH:mm`), nur bedienbar wenn „automatisch installieren“ an ist; Hinweis „Gilt ab dem nächsten Start des Gateways.“

- [ ] **Step 1: Tests** in `tests/test_ui.py` (Muster der vorhandenen Fenstertests, offscreen): Status mit `update.state == "ready"` → Leiste sichtbar, Knopf aktiv; Klick fragt nach (Dialog gepatcht auf Ja) und ruft `request_update_install`; `downloading` → Knopf aus; kein `update`-Schlüssel (alter Dienst) → Leiste verborgen; Einstellungen: Standardwerte schreiben **nichts** in die Datei (`raw` hat nach „Speichern“ keinen `updates`-Abschnitt); abweichende Werte (`auto_install` an, Fenster 22:00–02:00) landen als `raw["updates"] = {"auto_install": True, "window_start": "22:00", "window_end": "02:00"}`; „Automatisch suchen“ aus → `{"check": False}`; der Abschnitt ist eingeklappt, wenn alles Standard ist, sonst offen.
- [ ] **Step 2:** Tests laufen lassen → fehlschlagen.
- [ ] **Step 3: Implement** die Leiste (in `MainWindow._render` aus `self._last_status.get("update")`; Installieren in einem Thread über das `_run_action`-Muster, Fehler ins vorhandene `banner`) und den Abschnitt (Werte beim Speichern nur schreiben, wenn sie vom Standard abweichen; leere Tabelle entfernen).
- [ ] **Step 4:** `pytest tests/test_ui.py -q` → grün; Fenster und Dialog offscreen rendern und die Leiste und den Abschnitt als Bild prüfen.
- [ ] **Step 5: Commit** `feat(gateway): update bar and a "Wartung" section in the settings`.

---

### Task 6: Installer, Release-Werkzeug, Version, Doku

**Files:**
- Modify: `packaging/installer.iss`, `dev/release_client.py`, `gateway/__init__.py`, `pyproject.toml`, `README.md`
- Test: `tests/test_update_core.py` (Release-Werkzeug-Test)

**Interfaces:**
- Produces: `dev/release_client.py sign` akzeptiert zusätzlich `intercom-gateway-<v>-setup.exe` und nennt dann den Tag `gateway-v<v>`; der Installer startet die App nach stiller Installation wieder; Version `0.4.0`; `cryptography>=42` in `dependencies`.

- [ ] **Step 1: Test:** Das Werkzeug signiert `intercom-gateway-0.4.0-setup.exe`, die Ausgabe nennt `gateway-v0.4.0`, und `update_core.verify_signature` akzeptiert das Ergebnis; ein Installer mit anderem Namen wird weiter mit Rückgabewert 1 abgelehnt (Muster: `test_the_release_tool_signs_what_the_client_then_accepts`).
- [ ] **Step 2:** Test laufen lassen → fehlschlagen.
- [ ] **Step 3: Implement:** Regex in `sign` auf `intercom-(client|gateway)-…`, Tag-Präfix aus dem Namen; in `installer.iss` unter `[Run]` einen zweiten Eintrag `Filename: "{app}\IntercomGateway.exe"; Flags: nowait; Check: WizardSilent` (der vorhandene mit `skipifsilent` bleibt für die normale Installation); Version und Abhängigkeit setzen; README-Abschnitt „Updates“: Konfigurationsschlüssel, Release-Ablauf (`release_client.py sign`, Tag `gateway-v<Version>`, drei Dateien hochladen), dass 0.4.0 einmal von Hand installiert werden muss.
- [ ] **Step 4:** `pytest -q` komplett → grün; `.\build.ps1` → Installer `dist\installer\intercom-gateway-0.4.0-setup.exe` entsteht, der Smoke-Test des Skripts meldet `0.4.0`.
- [ ] **Step 5: Commit** `build: gateway 0.4.0 with over-the-air updates`.

---

### Task 7: Prüfung am echten Programm (keine Codeänderung)

- [ ] **Step 1:** Gebautes Gateway 0.4.0 im Testmodus (`synthetic`) starten; Fenster öffnen, Einstellungen „Wartung“ ansehen und speichern.
- [ ] **Step 2:** Update-Weg: Installer 0.4.1 (nur zum Test, Version kurz anheben) bauen, signieren und als Release `gateway-v0.4.1` bereitstellen **erst auf ausdrückliche Freigabe des Nutzers**; dann prüfen: Leiste erscheint, „Jetzt installieren“ trennt, installiert und startet das Gateway wieder; danach die Automatik mit einem Fenster „jetzt ± 2 Minuten“. Das Test-Release anschließend löschen.
- [ ] **Step 3:** Dem Nutzer berichten, was geprüft wurde und was nicht; Push auf GitHub nur auf seine Anweisung.
