import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import PASSPHRASE

from memlocker import crypto
from memlocker.errors import MemlockerError, TamperedData, VaultLocked, WrongSecret
from memlocker.vault import Envelope, Stamp, Vault


def test_round_trip_and_reopen(vault):
    saved, created = vault.add("Likes PyCon ☕", space="work", tags=["python", "python"])
    assert created and saved.tags == ("python",)
    with Vault(vault.path) as again:
        again.unlock_with_passphrase(PASSPHRASE)
        assert again.memories() == [saved]


def test_nothing_readable_on_disk(vault):
    vault.add("the zebra password is swordfish", space="secretspace", tags=["hushtag"])
    raw = b"".join(p.read_bytes() for p in vault.path.parent.iterdir())
    for text in (b"zebra", b"swordfish", b"secretspace", b"hushtag", PASSPHRASE.encode()):
        assert text not in raw
    assert vault.export_key() not in raw


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_file_is_private(vault):
    assert vault.path.stat().st_mode & 0o077 == 0


def test_wrong_secrets(vault):
    with Vault(vault.path) as other:
        with pytest.raises(WrongSecret):
            other.unlock_with_passphrase("wrong horse battery staple")
        with pytest.raises(WrongSecret):
            other.unlock_with_recovery(crypto.new_recovery_key())
        with pytest.raises(WrongSecret):
            other.unlock_with_recovery("not a key!")
        with pytest.raises(WrongSecret):
            other.unlock_with_key(bytes(32))
        with pytest.raises(VaultLocked):
            other.memories()


def test_recovery_and_new_passphrase(tmp_path):
    vault, recovery = Vault.create(PASSPHRASE, tmp_path / "v.db")
    vault.add("keep me")
    with Vault(vault.path) as other:
        other.unlock_with_recovery(recovery.lower().replace("-", " "))
        other.change_passphrase("a brand new passphrase")
    with Vault(vault.path) as other:
        with pytest.raises(WrongSecret):
            other.unlock_with_passphrase(PASSPHRASE)
        other.unlock_with_passphrase("a brand new passphrase")
        assert other.memories()[0].content == "keep me"
        other.unlock_with_recovery(recovery)


def test_short_passphrase_leaves_no_file(tmp_path):
    with pytest.raises(MemlockerError, match="at least 12"):
        Vault.create("short", tmp_path / "v.db")
    assert not (tmp_path / "v.db").exists()


def test_lock_reaches_other_open_vaults(vault):
    vault.add("x")
    with Vault(vault.path) as other:
        other.lock()
    with pytest.raises(VaultLocked):
        vault.memories()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE records SET rev = rev + 1",
        "UPDATE records SET device = '0000000000000000'",
        "UPDATE records SET id = '00000000000000000000000000000000'",
        "UPDATE records SET blob = zeroblob(300)",
        "UPDATE records SET blob = x'00'",
    ],
)
def test_tampering_is_detected(vault, sql):
    vault.add("original")
    with sqlite3.connect(vault.path) as db:
        db.execute(sql)
    with Vault(vault.path) as again:
        again.unlock_with_passphrase(PASSPHRASE)
        with pytest.raises(TamperedData):
            again.memories()


def test_header_tampering_is_detected(vault):
    changed = vault.header.to_json().replace('"rev": 1', '"rev": 7')
    vault.set_meta("header", changed)
    with Vault(vault.path) as again, pytest.raises(TamperedData):
        again.unlock_with_passphrase(PASSPHRASE)


@pytest.mark.parametrize("text", ["{}", "[]", "null", "nonsense", '{"format": 1}'])
def test_bad_headers(text):
    with pytest.raises(MemlockerError):
        crypto.Header.from_json(text)


def test_header_cannot_demand_huge_memory(vault):
    text = vault.header.to_json().replace('"memory_kib": 8192', '"memory_kib": 99999999')
    with pytest.raises(TamperedData, match="range"):
        crypto.Header.from_json(text)


def test_update_forget_duplicate(vault):
    first, _ = vault.add("dog is called Rex", tags=["pets"])
    assert vault.add("dog is called Rex") == (first, False)
    assert vault.add("dog is called Rex", space="other")[1]
    changed = vault.update(first.id, content="dog is called Max", pinned=True)
    assert (changed.tags, changed.pinned) == (("pets",), True)
    assert changed.created_at == first.created_at
    vault.forget(first.id)
    with pytest.raises(MemlockerError, match="No memory"):
        vault.get(first.id)
    assert len(vault.memories()) == 1


def test_space_restricts_access_by_id(vault):
    secret, _ = vault.add("private", space="home")
    for action in (vault.get, vault.update, vault.forget):
        with pytest.raises(MemlockerError, match="No memory"):
            action(secret.id, space="work")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"content": "  "},
        {"content": "x" * 8001},
        {"content": "x", "space": "../\n"},
        {"content": "x", "tags": [""]},
        {"content": "x", "tags": map(str, range(21))},
    ],
)
def test_invalid_input(vault, kwargs):
    with pytest.raises(MemlockerError):
        vault.add(**kwargs)
    assert vault.memories() == []


def test_search_ranking(vault):
    vault.add("Deployments go through GitHub Actions")
    vault.add("My dog Rex likes long walks")
    vault.add("Prefers tabs over spaces in Go", tags=["golang"])
    vault.add("東京に住んでいます")
    assert "GitHub" in vault.search("how do I deploy?")[0].content
    assert "Rex" in vault.search("DOG")[0].content
    assert "tabs" in vault.search("golang")[0].content
    assert "東京" in vault.search("東京")[0].content
    assert vault.search("quantum") == vault.search("?!") == []


def test_two_connections_see_each_other(vault):
    with Vault(vault.path) as other:
        other.unlock_with_passphrase(PASSPHRASE)
        saved, _ = vault.add("one")
        other.update(saved.id, content="two")
        assert vault.get(saved.id).content == "two"
        vault.forget(saved.id)
        assert other.memories() == []


def test_concurrent_updates_are_not_lost(vault):
    saved, _ = vault.add("start")
    others = [Vault(vault.path) for _ in range(4)]

    def work(other):
        other.unlock_with_passphrase(PASSPHRASE)
        for n in range(10):
            other.update(saved.id, content=f"edit {n}")

    with ThreadPoolExecutor() as pool:
        list(pool.map(work, others))
    for other in others:
        other.close()
    assert next(vault.envelopes()).stamp.rev == 41


def test_merge_refuses_forgeries(vault):
    fake = Envelope("0" * 32, Stamp(99, "0" * 16), b"\0" * 300)
    with pytest.raises(TamperedData):
        vault.merge(fake)
    assert list(vault.envelopes()) == []


def test_backup_is_a_new_device(vault, tmp_path):
    vault.add("saved")
    vault.backup(tmp_path / "copy.db")
    with Vault(tmp_path / "copy.db") as copy:
        copy.unlock_with_passphrase(PASSPHRASE)
        assert copy.memories() == vault.memories()
        assert copy.device != vault.device
    with pytest.raises(MemlockerError, match="already exists"):
        vault.backup(tmp_path / "copy.db")


def test_open_something_else(tmp_path):
    (tmp_path / "x.db").write_text("hello" * 500)
    with pytest.raises(MemlockerError):
        Vault(tmp_path / "x.db")


def test_failed_write_leaves_no_ghost_in_the_cache(vault, monkeypatch):
    vault.add("real")

    def explode(*_):
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("memlocker.vault.tokenize", explode)
        with pytest.raises(RuntimeError):
            vault.add("ghost")
    assert [m.content for m in vault.memories()] == ["real"]
