"""Keeps the server running in the background: launchd on macOS, systemd on Linux."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from memlocker.errors import MemlockerError
from memlocker.vault import default_path

LABEL = "app.memlocker.remote"
UNIT = "memlocker-remote.service"


def _plist() -> Path:
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _unit() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME")
    return (Path(config) if config else Path.home() / ".config") / "systemd/user" / UNIT


def log_path() -> Path:
    return default_path().with_name("remote.log")


def _do(*command: str) -> bool:
    try:
        return subprocess.run(command, capture_output=True, check=False).returncode == 0  # noqa: S603
    except FileNotFoundError:
        return False


def start(arguments: list[str], *, keep_awake: bool) -> None:
    """Start the server now and at every login, replacing an earlier one."""
    command = [sys.executable, "-m", "memlocker_remote", "serve", *arguments]
    home = os.environ.get("MEMLOCKER_HOME")
    environment = {"MEMLOCKER_HOME": str(Path(home).resolve())} if home else {}
    if sys.platform == "darwin":
        if keep_awake:
            command = ["/usr/bin/caffeinate", "-s", *command]  # only while plugged in
        _start_mac(command, environment)
    else:
        _start_linux(command, environment)


def _start_mac(command: list[str], environment: dict[str, str]) -> None:
    stop()
    plist = _plist()
    plist.parent.mkdir(parents=True, exist_ok=True)
    log = log_path()
    os.close(os.open(log, os.O_CREAT | os.O_WRONLY, 0o600))
    with plist.open("wb") as file:
        plistlib.dump(
            {
                "Label": LABEL,
                "ProgramArguments": command,
                "EnvironmentVariables": environment,
                "RunAtLoad": True,
                "KeepAlive": True,
                "StandardOutPath": str(log),
                "StandardErrorPath": str(log),
            },
            file,
        )
    if not _do("/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)):
        raise MemlockerError("macOS did not start the background server. Restart, then try again.")


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def _start_linux(command: list[str], environment: dict[str, str]) -> None:
    unit = _unit()
    unit.parent.mkdir(parents=True, exist_ok=True)
    settings = "".join(f"Environment={_quote(f'{k}={v}')}\n" for k, v in environment.items())
    unit.write_text(
        "[Unit]\nDescription=memlocker for your phone\n\n"
        f"[Service]\nExecStart={' '.join(map(_quote, command))}\n{settings}"
        "Restart=always\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    if not (
        _do("systemctl", "--user", "daemon-reload")
        and _do("systemctl", "--user", "enable", UNIT)
        and _do("systemctl", "--user", "restart", UNIT)
    ):
        raise MemlockerError(
            "systemd did not start the background server. Run `memlocker-remote serve` yourself."
        )


def stop() -> None:
    if sys.platform == "darwin":
        _do("/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        _plist().unlink(missing_ok=True)
    elif _unit().exists():
        _do("systemctl", "--user", "disable", "--now", UNIT)
        _unit().unlink(missing_ok=True)
        _do("systemctl", "--user", "daemon-reload")
