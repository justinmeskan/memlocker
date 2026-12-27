"""Finds the AI apps on this computer and connects them, so that nobody has to edit settings.

Each change keeps everything else in the file, and saves the original next to it first.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import MemlockerError

NAME = "memlocker"
BACKUP_SUFFIX = ".before-memlocker"


def server_entry() -> dict[str, Any]:
    """How an app starts our MCP server. Absolute paths, because apps have their own PATH."""
    entry: dict[str, Any] = {"command": sys.executable, "args": ["-m", "memlocker", "serve"]}
    if home := os.environ.get("MEMLOCKER_HOME"):
        entry["env"] = {"MEMLOCKER_HOME": str(Path(home).resolve())}
    return entry


@dataclass(frozen=True, slots=True)
class App:
    name: str
    is_installed: Callable[[], bool]
    connect: Callable[[], None]
    disconnect: Callable[[], None]


def _read(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    try:
        settings = json.loads(text) if text.strip() else {}
        if not isinstance(settings, dict) or not isinstance(settings.get("mcpServers", {}), dict):
            raise ValueError
    except ValueError:
        raise MemlockerError(
            f"{path} is not in the expected format, so it was left alone. "
            "`memlocker config` shows what to add by hand."
        ) from None
    return settings


def _write(path: Path, settings: dict[str, Any]) -> None:
    path = path.resolve()  # keep a symlink (dotfiles) a symlink
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        if path.exists():
            shutil.copymode(path, temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _json_app(name: str, path: Path) -> App:
    """An app that lists its servers under "mcpServers" in a JSON file."""

    def connect() -> None:
        settings = _read(path)
        servers = settings.setdefault("mcpServers", {})
        entry = server_entry()
        old = servers.get(NAME)
        if isinstance(old, dict) and "serve" in (args := old.get("args") or []):
            # Keep limits that the user has set, such as --read-only.
            entry["args"] += args[args.index("serve") + 1 :]
        if old != entry:
            servers[NAME] = entry
            _write(path, settings)

    def disconnect() -> None:
        settings = _read(path)
        if settings.get("mcpServers", {}).pop(NAME, None) is not None:
            _write(path, settings)

    return App(name, path.parent.is_dir, connect, disconnect)


def _run(*command: str) -> None:
    program = shutil.which(command[0])
    if program is None:
        raise MemlockerError(f"{command[0]} was not found.")
    try:
        done = subprocess.run(  # noqa: S603 - fixed commands, no shell
            [program, *command[1:]],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MemlockerError(f"{command[0]} did not respond: {exc}") from exc
    if done.returncode:
        raise MemlockerError((done.stderr or done.stdout).strip() or f"{command[0]} failed.")


def _command_app(name: str, program: str, add: Callable[[], list[str]], remove: list[str]) -> App:
    """An app that manages its servers with a command of its own."""

    def disconnect() -> None:
        try:
            _run(program, *remove)
        except MemlockerError:
            pass  # it was not connected

    def connect() -> None:
        disconnect()
        _run(program, *add())

    return App(name, lambda: shutil.which(program) is not None, connect, disconnect)


def _codex_add() -> list[str]:
    entry = server_entry()
    env = [
        part for key, value in entry.get("env", {}).items() for part in ("--env", f"{key}={value}")
    ]
    return ["mcp", "add", NAME, *env, "--", entry["command"], *entry["args"]]


def known_apps() -> list[App]:
    home = Path.home()
    if sys.platform == "darwin":
        settings = home / "Library" / "Application Support"
    elif sys.platform == "win32":
        settings = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    else:
        settings = home / ".config"
    return [
        _json_app("Claude Desktop", settings / "Claude" / "claude_desktop_config.json"),
        _command_app(
            "Claude Code",
            "claude",
            lambda: ["mcp", "add-json", "--scope", "user", NAME, json.dumps(server_entry())],
            ["mcp", "remove", "--scope", "user", NAME],
        ),
        _json_app("Cursor", home / ".cursor" / "mcp.json"),
        _json_app("Windsurf", home / ".codeium" / "windsurf" / "mcp_config.json"),
        _json_app("LM Studio", home / ".lmstudio" / "mcp.json"),
        _json_app("Gemini CLI", home / ".gemini" / "settings.json"),
        _command_app("Codex", "codex", _codex_add, ["mcp", "remove", NAME]),
    ]


def installed_apps() -> list[App]:
    return [app for app in known_apps() if app.is_installed()]
