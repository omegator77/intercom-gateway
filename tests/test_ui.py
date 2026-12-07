"""UI tests, run offscreen. The start/stop test spawns a real detached gateway (against an unreachable server,
synthetic audio), so it covers the UI -> launcher -> process -> control channel -> UI loop."""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from gateway import tomlio  # noqa: E402
from gateway.control import find_running  # noqa: E402
from gateway.ui.settings import LINE_URL, DeviceCombo, parse_channels  # noqa: E402
from gateway.ui.window import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, seconds=0.0, until=None, timeout=15.0):
    end = time.monotonic() + (timeout if until else seconds)
    while time.monotonic() < end:
        app.processEvents()
        if until and until():
            return True
        time.sleep(0.02)
    return False


def write_cfg(path):
    tomlio.save(path, {
        "server": {"url": "http://127.0.0.1:9"},  # nothing listens here
        "audio": {"backend": "synthetic", "playout_ms": 60},
        "line": [{"name": "Regie", "production_id": "1", "line_id": "1", "username": "u", "password": "p"}],
    })


def test_parse_channels():
    assert parse_channels("1") == [0]
    assert parse_channels("2, 1") == [0, 1]
    for bad in ("", "0", "a", "1,-2"):
        with pytest.raises(ValueError):
            parse_channels(bad)


def test_line_link_is_parsed():
    m = LINE_URL.search("https://intercom.example.com/production-calls/production/4/line/1")
    assert m.groups() == ("4", "1")


def test_device_combo_value(app):
    c = DeviceCombo([("DVS Receive 1-2", 2)], "DVS Receive 9-10")  # configured device is absent right now
    assert c.value() == "DVS Receive 9-10"  # kept, not silently replaced
    c.setCurrentIndex(c.findData("DVS Receive 1-2"))
    assert c.value() == "DVS Receive 1-2"
    c.setCurrentIndex(0)
    assert c.value() == ""
    c.setEditText("DVS Receive 3")  # hand-typed fragment is passed through
    assert c.value() == "DVS Receive 3"


def test_stopped_window_shows_configured_lines(app, tmp_path):
    cfg = tmp_path / "gateway.toml"
    write_cfg(cfg)
    win = MainWindow(tmp_path, cfg)
    try:
        pump(app, 0.6)
        assert win.headline.text() == "Gateway gestoppt"
        assert list(win._cards) == ["Regie"]
        assert win.btn_start.isEnabled() and not win.btn_stop.isEnabled()
    finally:
        win.close()


def test_start_and_stop_through_the_window_and_gateway_outlives_it(app, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Yes)
    cfg = tmp_path / "gateway.toml"
    write_cfg(cfg)
    win = MainWindow(tmp_path, cfg)
    try:
        win.btn_start.click()
        assert pump(app, until=lambda: win._running and not win._busy), "gateway did not come up"
        assert win.headline.text() == "Gateway läuft"
        assert pump(app, until=lambda: win._cards["Regie"].pill.text() != "Aus", timeout=5)
        assert not win.btn_start.isEnabled() and win.btn_stop.isEnabled()
        pid = find_running(tmp_path)["pid"]

        win.close()  # closing the window must not stop the gateway
        time.sleep(1.0)
        assert find_running(tmp_path)["pid"] == pid

        win = MainWindow(tmp_path, cfg)  # a new window attaches to the running gateway
        assert pump(app, until=lambda: win._running)
        win.btn_stop.click()
        assert pump(app, until=lambda: not win._running and not win._busy), "gateway did not stop"
        assert find_running(tmp_path) is None
    finally:
        win.close()
        from gateway import launcher

        launcher.stop(tmp_path)  # never leave a stray process behind


def test_start_with_bad_config_shows_error_instead_of_spawning(app, tmp_path):
    cfg = tmp_path / "gateway.toml"
    tomlio.save(cfg, {"server": {"url": "nope"}, "audio": {"backend": "synthetic"},
                      "line": [{"name": "A", "production_id": "1", "line_id": "1", "username": "u", "password": "p"}]})
    win = MainWindow(tmp_path, cfg)
    try:
        win.btn_start.click()
        assert pump(app, until=lambda: not win._busy and win.banner.isVisibleTo(win), timeout=5)
        assert "http" in win.banner.text()
        assert find_running(tmp_path) is None
    finally:
        win.close()


