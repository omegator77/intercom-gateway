"""Settings: server, audio mode and the list of lines; one dialog per line. Writes the same TOML file the
CLI reads. Passwords go to the Windows Credential Manager, never into the file."""
from __future__ import annotations

import asyncio
import copy
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import Qt, QTime, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QScrollArea, QSpinBox, QTimeEdit, QVBoxLayout, QWidget)

from .. import credentials, tomlio
from ..auth import LoginError
from ..lines import AvailableLine, LinesError, fetch_available_lines
from . import devices
from .collapsible import CollapsibleBox
from .style import muted

LINE_URL = re.compile(r"/production(?:-calls)?/production/(\d+)/line/(\d+)")


@dataclass
class Entry:
    """One line in the settings list plus what the file does not hold: a password typed this session and the
    (server, account) it was stored under before, so a rename can carry the stored password along."""
    line: dict
    new_password: str | None = None
    orig_key: tuple[str, str] = field(default=("", ""))


def parse_channels(text: str) -> list[int]:
    """'1' -> [0], '1, 2' -> [0, 1] (the UI counts from 1, the file from 0)."""
    parts = [p for p in re.split(r"[,\s;]+", text.strip()) if p]
    if not parts or not all(p.isdigit() and int(p) >= 1 for p in parts):
        raise ValueError("Kanäle als Zahlen ab 1 angeben, z. B. „1“ oder „1, 2“.")
    return sorted({int(p) - 1 for p in parts})


def channels_text(chans: list[int] | None, default: str) -> str:
    return ", ".join(str(c + 1) for c in chans) if chans else default


class DeviceCombo(QComboBox):
    NONE = "— keins —"

    def __init__(self, names: list[tuple[str, int]], current: str | None) -> None:
        super().__init__()
        self.setEditable(True)
        self.setMinimumWidth(280)
        self.addItem(self.NONE, "")
        for name, ch in names:
            self.addItem(f"{name}  ({ch} Kanäle)", name)
        if current and self.findData(current) < 0:  # configured device not present right now: keep it visible
            self.addItem(f"{current}  (nicht gefunden)", current)
        self.setCurrentIndex(max(0, self.findData(current or "")))

    def value(self) -> str:
        text = self.currentText().strip()
        idx = self.currentIndex()
        if idx >= 0 and text == self.itemText(idx):
            return self.itemData(idx) or ""
        return "" if text == self.NONE else text  # typed by hand: a name fragment is fine, the gateway matches it


