import json

import keyring
import pytest
from conftest import PASSPHRASE

from memlocker.cli import main


@pytest.fixture
def answers(monkeypatch):
    queue = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": queue.pop(0))
    return queue


@pytest.fixture
def ready(answers, capsys):
    answers += [PASSPHRASE, PASSPHRASE]
    assert main(["init"]) == 0
    return capsys.readouterr().out.split("Recovery key:")[1].split()[0]


def test_everyday_use(ready, capsys):
    assert main(["add", "Solder with leaded tin", "--tag", "pcb", "--pin"]) == 0
    memory_id = capsys.readouterr().out.split()[-1]
    assert main(["search", "solder"]) == 0
    assert "[default, #pcb, pinned]" in capsys.readouterr().out
    assert main(["edit", memory_id, "--content", "Solder lead-free", "--no-pin"]) == 0
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "lead-free" in out and "pinned" not in out
    assert main(["forget", memory_id]) == 0
    assert main(["forget", memory_id]) == 1


def test_lock_then_prompt(ready, answers, capsys):
    assert main(["lock"]) == 0
    assert keyring.get_keyring().data == {}
    main(["status"])
    assert "locked" in capsys.readouterr().out
    answers.append("wrong wrong wrong")
    assert main(["list"]) == 1
    assert "Wrong passphrase" in capsys.readouterr().err
    answers.append(PASSPHRASE)
    assert main(["unlock"]) == 0
    assert main(["list"]) == 0


def test_recover(ready, answers):
    answers += [ready, "my second passphrase", "my second passphrase"]
    assert main(["recover"]) == 0
    answers.append("my second passphrase")
    assert main(["unlock"]) == 0


def test_mistyped_new_passphrase_changes_nothing(ready, answers):
    answers += [PASSPHRASE, "my second passphrase", "my secnod passphrase"]
    assert main(["passphrase"]) == 1
    answers.append(PASSPHRASE)
    assert main(["unlock"]) == 0


def test_export_import_backup_restore(ready, answers, tmp_path, monkeypatch, capsys):
    main(["add", "portable", "--space", "work", "--tag", "t"])
    plain, backup = tmp_path / "out.json", tmp_path / "copy.db"
    assert main(["export", str(plain)]) == 0
    assert main(["export", str(plain)]) == 1  # never overwrites
    assert main(["import", str(plain)]) == 0
    assert "Imported 0 memories; 1" in capsys.readouterr().out
    assert json.loads(plain.read_text())["memories"][0]["space"] == "work"
    assert main(["backup", str(backup)]) == 0
    assert main(["restore", str(backup)]) == 1  # a vault is already here
    monkeypatch.setenv("MEMLOCKER_HOME", str(tmp_path / "second"))
    assert main(["restore", str(backup)]) == 0
    capsys.readouterr()
    main(["list"])
    assert "portable" in capsys.readouterr().out
    plain.write_text("[]")
    assert main(["import", str(plain)]) == 1


def test_sync_and_join(ready, answers, tmp_path, monkeypatch, capsys):
    (tmp_path / "shared").mkdir()
    main(["add", "travels"])
    assert main(["sync"]) == 1
    assert main(["sync", str(tmp_path / "shared")]) == 0
    assert main(["sync"]) == 0
    monkeypatch.setenv("MEMLOCKER_HOME", str(tmp_path / "second"))
    answers.append(PASSPHRASE)
    assert main(["join", str(tmp_path / "shared")]) == 0
    capsys.readouterr()
    main(["list"])
    assert "travels" in capsys.readouterr().out


def test_config_is_valid_json(ready, capsys):
    main(["config"])
    out = capsys.readouterr().out
    parsed, _ = json.JSONDecoder().raw_decode(out[out.index("{") :])
    assert parsed["mcpServers"]["memlocker"]["args"][-1] == "serve"


def test_refuses_plaintext_keychains(ready, answers, monkeypatch, capsys):
    monkeypatch.setattr(type(keyring.get_keyring()), "__module__", "keyrings.alt.file")
    answers.append(PASSPHRASE)
    assert main(["unlock"]) == 1
    assert "No secure system keychain" in capsys.readouterr().err
