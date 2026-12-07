"""The gateway looks for a newer version by itself, downloads it (checked: signature and checksum) and installs it - by
hand through the window, or by itself when that is switched on and the clock is inside the install window.

Runs inside the headless gateway process, because that is the one that is always there; the window only shows what
`state()` says and asks for the install. Nothing here may disturb the audio: every failure ends in a state of its own."""
from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import httpx

from .config import UpdatesCfg, in_window
from .update_core import GATEWAY, Product, UpdateError, UpdateInfo, download_update, latest_release

log = logging.getLogger("gateway.updater")

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
# The two CLOSE flags matter: the open window and the headless gateway are the same exe the installer replaces, and a
# silent installer without them gives up ("some applications could not be shut down") and rolls the update back.
SILENT = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS")
# Left in the state folder just before the installer starts. The window the installer opens again does not start the
# gateway by itself, so it looks for this note: found, it starts the gateway - an update must not leave it switched off.
RESUME_MARKER = "resume-after-update"
RESUME_MAX_AGE_S = 3600.0


def take_resume_marker(home: Path) -> bool:
    """True once, if an update was started in the last hour from this state folder; the note is removed either way."""
    path = home / RESUME_MARKER
    try:
        fresh = time.time() - path.stat().st_mtime < RESUME_MAX_AGE_S
        path.unlink()
        return fresh
    except OSError:
        return False


def start_installer(path: Path) -> None:
    """Run the installer silently and detached from this process (it closes the gateway itself and starts it again)."""
    subprocess.Popen([str(path), *SILENT], close_fds=True, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)


class UpdateService:
    def __init__(self, cfg: UpdatesCfg, home: Path, current_version: str, *, product: Product = GATEWAY,
                 launch: Callable[[Path], None] | None = None, now: Callable[[], datetime] = datetime.now,
                 check_every_s: float = 6 * 3600, first_check_s: float = 60.0, auto_check_s: float = 60.0,
                 public_key: str | None = None, client_factory: Callable[[], httpx.Client] | None = None) -> None:
        self.cfg = cfg
        self.current = current_version
        self.product = product
        self.home = home
        self.dir = home / "updates"
        self._launch = launch or start_installer
        self._now = now
        self._check_every_s, self._first_check_s, self._auto_check_s = check_every_s, first_check_s, auto_check_s
        self._public_key = public_key
        self._client_factory = client_factory
        self._state = "none"  # none | available | downloading | ready | error
        self._info: UpdateInfo | None = None
        self._path: Path | None = None
        self._error = ""
        self._launched = False
        self._lock = threading.Lock()  # one installer start, however many ask
        self._check_lock = threading.Lock()  # one look-up at a time
        self._on_install: Callable[[], None] | None = None

    # ------------------------------------------------------------------ what the window shows

    def state(self) -> dict:
        info = self._info
        return {"state": self._state, "version": info.version if info else None,
                "notes": info.notes if info else "", "error": self._error}

    # ------------------------------------------------------------------ look up and download

    def check_now(self) -> None:
        """One look-up (blocking): find a newer release and fetch it. A failure never discards an update that is ready."""
        with self._check_lock:
            if self._launched:
                return
            client = self._client_factory() if self._client_factory else None
            try:
                info = latest_release(self.product, self.current, client)
                if info is None:
                    if self._state != "ready":
                        self._state, self._info, self._error = "none", None, ""
                    return
                if (self._state == "ready" and self._info and self._info.version == info.version
                        and self._path is not None and self._path.is_file()):
                    return  # already have exactly this one
                self._info, self._error, self._state = info, "", "available"
                log.info("update %s found (installed: %s), downloading", info.version, self.current)
                self._state = "downloading"
                self._path = download_update(info, dest_dir=self.dir, public_key=self._public_key, client=client)
                self._state = "ready"
                log.info("update %s is ready to install", info.version)
            except UpdateError as e:
                self._failed(str(e))
            except Exception as e:  # never let a look-up take anything down
                log.exception("update check failed")
                self._failed(f"{type(e).__name__}: {e}")

    def _failed(self, message: str) -> None:
        log.info("update: %s", message)
        if self._state == "ready" and self._path is not None and self._path.is_file():
            return  # the update we already have stays usable
        self._state, self._error = "error", message

    # ------------------------------------------------------------------ install

    def install(self) -> bool:
        """Start the installer. True if it was started (the gateway is then asked to stop and the installer replaces it)."""
        with self._lock:
            if self._launched or self._state != "ready" or self._path is None:
                return False
            if not self._path.is_file():
                self._state, self._error = "error", "Die geladene Installationsdatei ist nicht mehr da."
                return False
            marker = self.home / RESUME_MARKER
            try:
                self.home.mkdir(parents=True, exist_ok=True)
                marker.write_text("update", encoding="ascii")
                self._launch(self._path)
            except OSError as e:
                log.warning("could not start the installer: %s", e)
                try:
                    marker.unlink()
                except OSError:
                    pass
                self._state, self._error = "error", f"Der Installer konnte nicht gestartet werden: {e}"
                return False
            self._launched = True
        log.info("installer %s started", self._path.name)
        if self._on_install:
            self._on_install()
        return True

    # ------------------------------------------------------------------ background loops

    def _cleanup(self) -> None:
        if self.dir.is_dir():
            for p in self.dir.iterdir():
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass

    async def run(self, on_install: Callable[[], None]) -> None:
        """Look up every few hours and, if allowed, install inside the window. Returns at once when look-ups are off."""
        self._on_install = on_install
        self._cleanup()
        if not self.cfg.check:
            log.info("update look-up is switched off")
            return
        await asyncio.gather(self._search_loop(), self._auto_loop())

    async def _search_loop(self) -> None:
        await asyncio.sleep(self._first_check_s)
        while not self._launched:
            await asyncio.to_thread(self.check_now)
            await asyncio.sleep(self._check_every_s)

    async def _auto_loop(self) -> None:
        while not self._launched:
            await asyncio.sleep(self._auto_check_s)
            if (self.cfg.auto_install and self._state == "ready"
                    and in_window(self._now().time(), self.cfg.window_start, self.cfg.window_end)):
                self.install()
