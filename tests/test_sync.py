import pytest
from conftest import PASSPHRASE

from memlocker.errors import MemlockerError
from memlocker.sync import FolderTransport, read_remote_header, sync
from memlocker.vault import Vault


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "shared").mkdir()
    return FolderTransport(tmp_path / "shared")


@pytest.fixture
def pair(vault, folder, tmp_path):
    vault.add("from the laptop")
    sync(vault, folder)
    other = Vault.join(read_remote_header(folder), PASSPHRASE, tmp_path / "b" / "vault.db")
    sync(other, folder)
    yield vault, other
    other.close()


def contents(vault):
    return sorted(m.content for m in vault.memories())


def files(folder):
    return sorted((folder._root / "records").iterdir())


def settle(folder, *vaults):
    for _ in range(2):
        for vault in vaults:
            sync(vault, folder)


def test_both_directions(pair, folder):
    a, b = pair
    assert contents(b) == ["from the laptop"]
    b.add("from the phone")
    settle(folder, b, a)
    assert contents(a) == contents(b) == ["from the laptop", "from the phone"]
    report = sync(a, folder)
    assert (report.sent, report.received, report.rejected) == (0, 0, 0)


def test_folder_holds_only_ciphertext(pair, folder):
    raw = b"".join(p.read_bytes() for p in folder._root.rglob("*") if p.is_file())
    assert b"laptop" not in raw


def test_deletion_wins_over_old_copy_and_tidies(pair, folder):
    a, b = pair
    a.forget(a.memories()[0].id)
    settle(folder, a, b)
    assert contents(a) == contents(b) == []
    assert len(files(folder)) == 1


def test_conflict_converges(pair, folder):
    a, b = pair
    memory_id = a.memories()[0].id
    a.update(memory_id, content="A's edit")
    b.update(memory_id, content="B's edit")
    settle(folder, a, b)
    assert contents(a) == contents(b)
    assert len(files(folder)) == 1


def test_damage_and_forgery_are_ignored_then_repaired(pair, folder):
    a, b = pair
    memory_id = a.memories()[0].id
    files(folder)[0].write_bytes(b"half a fi")
    (folder._root / "records" / f"{memory_id}.999.{'0' * 16}.mem").write_bytes(b"evil" * 100)
    (folder._root / "records" / "..evil.mem").write_bytes(b"x")
    report = sync(a, folder)
    assert (report.sent, report.rejected) == (1, 2)
    sync(b, folder)
    assert contents(a) == contents(b) == ["from the laptop"]


def test_old_versions_cannot_roll_back(pair, folder):
    a, _ = pair
    old = files(folder)[0]
    name, data = old, old.read_bytes()
    a.update(a.memories()[0].id, content="new")
    sync(a, folder)
    for path in files(folder):
        path.unlink()
    name.write_bytes(data)
    sync(a, folder)
    assert contents(a) == ["new"]


def test_passphrase_change_travels(pair, folder):
    a, b = pair
    a.change_passphrase("another good passphrase")
    settle(folder, a, b)
    with Vault(b.path) as again:
        again.unlock_with_passphrase("another good passphrase")


def test_refuses_a_different_vault(pair, folder, tmp_path):
    stranger, _ = Vault.create(PASSPHRASE, tmp_path / "c" / "vault.db")
    stranger.add("mine")
    with stranger, pytest.raises(MemlockerError, match="different vault"):
        sync(stranger, folder)
    assert len(files(folder)) == 1


def test_join_with_wrong_passphrase_leaves_no_file(pair, folder, tmp_path):
    with pytest.raises(MemlockerError, match="Wrong passphrase"):
        Vault.join(read_remote_header(folder), "totally wrong words", tmp_path / "d.db")
    assert not (tmp_path / "d.db").exists()
