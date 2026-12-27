"""End-to-end encrypted sync between devices.

`sync` works with anything that implements `Transport`. A transport only ever sees ciphertext,
so it does not have to be trusted with the contents. `FolderTransport` is free and complete:
any folder that reaches your other device will do (Syncthing, a USB stick, a NAS, a cloud
drive). A hosted relay for phones would be another transport and gets no special treatment.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .crypto import Header
from .errors import MemlockerError, TamperedData
from .vault import Envelope, Stamp, Vault

HEADER_FILE = "vault.json"
_RECORD_FILE = re.compile(r"([0-9a-f]{32})\.([1-9][0-9]{0,11})\.([0-9a-f]{16})\.mem")


class Transport(Protocol):
    """Moves opaque bytes. Implementations need no keys and must not ask for any."""

    def read_header(self) -> bytes | None: ...
    def write_header(self, data: bytes) -> None: ...
    def list(self) -> Iterable[tuple[str, Stamp]]: ...
    def read(self, record_id: str, stamp: Stamp) -> bytes: ...
    def write(self, envelope: Envelope) -> None: ...
    def delete(self, record_id: str, stamp: Stamp) -> None: ...


@dataclass(slots=True)
class SyncReport:
    sent: int = 0
    received: int = 0
    rejected: int = 0


class FolderTransport:
    """Every version of a record is its own file, named after the device that wrote it. Two
    devices therefore never write the same file, and file-sync tools see no conflicts."""

    def __init__(self, folder: Path) -> None:
        if not folder.is_dir():
            raise MemlockerError(f"{folder} is not a folder.")
        self._root = folder
        self._records = folder / "records"

    def read_header(self) -> bytes | None:
        try:
            return (self._root / HEADER_FILE).read_bytes()
        except FileNotFoundError:
            return None

    def write_header(self, data: bytes) -> None:
        self._replace(self._root / HEADER_FILE, data)

    def list(self) -> Iterable[tuple[str, Stamp]]:
        if not self._records.is_dir():
            return
        for path in list(self._records.iterdir()):
            # Only exact names are used, so a hostile file name cannot point elsewhere.
            if match := _RECORD_FILE.fullmatch(path.name):
                yield match[1], Stamp(int(match[2]), match[3])

    def read(self, record_id: str, stamp: Stamp) -> bytes:
        return self._path(record_id, stamp).read_bytes()

    def write(self, envelope: Envelope) -> None:
        self._records.mkdir(exist_ok=True)
        self._replace(self._path(envelope.id, envelope.stamp), envelope.blob)

    def delete(self, record_id: str, stamp: Stamp) -> None:
        self._path(record_id, stamp).unlink(missing_ok=True)

    def _path(self, record_id: str, stamp: Stamp) -> Path:
        return self._records / f"{record_id}.{stamp.rev}.{stamp.device}.mem"

    @staticmethod
    def _replace(path: Path, data: bytes) -> None:
        """Write to one side and rename, so that readers never see half a file."""
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_bytes(data)
        temporary.replace(path)


def read_remote_header(transport: Transport) -> Header:
    raw = transport.read_header()
    if raw is None:
        raise MemlockerError("There is no vault there. Run `memlocker sync` on the first device.")
    return Header.from_json(raw)


def sync(vault: Vault, transport: Transport) -> SyncReport:
    """Bring both sides to the newest version of every record. Safe to repeat or interrupt."""
    vault.export_key()  # fail early if locked
    _sync_header(vault, transport)

    report = SyncReport()
    local = {envelope.id: envelope for envelope in vault.envelopes()}
    remote: dict[str, list[Stamp]] = defaultdict(list)
    for record_id, stamp in transport.list():
        remote[record_id].append(stamp)

    for record_id in local.keys() | remote.keys():
        mine = local.get(record_id)
        newest = mine.stamp if mine else None
        remote_is_current = False
        for stamp in sorted(remote[record_id], reverse=True):
            if newest is not None and stamp < newest:
                break
            try:
                envelope = Envelope(record_id, stamp, transport.read(record_id, stamp))
            except FileNotFoundError:
                continue  # another device tidied it up while we were working
            if not vault.is_authentic(envelope):
                # Half-copied or forged. Ignore it and fall back to the next version.
                report.rejected += 1
                continue
            if stamp != newest:
                report.received += vault.merge(envelope)
                newest = stamp
            remote_is_current = True
            break
        if mine is not None and not remote_is_current:
            transport.write(mine)
            report.sent += 1
        for stamp in remote[record_id]:
            if newest is not None and stamp < newest:
                transport.delete(record_id, stamp)
    return report


def _sync_header(vault: Vault, transport: Transport) -> None:
    raw = transport.read_header()
    if raw is not None:
        try:
            theirs = Header.from_json(raw)
        except TamperedData:
            theirs = None  # half-copied: replace it with ours
        if theirs is not None:
            if theirs.vault_id != vault.header.vault_id:
                raise MemlockerError(
                    "That location holds a different vault. Use another one, or run "
                    "`memlocker join` on a device that has no vault yet."
                )
            if theirs.is_authentic(vault.export_key()):
                vault.adopt_header(theirs)
                if theirs.rev >= vault.header.rev:
                    return
    transport.write_header(vault.header.to_json().encode())
