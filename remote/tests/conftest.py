import keyring
import keyring.backend
import pytest
from memlocker import crypto, keys
from memlocker.vault import Vault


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
    monkeypatch.setenv("MEMLOCKER_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MEMLOCKER_PASSPHRASE", raising=False)
    monkeypatch.setattr(crypto, "KDF_MEMORY_KIB", 8 * 1024)
    monkeypatch.setattr(crypto, "KDF_ITERATIONS", 1)
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(previous)


@pytest.fixture
def vault():
    made, _ = Vault.create("correct horse battery staple")
    keys.remember(made)
    yield made
    made.close()


@pytest.fixture
def anyio_backend():
    return "asyncio"
