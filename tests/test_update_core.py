"""The signed-update code is shared by the client and the gateway; each product only ever sees its own releases."""
import base64
import hashlib
import importlib.util
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gateway import update_core
from gateway.update_core import CLIENT, GATEWAY

HOST = "https://github.com/omegator77/intercom-gateway/releases/download"
INSTALLER = b"MZ" + b"installer-bytes" * 100


def release(tag, name):
    names = [name, "SHA256SUMS.txt", "SHA256SUMS.txt.sig"]
    return {"tag_name": tag, "draft": False, "prerelease": False, "body": "Neu", "html_url": f"https://github.com/x/{tag}",
            "assets": [{"name": n, "size": len(INSTALLER), "browser_download_url": f"{HOST}/{tag}/{n}"} for n in names]}


def github(releases):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=releases)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_gateway_release_is_found_by_its_own_tag_and_the_client_ignores_it():
    releases = [release("gateway-v0.4.1", "intercom-gateway-0.4.1-setup.exe"),
                release("client-v0.2.0", "intercom-client-0.2.0-setup.exe")]
    info = update_core.latest_release(GATEWAY, "0.4.0", github(releases))
    assert info.version == "0.4.1" and info.installer_name == "intercom-gateway-0.4.1-setup.exe"
    client_info = update_core.latest_release(CLIENT, "0.1.0", github(releases))
    assert client_info.version == "0.2.0" and client_info.installer_name == "intercom-client-0.2.0-setup.exe"
    assert update_core.latest_release(CLIENT, "0.2.0", github(releases)) is None  # nothing newer for the client
    assert update_core.latest_release(GATEWAY, "0.4.1", github(releases)) is None
    only_gateway = [release("gateway-v0.4.1", "intercom-gateway-0.4.1-setup.exe")]
    assert update_core.latest_release(CLIENT, "0.1.0", github(only_gateway)) is None