class LineDialog(QDialog):
    loginResult = Signal(str, bool)
    linesLoaded = Signal(object)  # list[AvailableLine]

    def __init__(self, line: dict, server_url: str, backend: str, inputs, outputs, stored_pw: bool,
                 parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Leitung")
        self._orig = copy.deepcopy(line)
        self._server_url = server_url
        self._stored_pw = stored_pw
        self.new_password: str | None = None
        self.result_line: dict | None = None

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.name = QLineEdit(line.get("name", ""))
        self.name.setPlaceholderText("z. B. Regie")
        self._auto_name = ""  # the name taken from the list, so a later pick may replace it but never a typed one
        self.link = QLineEdit()
        self.link.setPlaceholderText("Link der Leitung einfügen, z. B. …/production/4/line/1")
        self.prod = QLineEdit(str(line.get("production_id", "")))
        self.line_id = QLineEdit(str(line.get("line_id", "")))
        self.link.textChanged.connect(self._from_link)
        ids = QHBoxLayout()
        ids.addWidget(QLabel("Produktion"))
        ids.addWidget(self.prod)
        ids.addWidget(QLabel("Leitung"))
        ids.addWidget(self.line_id)
        self.line_pick = QComboBox()
        self.line_pick.setMinimumWidth(320)
        self.line_pick.currentIndexChanged.connect(self._picked)
        self._fill_line_pick([])
        self.btn_manual = QPushButton("Manuell eintragen …")
        self.btn_manual.setCheckable(True)
        self.manual = QWidget()
        manual_form = QFormLayout(self.manual)
        manual_form.setContentsMargins(0, 0, 0, 0)
        manual_form.addRow("Link", self.link)
        manual_form.addRow("", ids)
        self.manual.setVisible(False)
        self.btn_manual.toggled.connect(self.manual.setVisible)
        self.user = QLineEdit(line.get("username", ""))
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        if line.get("password_env"):
            self.pw.setPlaceholderText(f"aus Umgebungsvariable {line['password_env']} — leer lassen")
        elif line.get("password"):
            self.pw.setPlaceholderText("steht im Klartext in der Datei — hier neu eingeben, um es sicher zu speichern")
        elif stored_pw:
            self.pw.setPlaceholderText("gespeichert — leer lassen, um es zu behalten")
        else:
            self.pw.setPlaceholderText("Passwort dieses Benutzers")
        test_row = QHBoxLayout()
        self.btn_test = QPushButton("Anmelden und Leitungen laden")
        self.test_result = QLabel()
        self.test_result.setWordWrap(True)
        test_row.addWidget(self.btn_test)
        test_row.addWidget(self.test_result, 1)
        self.btn_test.clicked.connect(self._test_login)
        self.loginResult.connect(self._show_login)
        self.linesLoaded.connect(self._show_lines)
        form.addRow("Benutzer", self.user)
        form.addRow("Passwort", self.pw)
        form.addRow("", test_row)
        form.addRow("Leitung", self.line_pick)
        form.addRow("Name", self.name)
        form.addRow("", self.btn_manual)
        form.addRow(self.manual)

        self.synthetic = backend == "synthetic"
        # Device and channels are what every line needs; the rest hides under "Erweitert" unless the line uses it.
        self.in_dev = DeviceCombo(inputs, line.get("input_device"))
        self.in_ch = QLineEdit(channels_text(line.get("input_channels"), "1"))
        self.in_ch.setToolTip("Mehrere Kanäle werden zu Mono gemischt — außer bei „Stereo senden“")
        self.in_gain = _gain_spin(line.get("in_gain_db", 0.0))
        self.stereo = QCheckBox("Stereo senden (genau zwei Kanäle, z. B. „1, 2“)")
        self.stereo.setChecked(bool(line.get("stereo", False)))
        self.opus_mode = QComboBox()
        self.opus_mode.addItem("Sprache", "voip")
        self.opus_mode.addItem("Musik / Programmton", "audio")
        self.opus_mode.setCurrentIndex(max(0, self.opus_mode.findData(line.get("opus_mode", "voip"))))
        self.opus_mode.setToolTip("„Musik / Programmton“ lässt den Klang unverändert, „Sprache“ ist auf Stimmen getrimmt")
        self.opus_kbps = QSpinBox()
        self.opus_kbps.setRange(16, 256)
        self.opus_kbps.setSingleStep(16)
        self.opus_kbps.setSuffix(" kbit/s")
        self.opus_kbps.setValue(int(line.get("opus_bitrate_kbps", 96)))
        self.opus_kbps.setToolTip("Mehr = besserer Klang. 96 ist die bisherige Einstellung; für Programmton z. B. 128")
        self.limiter = QCheckBox("Weicher Begrenzer (statt hartem Übersteuern, gilt für Ein- und Ausgang)")
        self.limiter.setChecked(bool(line.get("limiter", True)))

        adv_in_form = QFormLayout()
        adv_in_form.setContentsMargins(0, 0, 0, 0)
        adv_in_form.addRow("", self.stereo)
        adv_in_form.addRow("Verstärkung", self.in_gain)
        adv_in_form.addRow("Klang optimiert für", self.opus_mode)
        adv_in_form.addRow("Datenrate", self.opus_kbps)
        adv_in_form.addRow("", self.limiter)
        adv_in_used = (self.stereo.isChecked() or self.in_gain.value() != 0 or not self.limiter.isChecked()
                       or self.opus_mode.currentData() != "voip" or self.opus_kbps.value() != 96)
        self.adv_in = CollapsibleBox("Erweitert", _wrap(adv_in_form), expanded=adv_in_used)
        f_in = QFormLayout()
        f_in.setContentsMargins(0, 0, 0, 0)
        f_in.addRow("Gerät", self.in_dev)
        f_in.addRow("Kanäle", self.in_ch)
        in_body = _wrap(f_in)
        in_body.layout().addWidget(self.adv_in)
        self.sec_in = CollapsibleBox("Eingang — Audio aus dem Dante-Netz in die Leitung", in_body)

        self.out_dev = DeviceCombo(outputs, line.get("output_device"))
        self.out_ch = QLineEdit(channels_text(line.get("output_channels"), "1, 2"))
        self.out_ch.setToolTip("Die Leitung wird auf alle genannten Kanäle gelegt — Mono, außer bei „Stereo ausgeben“")
        self.out_gain = _gain_spin(line.get("out_gain_db", 0.0))
        self.stereo_out = QCheckBox("Stereo ausgeben (links/rechts bleiben getrennt, genau zwei Kanäle)")
        self.stereo_out.setChecked(bool(line.get("stereo_output", False)))
        self.playout = QSpinBox()
        self.playout.setRange(0, 500)
        self.playout.setSingleStep(10)
        self.playout.setSuffix(" ms")
        self.playout.setSpecialValueText("wie Standard")
        self.playout.setValue(int(line.get("playout_ms") or 0))
        self.playout.setToolTip("Größerer Puffer = stabiler bei schwankendem Netz, aber mehr Verzögerung. "
                                "Programm-Leitung z. B. 120 ms, Kommando-Leitung 40–60 ms.")
        adv_out_form = QFormLayout()
        adv_out_form.setContentsMargins(0, 0, 0, 0)
        adv_out_form.addRow("", self.stereo_out)
        adv_out_form.addRow("Verstärkung", self.out_gain)
        adv_out_form.addRow("Puffer", self.playout)
        adv_out_used = self.stereo_out.isChecked() or self.out_gain.value() != 0 or self.playout.value() != 0
        self.adv_out = CollapsibleBox("Erweitert", _wrap(adv_out_form), expanded=adv_out_used)
        f_out = QFormLayout()
        f_out.setContentsMargins(0, 0, 0, 0)
        f_out.addRow("Gerät", self.out_dev)
        f_out.addRow("Kanäle", self.out_ch)
        out_body = _wrap(f_out)
        out_body.layout().addWidget(self.adv_out)
        self.sec_out = CollapsibleBox("Ausgang — Audio der Leitung ins Dante-Netz", out_body)
        self._boxes = (self.sec_in, self.sec_out)  # not in the layout in test mode: without this reference Qt deletes them

        # folded, a section says what it holds
        for combo, chans, box, fallback in ((self.in_dev, self.in_ch, self.sec_in, "1"),
                                             (self.out_dev, self.out_ch, self.sec_out, "1, 2")):
            def refresh(*_, combo=combo, chans=chans, box=box, fallback=fallback) -> None:
                box.set_summary(f"{combo.value() or 'kein Gerät'}  ·  Kanäle {chans.text().strip() or fallback}")

            combo.currentTextChanged.connect(refresh)
            chans.textChanged.connect(refresh)
            refresh()

        self.tone = None
        extra = QVBoxLayout()
        if self.synthetic:
            self.tone = QDoubleSpinBox()
            self.tone.setRange(0, 8000)
            self.tone.setSuffix(" Hz")
            self.tone.setSpecialValueText("kein Testton")
            self.tone.setValue(float(line.get("tone_hz") or 0))
            f_t = QFormLayout()
            f_t.addRow("Testton (nur Testmodus)", self.tone)
            extra.addLayout(f_t)

        self.error = QLabel()
        self.error.setStyleSheet("color:#d0472f;")
        self.error.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Übernehmen")
        buttons.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        # The content scrolls, the buttons do not: on a small screen the dialog must never push them off the bottom.
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 6, 0)
        cl.setSpacing(10)
        cl.addLayout(form)
        if not self.synthetic:
            cl.addWidget(self.sec_in)
            cl.addWidget(self.sec_out)
        else:
            hint = QLabel("Testmodus: keine Soundkarte, die Leitung sendet einen Testton.")
            muted(hint)
            cl.addWidget(hint)
            cl.addLayout(extra)
        cl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(content)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addWidget(scroll, 1)
        lay.addWidget(self.error)
        lay.addWidget(buttons)
        self.setMinimumWidth(560)
        geo = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        want_h = content.sizeHint().height() + 110  # the error line, the buttons and the margins
        want_w = content.sizeHint().width() + 40  # and room for the scroll bar
        self.resize(max(self.minimumWidth(), min(want_w, int(geo.width() * 0.9))), min(want_h, int(geo.height() * 0.85)))

    def _from_link(self, text: str) -> None:
        m = LINE_URL.search(text)
        if m:
            self.prod.setText(m.group(1))
            self.line_id.setText(m.group(2))

    # -- login test

    def _typed_or_known_password(self) -> str | None:
        if self.pw.text():
            return self.pw.text()
        if self._orig.get("password"):
            return self._orig["password"]
        if self._orig.get("password_env"):
            import os

            return os.environ.get(self._orig["password_env"])
        return credentials.get_password(self._server_url, self._orig.get("username", "")) or \
            credentials.get_password(self._server_url, self.user.text().strip())

    def _test_login(self) -> None:
        user, pw, url = self.user.text().strip(), self._typed_or_known_password(), self._server_url.strip()
        if not url or not user or not pw:
            self._show_login("Server, Benutzer und Passwort werden zum Testen gebraucht.", False)
            return
        self.btn_test.setEnabled(False)
        self.test_result.setText("Melde an …")

        def work() -> None:
            try:
                found = asyncio.run(fetch_available_lines(url, user, pw))
            except (LoginError, LinesError) as e:
                self.loginResult.emit(str(e), False)
                return
            except Exception as e:
                self.loginResult.emit(f"{type(e).__name__}: {e}", False)
                return
            self.linesLoaded.emit(found)
            n = len(found)
            self.loginResult.emit(
                f"Angemeldet — {n} Leitung{'en' if n != 1 else ''} verfügbar." if n
                else "Angemeldet, aber diesem Benutzer ist keine Leitung zugewiesen.", True)

        threading.Thread(target=work, daemon=True).start()

    # -- line list

    def _fill_line_pick(self, lines: list[AvailableLine]) -> None:
        """Items carry (production_id, line_id, line_name). Without a list the only item is the configured line
        (or a hint); with one, the configured line stays selected, even if the account no longer offers it."""
        cur = (self.prod.text().strip(), self.line_id.text().strip())
        pick = self.line_pick
        pick.blockSignals(True)
        pick.clear()
        if not lines:
            if all(cur):
                pick.addItem(f"Produktion {cur[0]} / Leitung {cur[1]}  (aktuell)", (*cur, ""))
            else:
                pick.addItem("Erst anmelden, dann Leitung wählen …", None)
        else:
            pick.addItem("— Leitung wählen —", None)
            for ln in lines:
                pick.addItem(ln.label, (ln.production_id, ln.line_id, ln.line_name))
            if all(cur):
                for i in range(1, pick.count()):
                    if tuple(pick.itemData(i)[:2]) == cur:
                        pick.setCurrentIndex(i)
                        break
                else:
                    pick.insertItem(1, f"Produktion {cur[0]} / Leitung {cur[1]}  (nicht in der Liste)", (*cur, ""))
                    pick.setCurrentIndex(1)
        pick.blockSignals(False)

    def _show_lines(self, lines: list[AvailableLine]) -> None:
        self._fill_line_pick(lines)

    def _picked(self, index: int) -> None:
        data = self.line_pick.itemData(index)
        if not data:
            return
        prod, lid, name = data
        self.prod.setText(prod)
        self.line_id.setText(lid)
        if name and (not self.name.text().strip() or self.name.text() == self._auto_name):
            self.name.setText(name)
            self._auto_name = name

    def _show_login(self, msg: str, ok: bool) -> None:
        self.btn_test.setEnabled(True)
        self.test_result.setText(msg)
        self.test_result.setStyleSheet("color:#2e9d57;" if ok else "color:#d0472f;")

    # -- result

    def _accept(self) -> None:
        try:
            self.result_line = self._build()
        except ValueError as e:
            self.error.setText(str(e))
            return
        self.new_password = self.pw.text() or None
        self.accept()

    def _build(self) -> dict:
        name = self.name.text().strip()
        if not name:
            raise ValueError("Die Leitung braucht einen Namen.")
        prod, lid, user = self.prod.text().strip(), self.line_id.text().strip(), self.user.text().strip()
        if not prod or not lid:
            raise ValueError("Keine Leitung gewählt — erst anmelden und eine Leitung aus der Liste wählen "
                             "(oder unter „Manuell eintragen“ angeben).")
        if not user:
            raise ValueError("Der Benutzername fehlt.")
        line = copy.deepcopy(self._orig)
        line.update(name=name, production_id=prod, line_id=lid, username=user)
        if not self.synthetic:
            ind, outd = self.in_dev.value(), self.out_dev.value()
            if not ind and not outd:
                raise ValueError("Mindestens ein Gerät (Eingang oder Ausgang) auswählen.")
            for key, dev in (("input_device", ind), ("output_device", outd)):
                if dev:
                    line[key] = dev
                else:
                    line.pop(key, None)
            line["input_channels"] = parse_channels(self.in_ch.text() or ("1, 2" if self.stereo.isChecked() else "1"))
            if self.stereo.isChecked() and len(line["input_channels"]) != 2:
                raise ValueError("Für Stereo genau zwei Eingangskanäle angeben, z. B. „1, 2“.")
            line["output_channels"] = parse_channels(self.out_ch.text() or "1, 2")
            if self.stereo_out.isChecked() and len(line["output_channels"]) != 2:
                raise ValueError("Für Stereo-Ausgabe genau zwei Ausgangskanäle angeben, z. B. „1, 2“.")
        line["in_gain_db"] = round(self.in_gain.value(), 1)
        for key, value, default in (("stereo", self.stereo.isChecked(), False),
                                    ("stereo_output", self.stereo_out.isChecked(), False),
                                    ("limiter", self.limiter.isChecked(), True),
                                    ("playout_ms", self.playout.value(), 0),
                                    ("opus_mode", self.opus_mode.currentData(), "voip"),
                                    ("opus_bitrate_kbps", self.opus_kbps.value(), 96)):
            if value == default:
                line.pop(key, None)  # keep the file free of defaults
            else:
                line[key] = value
        line["out_gain_db"] = round(self.out_gain.value(), 1)
        if self.tone is not None:
            if self.tone.value() > 0:
                line["tone_hz"] = self.tone.value()
            else:
                line.pop("tone_hz", None)
        if self.pw.text():  # a newly typed password replaces any plaintext/env source
            line.pop("password", None)
            line.pop("password_env", None)
        return line


