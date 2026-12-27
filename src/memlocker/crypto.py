"""All cryptography lives here, so there is one file to audit.

    passphrase   --Argon2id--> wrapping key --+
                                              +--AES-256-GCM--> data key --HKDF--> subkeys
    recovery key --HKDF------> wrapping key --+

The random data key never changes. A new passphrase only re-wraps it, so no memory has to be
re-encrypted. Nothing here is home-made: every primitive comes from pyca/cryptography.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import asdict, dataclass, replace
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import MemlockerError, TamperedData, WrongSecret

FORMAT = 1
KEY_BYTES = 32
NONCE_BYTES = 12
PAD_BLOCK = 256
MIN_PASSPHRASE = 12

# RFC 9106's second recommended option: 64 MiB of memory, 3 passes, 4 lanes.
KDF_MEMORY_KIB = 64 * 1024
KDF_ITERATIONS = 3
KDF_LANES = 4


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text, validate=True)


def _hkdf(key: bytes, purpose: str, salt: bytes | None = None) -> bytes:
    info = f"memlocker/{FORMAT}/{purpose}".encode()
    return HKDF(algorithm=SHA256(), length=KEY_BYTES, salt=salt, info=info).derive(key)


def seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """Encrypt. `aad` is not stored, but decryption fails unless the same value is supplied."""
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def unseal(key: bytes, blob: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], aad)
    except (InvalidTag, ValueError) as exc:
        raise TamperedData("Encrypted data failed its integrity check.") from exc


def pad(data: bytes) -> bytes:
    """Round the length up, so ciphertext size reveals only a rough size."""
    framed = len(data).to_bytes(4, "big") + data
    return framed + bytes(-len(framed) % PAD_BLOCK)


def unpad(data: bytes) -> bytes:
    size = int.from_bytes(data[:4], "big")
    return data[4 : 4 + size]


@dataclass(frozen=True, slots=True)
class Header:
    """Public vault metadata. It holds the data key only in wrapped (encrypted) form."""

    vault_id: str
    rev: int
    salt: str
    memory_kib: int
    iterations: int
    lanes: int
    by_passphrase: str
    by_recovery: str
    mac: str = ""
    format: int = FORMAT

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str | bytes) -> Header:
        try:
            raw: dict[str, Any] = json.loads(text)
            if raw.get("format") != FORMAT:
                raise MemlockerError(
                    f"Vault format {raw.get('format')!r} is not supported. Upgrade memlocker."
                )
            header = cls(**raw)
            for name in ("salt", "by_passphrase", "by_recovery"):
                _unb64(getattr(header, name))
            # A header can come from a shared folder: refuse absurd costs before spending them.
            sane = (
                len(bytes.fromhex(header.vault_id)) == 16
                and header.rev >= 1
                and isinstance(header.mac, str)
                and 8 * 1024 <= header.memory_kib <= 1024 * 1024
                and 1 <= header.iterations <= 20
                and 1 <= header.lanes <= 16
            )
        except (ValueError, TypeError, AttributeError, binascii.Error) as exc:
            raise TamperedData("The vault header is damaged.") from exc
        if not sane:
            raise TamperedData("The vault header has values outside the allowed range.")
        return header

    def _expected_mac(self, data_key: bytes) -> str:
        body = replace(self, mac="").to_json().encode()
        return hmac.new(_hkdf(data_key, "header-mac"), body, hashlib.sha256).hexdigest()

    def signed(self, data_key: bytes) -> Header:
        return replace(self, mac=self._expected_mac(data_key))

    def is_authentic(self, data_key: bytes) -> bool:
        return hmac.compare_digest(self.mac.encode(), self._expected_mac(data_key).encode())


def check_passphrase(passphrase: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE:
        raise MemlockerError(
            f"Use at least {MIN_PASSPHRASE} characters. Four or five random words work well."
        )


def _passphrase_key(passphrase: str, header: Header) -> bytes:
    return Argon2id(
        salt=_unb64(header.salt),
        length=KEY_BYTES,
        iterations=header.iterations,
        lanes=header.lanes,
        memory_cost=header.memory_kib,
    ).derive(passphrase.encode())


def suggest_passphrase() -> str:
    """Four pronounceable words such as "bakotu-minera-dofusi-rulevo": 12 syllables out of 80,
    which is about 75 random bits. Easy to type on a phone, and hopeless to guess."""
    syllables = [a + b for a in "bdfgklmnprstvwyz" for b in "aeiou"]
    words = ("".join(secrets.choice(syllables) for _ in range(3)) for _ in range(4))
    return "-".join(words)


def new_recovery_key() -> str:
    """160 random bits, grouped so that it can be written on paper."""
    text = base64.b32encode(os.urandom(20)).decode("ascii")
    return "-".join(text[i : i + 4] for i in range(0, len(text), 4))


def _recovery_key_key(recovery: str, vault_id: str) -> bytes:
    try:
        raw = base64.b32decode("".join(recovery.replace("-", "").split()).upper())
    except binascii.Error as exc:
        raise WrongSecret("That is not a valid recovery key.") from exc
    return _hkdf(raw, "recovery", bytes.fromhex(vault_id))


def _aad(vault_id: str, slot: str) -> bytes:
    return f"memlocker/{FORMAT}/{vault_id}/{slot}".encode()


def create_header(passphrase: str) -> tuple[Header, bytes, str]:
    """Return a new header, its data key and the recovery key."""
    data_key = os.urandom(KEY_BYTES)
    recovery = new_recovery_key()
    vault_id = os.urandom(16).hex()
    wrapped = seal(_recovery_key_key(recovery, vault_id), data_key, _aad(vault_id, "recovery"))
    blank = Header(
        vault_id=vault_id,
        rev=0,
        salt="",
        memory_kib=KDF_MEMORY_KIB,
        iterations=KDF_ITERATIONS,
        lanes=KDF_LANES,
        by_passphrase="",
        by_recovery=_b64(wrapped),
    )
    return with_passphrase(blank, data_key, passphrase), data_key, recovery


def with_passphrase(header: Header, data_key: bytes, passphrase: str) -> Header:
    """Re-wrap the data key under a new passphrase with a new salt."""
    check_passphrase(passphrase)
    header = replace(
        header,
        rev=header.rev + 1,
        salt=_b64(os.urandom(16)),
        memory_kib=KDF_MEMORY_KIB,
        iterations=KDF_ITERATIONS,
        lanes=KDF_LANES,
    )
    key = _passphrase_key(passphrase, header)
    wrapped = seal(key, data_key, _aad(header.vault_id, "passphrase"))
    return replace(header, by_passphrase=_b64(wrapped)).signed(data_key)


def _unwrap(header: Header, key: bytes, wrapped: str, slot: str, what: str) -> bytes:
    try:
        data_key = unseal(key, _unb64(wrapped), _aad(header.vault_id, slot))
    except TamperedData as exc:
        raise WrongSecret(f"Wrong {what}.") from exc
    if not header.is_authentic(data_key):
        raise TamperedData("The vault header was modified.")
    return data_key


def open_with_passphrase(header: Header, passphrase: str) -> bytes:
    key = _passphrase_key(passphrase, header)
    return _unwrap(header, key, header.by_passphrase, "passphrase", "passphrase")


def open_with_recovery(header: Header, recovery: str) -> bytes:
    key = _recovery_key_key(recovery, header.vault_id)
    return _unwrap(header, key, header.by_recovery, "recovery", "recovery key")


class RecordCipher:
    """Encrypts records. Each ciphertext is bound to its own id, revision and device, so a
    storage provider cannot swap two records or relabel an old one as new."""

    def __init__(self, data_key: bytes, vault_id: str) -> None:
        self._key = _hkdf(data_key, "records")
        self._vault_id = vault_id

    def _context(self, record_id: str, rev: int, device: str) -> bytes:
        return _aad(self._vault_id, f"record/{record_id}/{rev}/{device}")

    def encrypt(self, record_id: str, rev: int, device: str, payload: bytes) -> bytes:
        return seal(self._key, pad(payload), self._context(record_id, rev, device))

    def decrypt(self, record_id: str, rev: int, device: str, blob: bytes) -> bytes:
        return unpad(unseal(self._key, blob, self._context(record_id, rev, device)))
