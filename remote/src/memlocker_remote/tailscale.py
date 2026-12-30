"""Gives this computer a fixed https address with Tailscale Funnel.

Funnel ends HTTPS on this computer, so Tailscale's servers only pass encrypted data along.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx2 as httpx
from memlocker.errors import MemlockerError

MAC_APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
MAC_PACKAGE = "https://pkgs.tailscale.com/stable/Tailscale-latest-macos.pkg"
MAC_SIGNER = "Developer ID Installer: Tailscale Inc. (W5364U7YZB)"
LINUX_INSTALLER = "https://tailscale.com/install.sh"
LOGIN_URL = re.compile(r"https://login\.tailscale\.com/\S+")
PATIENCE = 15 * 60


def find() -> list[str] | None:
    """The command that starts Tailscale, or None if it is not installed."""
    if sys.platform == "darwin" and MAC_APP.exists():
        return [str(MAC_APP)]
    found = shutil.which("tailscale")
    return [found] if found else None


def _as_admin(command: list[str]) -> list[str]:
    """The Mac app needs no administrator. The plain command-line version does, to change things."""
    if command[0] == str(MAC_APP) or os.geteuid() == 0:
        return command
    return ["sudo", *command]


def install() -> None:
    if sys.platform == "darwin":
        _install_mac()
    else:
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "install.sh"
            _download(LINUX_INSTALLER, script)
            subprocess.run(["sh", str(script)], check=False)  # noqa: S603, S607
        if find() is None:
            raise MemlockerError("Tailscale was not installed. See https://tailscale.com/download")


def _install_mac() -> None:
    folder = Path(tempfile.mkdtemp())
    package = folder / "Tailscale.pkg"
    try:
        _download(MAC_PACKAGE, package)
        checked = subprocess.run(  # noqa: S603
            ["/usr/sbin/pkgutil", "--check-signature", str(package)],
            capture_output=True,
            text=True,
            check=False,
        )
        if checked.returncode != 0 or MAC_SIGNER not in checked.stdout:
            raise MemlockerError("The Tailscale download is not signed by Tailscale. Stopped.")
        print("  An installer window opens. Click through it, then come back here.")
        subprocess.run(["/usr/bin/open", str(package)], check=True)  # noqa: S603
        _wait(MAC_APP.exists, "Tailscale was not installed. Run this command again.")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _download(url: str, target: Path) -> None:
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=60) as reply:
            reply.raise_for_status()
            with target.open("wb") as file:
                for part in reply.iter_bytes():
                    file.write(part)
    except httpx.HTTPError as exc:
        raise MemlockerError(f"Could not download {url}. Are you online?") from exc


def _wait(done: Any, problem: str) -> None:
    deadline = time.monotonic() + PATIENCE
    while not done():
        if time.monotonic() > deadline:
            raise MemlockerError(problem)
        time.sleep(2)


def _json(command: list[str], *arguments: str) -> dict[str, Any]:
    done = subprocess.run(  # noqa: S603
        [*command, *arguments, "--json"], capture_output=True, text=True, check=False
    )
    try:
        data = json.loads(done.stdout or "null")
    except ValueError:
        data = None
    return data if isinstance(data, dict) else {}


def _is_running(command: list[str]) -> bool:
    return _json(command, "status").get("BackendState") == "Running"


def _run(command: list[str], *arguments: str) -> bool:
    """Run it in front of the user, and open the page it may ask them to visit."""
    process = subprocess.Popen(  # noqa: S603
        [*_as_admin(command), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None  # noqa: S101 - it is a pipe
    opened = set()
    for line in process.stdout:
        print(f"  {line.rstrip()}")
        for url in LOGIN_URL.findall(line):
            if url not in opened:
                opened.add(url)
                webbrowser.open(url)
    return process.wait() == 0


def sign_in(command: list[str]) -> None:
    if _is_running(command):
        return
    print("  Sign in to Tailscale (free). You can use your Google, Apple or GitHub account.")
    if command[0] == str(MAC_APP):
        subprocess.run(["/usr/bin/open", "-a", "Tailscale"], check=False)  # noqa: S603
        print("  Its window opens. Click Allow if your Mac asks about a VPN or an extension.")
        _wait(lambda: _is_running(command), "Tailscale is not signed in. Run this command again.")
    elif not _run(command, "up") or not _is_running(command):
        raise MemlockerError("Tailscale is not signed in. Run this command again.")


def address(command: list[str]) -> str:
    name = str((_json(command, "status").get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not name:
        raise MemlockerError(
            "Tailscale gave this computer no name. Turn on MagicDNS at "
            "https://login.tailscale.com/admin/dns and run this command again."
        )
    return f"https://{name.lower()}"


def targets(command: list[str]) -> dict[str, str]:
    """What this computer's address leads to now, by path."""
    config = _json(command, "serve", "status")
    for host, site in (config.get("Web") or {}).items():
        if host.endswith(":443"):
            return {
                path: next((str(v) for v in handler.values() if v), "something")
                for path, handler in (site.get("Handlers") or {}).items()
            }
    return {"/": "a TCP service"} if "443" in (config.get("TCP") or {}) else {}


def is_ours(command: list[str], port: int) -> bool:
    return targets(command) == {"/": f"http://127.0.0.1:{port}"}


def open_funnel(command: list[str], port: int) -> None:
    if not _run(command, "funnel", "--bg", f"http://127.0.0.1:{port}"):
        raise MemlockerError("Tailscale did not open the address. Its message is above.")


def close_funnel(command: list[str]) -> bool:
    return _run(command, "funnel", "--https=443", "off")