def _dialog(line):
    from gateway.ui.settings import LineDialog

    return LineDialog(line, "http://127.0.0.1:9", "portaudio", [("DVS Receive 1-2", 2)], [("DVS Transmit 1-2", 2)],
                      stored_pw=True)


BASE_LINE = {"name": "PGM", "production_id": "1", "line_id": "1", "username": "u", "password": "p",
             "input_device": "DVS Receive 1-2"}


def test_line_dialog_shows_and_saves_stereo_and_opus_settings(app):
    d = _dialog({**BASE_LINE, "stereo": True, "input_channels": [0, 1], "opus_mode": "audio",
                 "opus_bitrate_kbps": 128})
    assert d.stereo.isChecked() and d.opus_mode.currentData() == "audio" and d.opus_kbps.value() == 128
    line = d._build()
    assert line["stereo"] is True and line["opus_mode"] == "audio" and line["opus_bitrate_kbps"] == 128
    assert line["input_channels"] == [0, 1]

    d.opus_mode.setCurrentIndex(d.opus_mode.findData("voip"))
    d.opus_kbps.setValue(96)
    d.stereo.setChecked(False)
    line = d._build()
    assert not {"stereo", "opus_mode", "opus_bitrate_kbps"} & set(line)  # defaults are not written to the file


def test_line_dialog_defaults_for_an_old_line_and_stereo_needs_two_channels(app):
    d = _dialog(BASE_LINE)
    assert not d.stereo.isChecked() and d.opus_mode.currentData() == "voip" and d.opus_kbps.value() == 96
    d.stereo.setChecked(True)
    d.in_ch.setText("1")
    with pytest.raises(ValueError, match="zwei"):
        d._build()
    d.in_ch.setText("1, 2")
    assert d._build()["stereo"] is True


def test_line_dialog_saves_stereo_output_limiter_and_buffer(app):
    d = _dialog({**BASE_LINE, "output_device": "DVS Transmit 1-2", "stereo_output": True,
                 "limiter": False, "playout_ms": 120})
    assert d.stereo_out.isChecked() and not d.limiter.isChecked() and d.playout.value() == 120
    line = d._build()
    assert line["stereo_output"] is True and line["limiter"] is False and line["playout_ms"] == 120

    d.stereo_out.setChecked(False)
    d.limiter.setChecked(True)
    d.playout.setValue(0)
    line = d._build()
    assert not {"stereo_output", "limiter", "playout_ms"} & set(line)  # defaults stay out of the file

    d.stereo_out.setChecked(True)
    d.out_ch.setText("1")
    with pytest.raises(ValueError, match="zwei"):
        d._build()


def test_line_card_shows_who_else_is_on_the_line_only_while_connected(app):
    from gateway.ui.window import LineCard

    card = LineCard("PGM")
    base = {"state": "connected", "uptime_s": 5, "in_dbfs": -60.0, "out_dbfs": -60.0, "audio": {},
            "production_id": "1", "line_id": "2", "username": "u"}
    card.show_status({**base, "participants": [{"name": "Anna", "active": True, "whip": False}]})
    assert not card.people.isHidden() and "Anna" in card.people.text()
    card.show_status({**base, "participants": None})  # unknown: nothing shown rather than something stale
    assert card.people.isHidden()
    card.show_status({**base, "state": "backoff", "participants": [{"name": "Anna", "active": True, "whip": False}]})
    assert card.people.isHidden()
    card.show_status({**base, "participants": []})
    assert "niemand" in card.people.text() and not card.people.isHidden()


# ---------------------------------------------------------------- line dialog: size and folding

def test_line_dialog_keeps_its_buttons_reachable_on_a_small_screen(app):
    from PySide6.QtWidgets import QDialogButtonBox, QScrollArea

    d = _dialog(dict(BASE_LINE))
    scroll = d.findChild(QScrollArea)
    buttons = d.findChild(QDialogButtonBox)
    assert scroll is not None and buttons is not None
    assert not scroll.isAncestorOf(buttons)  # the buttons stay put while the rest scrolls
    avail = (d.screen() or app.primaryScreen()).availableGeometry().height()
    assert d.height() <= int(avail * 0.85) + 1


