import json
import os
import stat
import sys

import pytest
from conftest import PASSPHRASE

from memlocker import apps
from memlocker.cli import main
from memlocker.vault import Vault, default_path


@pytest.fixture(autouse=True)
def computer(tmp_path, monkeypatch):
    """A make-believe home folder with nothing installed."""
    home = tmp_path / "user"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    return home


@pytest.fixture
def cursor(computer):
    path = computer / ".cursor" / "mcp.json"
    path.parent.mkdir()
    return path


def servers(path):
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


def test_one_command_does_everything(cursor, capsys):
    assert main(["setup", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Cursor: connected" in out
    passphrase = out.split("Passphrase:")[1].split()[0]
    with Vault() as vault:
        vault.unlock_with_passphrase(passphrase)
    assert servers(cursor)["memlocker"]["command"] == sys.executable
    assert main(["add", "works at once"]) == 0


def test_again_changes_nothing(cursor):
    main(["setup", "--yes"])
    before = cursor.read_bytes(), Vault().header
    assert main(["setup", "--yes"]) == 0
    assert (cursor.read_bytes(), Vault().header) == before


def test_asks_and_takes_no_for_an_answer(cursor, monkeypatch, capsys):
    secrets = [PASSPHRASE, PASSPHRASE]
    replies = ["", "n"]
    monkeypatch.setattr("getpass.getpass", lambda _: secrets.pop(0))
    monkeypatch.setattr("builtins.input", lambda _: replies.pop(0))
    assert main(["setup"]) == 0
    assert not cursor.exists()
    assert PASSPHRASE not in capsys.readouterr().out


def test_keeps_other_settings_and_a_backup(cursor):
    original = '{"mcpServers": {"other": {"command": "x"}}, "theme": "café"}'
    cursor.write_text(original, encoding="utf-8")
    main(["setup", "--yes"])
    assert set(servers(cursor)) == {"other", "memlocker"}
    assert json.loads(cursor.read_text(encoding="utf-8"))["theme"] == "café"
    backup = cursor.with_name("mcp.json.before-memlocker")
    assert backup.read_text(encoding="utf-8") == original
    assert main(["disconnect"]) == 0
    assert json.loads(cursor.read_text(encoding="utf-8")) == json.loads(original)


def test_keeps_limits_the_user_has_set(cursor):
    old = {"command": "/old/python", "args": ["-m", "memlocker", "serve", "--read-only"]}
    cursor.write_text(json.dumps({"mcpServers": {"memlocker": old}}))
    main(["setup", "--yes"])
    assert servers(cursor)["memlocker"]["args"][-1] == "--read-only"
    assert servers(cursor)["memlocker"]["command"] == sys.executable


@pytest.mark.parametrize("text", ["{ // comment\n}", "[]", '{"mcpServers": []}'])
def test_leaves_files_it_does_not_understand(cursor, capsys, text):
    cursor.write_text(text)
    assert main(["setup", "--yes"]) == 0
    assert cursor.read_text() == text
    assert "Cursor: not connected" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell script")
def test_apps_with_a_command(tmp_path, capsys):
    log = tmp_path / "log"
    (tmp_path / "bin").mkdir()
    for name in ("claude", "codex"):
        program = tmp_path / "bin" / name
        program.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n[ "$2" != remove ]\n')
        program.chmod(stat.S_IRWXU)
    main(["setup", "--yes"])
    out = capsys.readouterr().out
    assert "Claude Code: connected" in out and "Codex: connected" in out
    lines = log.read_text().splitlines()
    assert any(line.startswith("claude mcp add-json --scope user memlocker {") for line in lines)
    assert any(line.endswith(f"-- {sys.executable} -m memlocker serve") for line in lines)


def test_second_device_joins(tmp_path, monkeypatch, capsys):
    shared = tmp_path / "new" / "shared"
    monkeypatch.setenv("MEMLOCKER_PASSPHRASE", PASSPHRASE)
    main(["setup", "--yes", "--sync", str(shared)])
    main(["add", "from the first"])
    main(["sync"])
    monkeypatch.setenv("MEMLOCKER_HOME", str(tmp_path / "second"))
    assert main(["setup", "--yes", "--sync", str(shared)]) == 0
    capsys.readouterr()
    main(["list"])
    assert "from the first" in capsys.readouterr().out


def test_mistyped_passphrase_creates_nothing(monkeypatch):
    secrets = [PASSPHRASE, "something else entirely"]
    monkeypatch.setattr("getpass.getpass", lambda _: secrets.pop(0))
    assert main(["setup"]) == 1
    assert not default_path().exists()


def test_paths_are_where_the_apps_look(computer, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    (computer / "Library" / "Application Support" / "Claude").mkdir(parents=True)
    [app] = apps.installed_apps()
    app.connect()
    assert app.name == "Claude Desktop"
    assert os.listdir(computer / "Library" / "Application Support" / "Claude") == [
        "claude_desktop_config.json"
    ]


def test_does_not_claim_success_without_a_keychain(monkeypatch, capsys):
    monkeypatch.setattr("memlocker.keys._is_safe_backend", lambda: False)
    assert main(["setup", "--yes"]) == 1
    shown = capsys.readouterr()
    assert "Done." not in shown.out and "cannot open the vault yet" in shown.err
