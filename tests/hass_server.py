"""Boot a disposable Home Assistant in Docker and return a URL and token for it."""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

IMAGE = "ghcr.io/home-assistant/home-assistant:2026.12.3"


def _post(url: str, body: dict, *, form: bool = False) -> dict:
    data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
    kind = "application/x-www-form-urlencoded" if form else "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data, {"Content-Type": kind}), timeout=10) as reply:
        return json.load(reply)


@contextlib.contextmanager
def running(extra: Path | None = None, automation_lines: str = ""):
    """`extra` is copied into the config directory; `automation_lines` is appended to configuration.yaml."""
    config = Path(tempfile.mkdtemp(prefix="hassembly-", dir=Path.home()))
    if extra:
        shutil.copytree(extra, config, dirs_exist_ok=True)
    base = (Path(__file__).parent / "hass_config/configuration.yaml").read_text()
    (config / "configuration.yaml").write_text(base + automation_lines)
    container = subprocess.run(
        ["docker", "run", "-d", "--rm", "-p", "127.0.0.1::8123", "-v", f"{config}:/config", IMAGE],
        check=True, capture_output=True, text=True).stdout.strip()
    try:
        port = subprocess.run(["docker", "port", container, "8123"], check=True, capture_output=True,
                              text=True).stdout.strip().rsplit(":", 1)[1]
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 180
        while True:
            try:
                urllib.request.urlopen(f"{url}/api/onboarding", timeout=5).read()
                break
            except (OSError, urllib.error.URLError):
                if time.monotonic() > deadline:
                    raise TimeoutError("Home Assistant did not start") from None
                time.sleep(2)
        code = _post(f"{url}/api/onboarding/users", {
            "client_id": f"{url}/", "name": "test", "username": "test", "password": secrets.token_urlsafe(16),
            "language": "en"})["auth_code"]
        token = _post(f"{url}/auth/token", {
            "grant_type": "authorization_code", "code": code, "client_id": f"{url}/"}, form=True)["access_token"]
        while True:  # the API answers before every integration has loaded
            request = urllib.request.Request(f"{url}/api/config", headers={"Authorization": f"Bearer {token}"})
            if json.load(urllib.request.urlopen(request, timeout=10))["state"] == "RUNNING":
                break
            time.sleep(1)
        yield url, token, container
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        shutil.rmtree(config, ignore_errors=True)