def test_input_and_output_fold_and_say_what_they_hold_when_folded(app):
    d = _dialog({**BASE_LINE, "output_device": "DVS Transmit 1-2", "output_channels": [0, 1]})
    assert d.sec_in.is_expanded() and d.sec_out.is_expanded()
    assert d.sec_in.summary.isHidden()  # the summary only shows while folded

    d.sec_in.set_expanded(False)
    d.sec_out.set_expanded(False)
    assert d.sec_in.content.isHidden() and d.sec_out.content.isHidden()
    assert "DVS Receive 1-2" in d.sec_in.summary.text()
    assert "1" in d.sec_in.summary.text()
    assert "DVS Transmit 1-2" in d.sec_out.summary.text() and "1, 2" in d.sec_out.summary.text()
    # folded sections are still part of the line: nothing is lost on save
    d._accept()
    assert d.result_line["input_device"] == "DVS Receive 1-2"
    assert d.result_line["output_device"] == "DVS Transmit 1-2"


def test_rarely_used_settings_are_folded_unless_the_line_uses_them(app):
    plain = _dialog(dict(BASE_LINE))
    assert not plain.adv_in.is_expanded() and not plain.adv_out.is_expanded()

    used = _dialog({**BASE_LINE, "stereo": True, "input_channels": [0, 1], "stereo_output": True,
                    "output_channels": [0, 1], "output_device": "DVS Transmit 1-2", "out_gain_db": 3.0})
    assert used.adv_in.is_expanded() and used.adv_out.is_expanded()  # never hide what is switched on


# ---------------------------------------------------------------- updates

def quiet_window(home):
    """A window whose poller is stopped, so that only the status the test hands in is ever shown."""
    win = MainWindow(home, home / "gateway.toml")
    win.poller.shutdown()
    return win


def status_with(update, **extra):
    return {"pid": 1, "version": "0.4.0", "started_at": time.time(), "server": "http://x", "lines": [], "update": update, **extra}


def test_the_update_bar_follows_what_the_gateway_reports(app, tmp_path):
    win = quiet_window(tmp_path)
    try:
        assert win.update_bar.isHidden()
        win._on_status(status_with({"state": "none", "version": None, "notes": "", "error": ""}))
        assert win.update_bar.isHidden()
        win._on_status(status_with({"state": "downloading", "version": "0.4.1", "notes": "", "error": ""}))
        assert not win.update_bar.isHidden() and not win.update_bar.btn_install.isEnabled()
        assert "0.4.1" in win.update_bar.text.text()
        win._on_status(status_with({"state": "ready", "version": "0.4.1", "notes": "Neu: X", "error": ""}))
        assert not win.update_bar.isHidden() and win.update_bar.btn_install.isEnabled()
        win.update_bar.btn_later.click()  # later: gone until something changes
        assert win.update_bar.isHidden()
        win._on_status(status_with({"state": "ready", "version": "0.4.1", "notes": "Neu: X", "error": ""}))
        assert win.update_bar.isHidden()
        win._on_status(status_with({"state": "error", "version": "0.4.1", "notes": "", "error": "Signatur falsch"}))
        assert not win.update_bar.isHidden() and "Signatur falsch" in win.update_bar.text.text()
        assert not win.update_bar.btn_install.isVisibleTo(win.update_bar)
        win._on_status(None)  # gateway stopped: nothing to install into
        assert win.update_bar.isHidden()
    finally:
        win.close()


def test_a_gateway_of_an_older_version_without_update_information_does_not_break_the_window(app, tmp_path):
    win = quiet_window(tmp_path)
    try:
        data = status_with(None)
        del data["update"]
        win._on_status(data)
        assert win.update_bar.isHidden()
    finally:
        win.close()


