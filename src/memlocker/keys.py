"""Where the data key rests while the vault is unlocked: the operating system's keychain.

AI apps start the MCP server without a terminal, so it cannot ask for a passphrase. `memlocker
unlock` puts the data key in the keychain, and `memlocker lock` takes it out again.
"""

from __future__ import annotations

import base64
import os

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from .errors import MemlockerError, VaultLocked
from .vault import Vault

SERVICE = "memlocker"
PASSPHRASE_ENV = "MEMLOCKER_PASSPHRASE"  # noqa: S105 - the variable's name, not a secret


def _is_safe_backend() -> bool:
    """Refuse the third-party backends that keep secrets in ordinary files."""
    backend = keyring.get_keyring()
    chain = [backend, *getattr(backend, "backends", [])]
    unsafe = ("keyrings.alt", "keyring.backends.null", "keyring.backends.fail")
    return not any(type(item).__module__.startswith(unsafe) for item in chain)


def remember(vault: Vault) -> None:
    if not _is_safe_backend():
        raise MemlockerError(
            "No secure system keychain was found, so the vault cannot stay unlocked. "
            f"See the README section on servers without a keychain ({PASSPHRASE_ENV})."
        )
    try:
        key = base64.b64encode(vault.export_key()).decode("ascii")
        keyring.set_password(SERVICE, vault.header.vault_id, key)
    except KeyringError as exc:
        raise MemlockerError(f"The system keychain refused to store the key: {exc}") from exc


def forget(vault: Vault) -> None:
    if not _is_safe_backend():
        return
    try:
        keyring.delete_password(SERVICE, vault.header.vault_id)
    except PasswordDeleteError:
        pass  # it was not there
    except KeyringError as exc:
        raise MemlockerError(f"The system keychain did not delete the key: {exc}") from exc


def unlock(vault: Vault) -> None:
    """Unlock without asking anyone, or raise VaultLocked."""
    passphrase = os.environ.get(PASSPHRASE_ENV)
    if passphrase:
        vault.unlock_with_passphrase(passphrase)
        return
    try:
        stored = keyring.get_password(SERVICE, vault.header.vault_id)
    except KeyringError:
        stored = None
    if stored is None:
        raise VaultLocked
    vault.unlock_with_key(base64.b64decode(stored))
