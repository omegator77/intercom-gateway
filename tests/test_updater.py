"""The background update service: finds, downloads and (only when allowed, only in its window) installs a signed update."""
import asyncio
import base64
import hashlib
import os
import time
from datetime import datetime

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gateway.config import UpdatesCfg
from gateway.updater import RESUME_MARKER, UpdateService, take_resume_marker

INSTALLER = b"MZ" + b"gateway-installer" * 200
BASE = "/omegator77/intercom-gateway/releases/download/gateway-v0.4.1/"
NAME = "intercom-gateway-0.4.1-setup.exe"


def keypair():
    key = Ed25519PrivateKey.generate()
    return key, base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,
                                                               serialization.PublicFormat.Raw)).decode()


class Github:
    """A GitHub with one gateway release; `down` makes every request fail, `tamper` signs with somebody else's key."""

    def __init__(self, key, tamper=False):
        sums = f"{hashlib.sha256(INSTALLER).hexdigest()}  {NAME}\n".encode()
        signer = Ed25519PrivateKey.generate() if tamper else key
        self.files = {BASE + NAME: INSTALLER, BASE + "SHA256SUMS.txt": sums,
                      BASE + "SHA256SUMS.txt.sig": base64.b64encode(signer.sign(sums))}
        names = [NAME, "SHA256SUMS.txt", "SHA256SUMS.txt.sig"]
        self.releases = [{"tag_name": "gateway-v0.4.1", "draft": False, "prerelease": False, "body": "Neu",
                          "html_url": "https://github.com/x/r", "assets": [
                              {"name": n, "size": len(INSTALLER), "browser_download_url": f"https://github.com{BASE}{n}"}
                              for n in names]}]
        self.down = False
        self.calls = 0
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request):
        self.calls += 1
        if self.down:
            return httpx.Response(500)
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=self.releases)
        data = self.files.get(request.url.path)
        return httpx.Response(200, content=data, headers={"content-length": str(len(data))}) if data else httpx.Response(404)


def service(tmp_path, gh, public, cfg=None, now=datetime(2026, 12, 8, 12, 0), current="0.4.0", launch=None, **kw):
    launched = []
    svc = UpdateService(cfg or UpdatesCfg(), tmp_path, current, launch=launch or launched.append, now=lambda: now,
                        first_check_s=0.0, auto_check_s=0.01, public_key=public, client_factory=lambda: gh.client, **kw)
    return svc, launched