def test_installing_asks_first_and_then_tells_the_gateway(app, tmp_path, monkeypatch):
    from gateway.ui import window as window_module
    calls = []
    monkeypatch.setattr(window_module, "read_control", lambda home: {"port": 1, "token": "t"})
    monkeypatch.setattr(window_module, "request_update_install", lambda info: calls.append(info) or True)
    win = quiet_window(tmp_path)
    try:
        win._on_status(status_with({"state": "ready", "version": "0.4.1", "notes": "", "error": ""}))
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
        win.update_bar.btn_install.click()
        assert calls == []  # declined
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        win.update_bar.btn_install.click()
        assert pump(app, until=lambda: calls and not win._busy) and len(calls) == 1
    finally:
        win.close()


def test_nothing_ready_when_installing_is_shown_as_a_message_not_a_crash(app, tmp_path, monkeypatch):
    from gateway.ui import window as window_module
    monkeypatch.setattr(window_module, "read_control", lambda home: {"port": 1, "token": "t"})
    monkeypatch.setattr(window_module, "request_update_install", lambda info: False)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    win = quiet_window(tmp_path)
    try:
        win._on_status(status_with({"state": "ready", "version": "0.4.1", "notes": "", "error": ""}))
        win.update_bar.btn_install.click()
        assert pump(app, until=lambda: not win._busy and win.banner.text())
        assert "kein Update" in win.banner.text()
    finally:
        win.close()


@pytest.fixture
def settings_dialog(app, monkeypatch):
    """Makes SettingsDialogs on config files and deletes them again: dialogs that are left to the interpreter's exit
    sometimes crash Qt's shutdown."""
    from PySide6.QtCore import QEvent
    from gateway.ui import settings as settings_module
    monkeypatch.setattr(settings_module.devices, "list_devices", lambda: ([], []))
    made = []

    def make(folder, extra=None):
        folder.mkdir(parents=True, exist_ok=True)
        cfg = folder / "gateway.toml"
        if not cfg.exists():
            write_cfg(cfg)
        if extra:
            raw = tomlio.load_raw(cfg)
            raw.update(extra)
            tomlio.save(cfg, raw)
        dlg = settings_module.SettingsDialog(cfg)
        made.append(dlg)
        return dlg, cfg

    yield make
    for dlg in made:
        dlg.close()
        dlg.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_the_maintenance_section_has_the_defaults_and_saving_them_writes_nothing(settings_dialog, tmp_path):
    dlg, cfg = settings_dialog(tmp_path, {"updates": {"check": True}})
    assert dlg.upd_check.isChecked() and not dlg.upd_auto.isChecked()
    assert (dlg.upd_from.time().toString("HH:mm"), dlg.upd_to.time().toString("HH:mm")) == ("03:00", "05:00")
    assert not dlg.upd_from.isEnabled()  # only meaningful with automatic installation
    assert not dlg.updates_box.is_expanded()
    dlg._save()
    assert "updates" not in tomlio.load_raw(cfg)


def test_changed_maintenance_settings_are_saved_and_open_the_section(settings_dialog, tmp_path):
    from PySide6.QtCore import QTime
    dlg, cfg = settings_dialog(tmp_path / "a")
    dlg.upd_auto.setChecked(True)
    assert dlg.upd_from.isEnabled()
    dlg.upd_from.setTime(QTime(22, 0))
    dlg.upd_to.setTime(QTime(2, 0))
    dlg._save()
    assert tomlio.load_raw(cfg)["updates"] == {"auto_install": True, "window_start": "22:00", "window_end": "02:00"}
    dlg2, cfg2 = settings_dialog(tmp_path / "b")
    dlg2.upd_check.setChecked(False)
    dlg2._save()
    assert tomlio.load_raw(cfg2)["updates"] == {"check": False}
    reopened, _ = settings_dialog(tmp_path / "a")  # same folder: the saved file is read again
    assert reopened.upd_auto.isChecked() and reopened.updates_box.is_expanded()


def test_the_gateway_is_started_again_after_an_update_and_not_otherwise(app, tmp_path):
    from gateway.ui import app as app_module
    from gateway.updater import RESUME_MARKER

    class Window:
        started = 0

        def start_gateway(self):
            self.started += 1

    w = Window()
    assert app_module.resume_after_update(w, tmp_path) is False and w.started == 0
    (tmp_path / RESUME_MARKER).write_text("update")
    assert app_module.resume_after_update(w, tmp_path) is True and w.started == 1
    assert app_module.resume_after_update(w, tmp_path) is False and w.started == 1
