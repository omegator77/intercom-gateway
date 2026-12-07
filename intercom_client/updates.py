"""Looking for a newer client and fetching its installer - safely.

The checking itself (signed checksum file, checksum of the installer, GitHub's own hosts only, size limits) is shared with
the gateway and lives in `gateway.update_core`. This module binds it to the client's releases (tags `client-v<version>`,
installer `intercom-client-<version>-setup.exe`) and keeps the names the client's window and tests use."""
from __future__ import annotations

import httpx

from gateway.update_core import (ALLOWED_HOSTS, CLIENT, MAX_INSTALLER_BYTES, MAX_SMALL_BYTES, PUBLIC_KEY, TIMEOUT,  # noqa: F401
                                 UpdateError, UpdateInfo, download_update, expected_checksum, is_newer, parse_version,
                                 verify_signature)
from gateway import update_core as _core


def latest_release(current_version: str, client: httpx.Client | None = None) -> UpdateInfo | None:
    """The newest published client release if it is newer than `current_version`, else None."""
    return _core.latest_release(CLIENT, current_version, client)


__all__ = ["ALLOWED_HOSTS", "MAX_INSTALLER_BYTES", "MAX_SMALL_BYTES", "PUBLIC_KEY", "TIMEOUT", "UpdateError", "UpdateInfo",
           "download_update", "expected_checksum", "is_newer", "latest_release", "parse_version", "verify_signature"]