def _wrap(form: QFormLayout) -> QWidget:
    """A plain widget holding `form`, so the rows can fold as one piece."""
    w = QWidget()
    box = QVBoxLayout(w)
    box.setContentsMargins(0, 0, 0, 0)
    box.addLayout(form)
    return w


def _gain_spin(value) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(-40, 40)
    s.setDecimals(1)
    s.setSingleStep(0.5)
    s.setSuffix(" dB")
    s.setValue(float(value or 0.0))
    return s


class SettingsDialog(QDialog):
    def __init__(self, config_path: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Einstellungen")
        self.config_path = config_path
        self.raw = tomlio.load_raw(config_path)
        self.raw.setdefault("server", {"url": ""})
        self.raw.setdefault("audio", {"backend": "portaudio", "playout_ms": 60})
        url0 = self.raw["server"].get("url", "")
        self._entries = [Entry(copy.deepcopy(l), None, (url0, l.get("username", ""))) for l in self.raw.get("line", [])]
        self._inputs, self._outputs = devices.list_devices()

        form = QFormLayout()
        self.url = QLineEdit(self.raw["server"].get("url", ""))
        self.url.setPlaceholderText("https://intercom.example.com")
        self.mode = QComboBox()
        self.mode.addItem("Soundkarte (Dante Virtual Soundcard o. ä.)", "portaudio")
        self.mode.addItem("Testmodus ohne Soundkarte", "synthetic")
        self.mode.setCurrentIndex(max(0, self.mode.findData(self.raw["audio"].get("backend", "portaudio"))))
        self.playout = QSpinBox()
        self.playout.setRange(20, 500)
        self.playout.setSuffix(" ms")
        self.playout.setValue(int(self.raw["audio"].get("playout_ms", 60)))
        self.playout.setToolTip("Puffer vor der Wiedergabe: kleiner = weniger Verzögerung, größer = robuster")
        form.addRow("Server", self.url)
        form.addRow("Audio", self.mode)
        form.addRow("Puffer", self.playout)

        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _: self._edit())
        self.btn_add = QPushButton("Hinzufügen …")
        self.btn_edit = QPushButton("Bearbeiten …")
        self.btn_del = QPushButton("Entfernen")
        self.btn_refresh = QPushButton("Geräte neu einlesen")
        self.btn_add.clicked.connect(self._add)
        self.btn_edit.clicked.connect(self._edit)
        self.btn_del.clicked.connect(self._remove)
        self.btn_refresh.clicked.connect(self._refresh_devices)
        side = QVBoxLayout()
        for b in (self.btn_add, self.btn_edit, self.btn_del):
            side.addWidget(b)
        side.addStretch(1)
        side.addWidget(self.btn_refresh)
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(side)

        self._build_maintenance()

        self.error = QLabel()
        self.error.setStyleSheet("color:#d0472f;")
        self.error.setWordWrap(True)
        self.note = QLabel("Das Häkchen schaltet eine Leitung ein oder aus. Änderungen gelten ab dem nächsten Start.")
        muted(self.note)
        self.note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Speichern")
        buttons.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addLayout(form)
        lay.addWidget(QLabel("Leitungen"))
        lay.addLayout(row, 1)
        lay.addWidget(self.updates_box)
        lay.addWidget(self.note)
        lay.addWidget(self.error)
        lay.addWidget(buttons)
        avail = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry().height()
        self.resize(620, min(480, int(avail * 0.85)))
        self._fill_list()

    UPDATE_DEFAULTS = {"check": True, "auto_install": False, "window_start": "03:00", "window_end": "05:00"}

    def _build_maintenance(self) -> None:
        """Updates: look for them, and whether and when the gateway may install one by itself."""
        raw = {**self.UPDATE_DEFAULTS, **(self.raw.get("updates") or {})}

        def clock(text: str, default: str) -> QTime:
            t = QTime.fromString(str(text), "HH:mm")
            return t if t.isValid() else QTime.fromString(default, "HH:mm")

        self.upd_check = QCheckBox("Automatisch nach Updates suchen")
        self.upd_check.setChecked(bool(raw["check"]))
        self.upd_auto = QCheckBox("Automatisch installieren, nur im Zeitfenster")
        self.upd_auto.setChecked(bool(raw["auto_install"]))
        self.upd_auto.setToolTip("Das Gateway installiert eine neue Version von selbst. Dabei werden die Leitungen für etwa "
                                 "eine halbe Minute getrennt.")
        self.upd_from = QTimeEdit(clock(raw["window_start"], "03:00"))
        self.upd_to = QTimeEdit(clock(raw["window_end"], "05:00"))
        for t in (self.upd_from, self.upd_to):
            t.setDisplayFormat("HH:mm")
        window = QHBoxLayout()
        window.addWidget(QLabel("Zeitfenster von"))
        window.addWidget(self.upd_from)
        window.addWidget(QLabel("bis"))
        window.addWidget(self.upd_to)
        window.addStretch(1)
        hint = QLabel("Ohne Häkchen installiert das Gateway nie von selbst; das Fenster bietet das Update dann an. "
                      "Gilt ab dem nächsten Start des Gateways.")
        muted(hint)
        hint.setWordWrap(True)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        for w in (self.upd_check, self.upd_auto):
            col.addWidget(w)
        col.addLayout(window)
        col.addWidget(hint)
        changed = raw != self.UPDATE_DEFAULTS
        self.updates_box = CollapsibleBox("Wartung", body, expanded=changed)
        self.upd_check.toggled.connect(self._sync_maintenance)
        self.upd_auto.toggled.connect(self._sync_maintenance)
        self._sync_maintenance()

    def _sync_maintenance(self, *_) -> None:
        self.upd_auto.setEnabled(self.upd_check.isChecked())
        window = self.upd_check.isChecked() and self.upd_auto.isChecked()
        self.upd_from.setEnabled(window)
        self.upd_to.setEnabled(window)
        self.updates_box.set_summary("Updates suchen: " + ("an" if self.upd_check.isChecked() else "aus")
                                     + " · automatisch installieren: " + ("an" if window else "aus"))

    def _maintenance_values(self) -> dict:
        """Only what differs from the defaults, so that the file stays tidy."""
        now = {"check": self.upd_check.isChecked(), "auto_install": self.upd_auto.isChecked(),
               "window_start": self.upd_from.time().toString("HH:mm"), "window_end": self.upd_to.time().toString("HH:mm")}
        return {k: v for k, v in now.items() if v != self.UPDATE_DEFAULTS[k]}

    def _fill_list(self, select: int = 0) -> None:
        self.list.clear()
        for e in self._entries:
            l = e.line
            it = QListWidgetItem(self._label(l))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if l.get("enabled", True) else Qt.Unchecked)
            self.list.addItem(it)
        if self._entries:
            self.list.setCurrentRow(min(select, len(self._entries) - 1))

    @staticmethod
    def _label(l: dict) -> str:
        dev = " · ".join(x for x in (l.get("input_device"), l.get("output_device")) if x)
        return f"{l.get('name', '?')}   —   Produktion {l.get('production_id')} / Leitung {l.get('line_id')}" + \
               (f"   —   {dev}" if dev else "")

    def _refresh_devices(self) -> None:
        devices.refresh()
        self._inputs, self._outputs = devices.list_devices()
        self.error.setText(f"{len(self._inputs)} Eingangs- und {len(self._outputs)} Ausgangsgeräte gefunden.")

    def _dialog(self, line: dict) -> LineDialog:
        url = self.url.text().strip().rstrip("/")
        stored = bool(credentials.get_password(url, line.get("username", ""))) if line.get("username") else False
        return LineDialog(line, url, self.mode.currentData(), self._inputs, self._outputs, stored, self)

    def _add(self) -> None:
        dlg = self._dialog({})
        if dlg.exec() == QDialog.Accepted:
            self._entries.append(Entry(dlg.result_line, dlg.new_password))
            self._fill_list(len(self._entries) - 1)

    def _edit(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        entry = self._entries[row]
        dlg = self._dialog(entry.line)
        if dlg.exec() == QDialog.Accepted:
            entry.line = dlg.result_line
            entry.new_password = dlg.new_password or entry.new_password
            self._fill_list(row)

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        name = self._entries[row].line.get("name", "")
        if QMessageBox.question(self, "Leitung entfernen", f"Leitung „{name}“ entfernen?") == QMessageBox.Yes:
            del self._entries[row]
            self._fill_list(row)

    def _save(self) -> None:
        url = self.url.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            self.error.setText("Die Server-Adresse muss mit http:// oder https:// beginnen.")
            return
        names = [e.line["name"] for e in self._entries]
        if len(set(names)) != len(names):
            self.error.setText("Zwei Leitungen heißen gleich — Namen müssen eindeutig sein.")
            return
        if not self._entries:
            self.error.setText("Mindestens eine Leitung einrichten.")
            return
        for i, e in enumerate(self._entries):
            if self.list.item(i).checkState() == Qt.Checked:
                e.line.pop("enabled", None)  # the default; keeps the file tidy
            else:
                e.line["enabled"] = False
        try:
            for e in self._entries:
                user = e.line["username"]
                old_url, old_user = e.orig_key
                if e.new_password:
                    credentials.set_password(url, user, e.new_password)
                elif (old_url, old_user) != (url, user) and old_user and not e.line.get("password_env")                         and not e.line.get("password"):
                    # server or account renamed: carry the stored password over to the new key
                    prev = credentials.get_password(old_url, old_user)
                    if prev and not credentials.get_password(url, user):
                        credentials.set_password(url, user, prev)
        except Exception as ex:
            self.error.setText(f"Das Passwort konnte nicht im Anmeldeinformationsspeicher abgelegt werden: {ex}")
            return
        self.raw["server"]["url"] = url
        self.raw["audio"]["backend"] = self.mode.currentData()
        self.raw["audio"]["playout_ms"] = self.playout.value()
        self.raw["line"] = [e.line for e in self._entries]
        updates = self._maintenance_values()
        if updates:
            self.raw["updates"] = updates
        else:
            self.raw.pop("updates", None)
        try:
            tomlio.save(self.config_path, self.raw)
        except Exception as e:
            self.error.setText(f"Speichern fehlgeschlagen: {e}")
            return
        self.accept()
