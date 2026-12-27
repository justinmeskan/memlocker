import keyring
import keyring.backend
import pytest

from memlocker import crypto
from memlocker.vault import Vault

PASSPHRASE = "correct horse battery staple"


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[service, username] = password

    def delete_password(self, service, username):
        if self.data.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Never touch the developer's real vault or keychain, and keep Argon2 cheap."""
    monkeypatch.setenv("MEMLOCKER_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MEMLOCKER_PASSPHRASE", raising=False)
    monkeypatch.setattr(crypto, "KDF_MEMORY_KIB", 8 * 1024)
    monkeypatch.setattr(crypto, "KDF_ITERATIONS", 1)
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(previous)


@pytest.fixture
def vault(tmp_path):
    made, _ = Vault.create(PASSPHRASE, tmp_path / "a" / "vault.db")
    yield made
    made.close()
