"""Errors whose messages are safe and useful to show to a person or a model."""


class MemlockerError(Exception):
    """Base class. The message always says what to do next."""


class VaultLocked(MemlockerError):
    def __init__(self) -> None:
        super().__init__("The memory vault is locked. The user must run `memlocker unlock`.")


class WrongSecret(MemlockerError):
    """The passphrase, recovery key or data key does not open this vault."""


class TamperedData(MemlockerError):
    """Ciphertext failed authentication: it was corrupted or modified."""