async def until(predicate, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < end, "condition not reached in time"
        await asyncio.sleep(0.01)


def test_a_newer_signed_release_is_downloaded_and_ready_but_not_installed(tmp_path):
    key, public = keypair()
    svc, launched = service(tmp_path, Github(key), public)
    assert svc.state()["state"] == "none"
    svc.check_now()
    s = svc.state()
    assert (s["state"], s["version"], s["notes"], s["error"]) == ("ready", "0.4.1", "Neu", "")
    assert (tmp_path / "updates" / NAME).read_bytes() == INSTALLER
    assert launched == []


def test_no_newer_release_means_nothing_to_do(tmp_path):
    key, public = keypair()
    svc, _ = service(tmp_path, Github(key), public, current="0.4.1")
    svc.check_now()
    assert svc.state()["state"] == "none" and not (tmp_path / "updates").exists()


def test_a_signature_of_somebody_else_leaves_an_error_and_nothing_on_disk(tmp_path):
    key, public = keypair()
    svc, launched = service(tmp_path, Github(key, tamper=True), public)
    svc.check_now()
    s = svc.state()
    assert s["state"] == "error" and "Signatur" in s["error"]
    assert not list((tmp_path / "updates").glob("*")) and svc.install() is False and launched == []


def test_a_failed_look_up_keeps_an_update_that_is_already_ready(tmp_path):
    key, public = keypair()
    gh = Github(key)
    svc, _ = service(tmp_path, gh, public)
    svc.check_now()
    gh.down = True
    svc.check_now()
    assert svc.state()["state"] == "ready"
    gh.calls = 0
    gh.down = False
    svc.check_now()  # the same version again: nothing is downloaded a second time
    assert svc.state()["state"] == "ready" and gh.calls == 1


def test_installing_starts_the_installer_silently_once_and_then_stops_the_service(tmp_path):
    key, public = keypair()
    stopped = []
    svc, launched = service(tmp_path, Github(key), public)
    svc._on_install = lambda: stopped.append(1)
    svc.check_now()
    assert svc.install() is True and svc.install() is False
    assert [p.name for p in launched] == [NAME] and stopped == [1]


def test_nothing_ready_means_no_install(tmp_path):
    key, public = keypair()
    svc, launched = service(tmp_path, Github(key), public)
    assert svc.install() is False and launched == []


def test_an_installer_that_cannot_be_started_or_is_gone_is_an_error_and_the_gateway_keeps_running(tmp_path):
    key, public = keypair()

    def broken(path):
        raise OSError("blocked")

    svc, _ = service(tmp_path, Github(key), public, launch=broken)
    svc.check_now()
    assert svc.install() is False and svc.state()["state"] == "error"
    svc.check_now()  # the next look-up tries again
    assert svc.state()["state"] == "ready"
    (tmp_path / "updates" / NAME).unlink()
    assert svc.install() is False and svc.state()["state"] == "error"


def run_for(svc, stop_when):
    stopped = []

    async def main():
        task = asyncio.ensure_future(svc.run(lambda: stopped.append(1)))
        try:
            await until(stop_when)
            await asyncio.sleep(0.15)  # several rounds of the automatic loop
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    return stopped


def test_it_installs_by_itself_only_when_allowed_and_only_inside_the_window(tmp_path):
    key, public = keypair()
    on = UpdatesCfg(auto_install=True)
    # inside the window, allowed: exactly one start, and the service is told to stop
    svc, launched = service(tmp_path / "a", Github(key), public, on, now=datetime(2026, 12, 8, 3, 30))
    stopped = run_for(svc, lambda: launched)
    assert len(launched) == 1 and stopped == [1]
    # outside the window
    svc, launched = service(tmp_path / "b", Github(key), public, on, now=datetime(2026, 12, 8, 12, 0))
    run_for(svc, lambda: svc.state()["state"] == "ready")
    assert launched == []
    # inside the window but not allowed (the default)
    svc, launched = service(tmp_path / "c", Github(key), public, UpdatesCfg(), now=datetime(2026, 12, 8, 3, 30))
    run_for(svc, lambda: svc.state()["state"] == "ready")
    assert launched == []


def test_with_the_look_up_switched_off_github_is_never_asked(tmp_path):
    key, public = keypair()
    gh = Github(key)
    svc, launched = service(tmp_path, gh, public, UpdatesCfg(check=False, auto_install=True), now=datetime(2026, 12, 8, 3, 30))
    asyncio.run(asyncio.wait_for(svc.run(lambda: None), 2))  # returns by itself
    assert gh.calls == 0 and svc.state()["state"] == "none" and launched == []


def test_old_installers_are_cleaned_up_when_the_service_starts(tmp_path):
    key, public = keypair()
    (tmp_path / "updates").mkdir()
    (tmp_path / "updates" / "intercom-gateway-0.3.0-setup.exe").write_bytes(b"old")
    svc, _ = service(tmp_path, Github(key), public, UpdatesCfg(check=False))
    asyncio.run(asyncio.wait_for(svc.run(lambda: None), 2))
    assert not list((tmp_path / "updates").glob("*"))


# ---------------------------------------------------------------- the gateway comes back after an update

def test_the_installer_is_started_only_after_a_note_to_start_the_gateway_again_has_been_left(tmp_path):
    key, public = keypair()
    seen = []
    svc, _ = service(tmp_path, Github(key), public, launch=lambda path: seen.append((tmp_path / RESUME_MARKER).exists()))
    svc.check_now()
    assert svc.install() is True and seen == [True]


def test_no_note_is_left_when_the_installer_could_not_be_started(tmp_path):
    key, public = keypair()

    def broken(path):
        raise OSError("blocked")

    svc, _ = service(tmp_path, Github(key), public, launch=broken)
    svc.check_now()
    assert svc.install() is False and not (tmp_path / RESUME_MARKER).exists()


def test_the_note_is_read_once_and_a_stale_one_is_ignored(tmp_path):
    assert take_resume_marker(tmp_path) is False
    (tmp_path / RESUME_MARKER).write_text("x")
    assert take_resume_marker(tmp_path) is True and take_resume_marker(tmp_path) is False
    (tmp_path / RESUME_MARKER).write_text("x")
    old = time.time() - 2 * 3600
    os.utime(tmp_path / RESUME_MARKER, (old, old))
    assert take_resume_marker(tmp_path) is False and not (tmp_path / RESUME_MARKER).exists()


def test_the_silent_installer_is_told_to_close_the_running_gateway_windows_itself(monkeypatch, tmp_path):
    """Without these flags a /VERYSILENT installer gives up ("some applications could not be shut down") while the
    window or the headless gateway still runs - the update would be rolled back every time."""
    from gateway import updater
    started = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kw: started.append(args))
    updater.start_installer(tmp_path / "setup.exe")
    args = started[0][1:]
    assert {"/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS"} <= set(args)
