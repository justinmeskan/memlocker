"""The encrypted vault: one SQLite file whose rows are ciphertext.

Visible to someone who has the file but not the key: how many records exist, their rough sizes,
how often each was edited, and random device ids. Text, tags, spaces and dates are encrypted.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from . import crypto
from .crypto import Header, RecordCipher
from .errors import MemlockerError, TamperedData, VaultLocked, WrongSecret
from .search import rank, tokenize

MAX_CONTENT = 8000
MAX_TAGS = 20
DEFAULT_SPACE = "default"
_NAME = re.compile(r"[\w][\w .:/-]{0,63}")

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE records (
    id TEXT PRIMARY KEY, rev INTEGER NOT NULL, device TEXT NOT NULL, blob BLOB NOT NULL
) WITHOUT ROWID;
"""


@dataclass(frozen=True, slots=True)
class Memory:
    id: str
    content: str
    space: str
    tags: tuple[str, ...]
    pinned: bool
    created_at: str
    updated_at: str


class Stamp(NamedTuple):
    """Orders versions of one record. Tuples compare left to right, so the highest revision
    wins, and the device id breaks ties the same way on every device."""

    rev: int
    device: str


class Envelope(NamedTuple):
    """One encrypted record: the only thing that ever leaves the vault during a sync."""

    id: str
    stamp: Stamp
    blob: bytes


class _Cached(NamedTuple):
    stamp: Stamp
    memory: Memory | None  # None: the record was deleted
    words: Counter[str]


def default_path() -> Path:
    home = os.environ.get("MEMLOCKER_HOME")
    return (Path(home) if home else Path.home() / ".memlocker") / "vault.db"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _check_name(kind: str, name: str) -> str:
    name = name.strip()
    if not _NAME.fullmatch(name):
        raise MemlockerError(
            f"Invalid {kind} {name!r}: use 1-64 letters, digits, spaces or . : / _ -"
        )
    return name


def _check_tags(tags: Iterable[str]) -> tuple[str, ...]:
    unique = tuple(dict.fromkeys(_check_name("tag", tag) for tag in tags))
    if len(unique) > MAX_TAGS:
        raise MemlockerError(f"Use at most {MAX_TAGS} tags.")
    return unique


def _check_content(content: str) -> str:
    content = content.strip()
    if not content:
        raise MemlockerError("A memory cannot be empty.")
    if len(content) > MAX_CONTENT:
        raise MemlockerError(
            f"A memory holds at most {MAX_CONTENT} characters. Split it into smaller facts."
        )
    return content


class Vault:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_path()
        if not self.path.is_file():
            raise MemlockerError(f"No vault at {self.path}. Run `memlocker init` first.")
        self._mutex = threading.RLock()
        # The mutex makes cross-thread use safe; the MCP SDK may run tools on worker threads.
        self._db = sqlite3.connect(
            self.path, timeout=10, isolation_level=None, check_same_thread=False
        )
        self._db.execute("PRAGMA secure_delete = ON")
        self._cipher: RecordCipher | None = None
        self._data_key: bytes | None = None
        self._epoch = ""
        self._cache: dict[str, _Cached] = {}
        self._seen_version: int | None = None  # None: the cache must be checked again
        try:
            self.header = self._load_header()
            self.device = self._meta("device")
        except (sqlite3.DatabaseError, MemlockerError) as exc:
            self._db.close()
            if isinstance(exc, MemlockerError):
                raise
            raise MemlockerError(f"{self.path} is not a memlocker vault.") from exc

    # --- life cycle -----------------------------------------------------------------------

    @classmethod
    def create(cls, passphrase: str, path: Path | None = None) -> tuple[Vault, str]:
        """Create a vault. Returns it unlocked, with the recovery key."""
        header, data_key, recovery = crypto.create_header(passphrase)
        return cls._initialise(path or default_path(), header, data_key), recovery

    @classmethod
    def join(cls, header: Header, passphrase: str, path: Path | None = None) -> Vault:
        """Create an empty local copy of a vault that already exists on another device."""
        data_key = crypto.open_with_passphrase(header, passphrase)
        return cls._initialise(path or default_path(), header, data_key)

    @classmethod
    def _initialise(cls, path: Path, header: Header, data_key: bytes) -> Vault:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            # Create the file ourselves, so it is never readable by other users.
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            raise MemlockerError(f"A vault already exists at {path}.") from None
        db = sqlite3.connect(path, isolation_level=None)
        try:
            db.executescript(_SCHEMA)
            db.executemany(
                "INSERT INTO meta VALUES (?, ?)",
                [
                    ("header", header.to_json()),
                    ("device", os.urandom(8).hex()),
                    ("lock_epoch", os.urandom(8).hex()),
                ],
            )
        finally:
            db.close()
        vault = cls(path)
        vault.unlock_with_key(data_key)
        return vault

    def close(self) -> None:
        self._forget_key()
        self._db.close()

    def __enter__(self) -> Vault:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- keys -----------------------------------------------------------------------------

    def unlock_with_passphrase(self, passphrase: str) -> None:
        self.unlock_with_key(crypto.open_with_passphrase(self._load_header(), passphrase))

    def unlock_with_recovery(self, recovery: str) -> None:
        self.unlock_with_key(crypto.open_with_recovery(self._load_header(), recovery))

    def unlock_with_key(self, data_key: bytes) -> None:
        header = self._load_header()
        if not header.is_authentic(data_key):
            raise WrongSecret("The stored key does not open this vault. Run `memlocker unlock`.")
        with self._mutex:
            self.header = header
            self._epoch = self._meta("lock_epoch")
            self._data_key = data_key
            self._cipher = RecordCipher(data_key, header.vault_id)

    def lock(self) -> None:
        """Lock this vault everywhere: running servers notice the new epoch and drop the key."""
        self.set_meta("lock_epoch", os.urandom(8).hex())
        self._forget_key()

    def export_key(self) -> bytes:
        self._unlocked()
        assert self._data_key is not None  # noqa: S101 - narrowed by _unlocked()
        return self._data_key

    def change_passphrase(self, new: str) -> None:
        data_key = self.export_key()
        with self._write():
            self._save_header(crypto.with_passphrase(self._load_header(), data_key, new))

    def _forget_key(self) -> None:
        self._data_key = None
        self._cipher = None
        self._clear_cache()

    def _clear_cache(self) -> None:
        self._cache.clear()
        self._seen_version = None

    def _unlocked(self) -> RecordCipher:
        if self._cipher is not None and self._meta("lock_epoch") != self._epoch:
            self._forget_key()
        if self._cipher is None:
            raise VaultLocked
        return self._cipher

    # --- memories -------------------------------------------------------------------------

    def add(
        self,
        content: str,
        *,
        space: str = DEFAULT_SPACE,
        tags: Iterable[str] = (),
        pinned: bool = False,
    ) -> tuple[Memory, bool]:
        """Save a memory. Returns it, and False if the same text was already stored."""
        now = _now()
        memory = Memory(
            id=os.urandom(16).hex(),
            content=_check_content(content),
            space=_check_name("space", space),
            tags=_check_tags(tags),
            pinned=pinned,
            created_at=now,
            updated_at=now,
        )
        with self._mutex, self._write():
            self._refresh()
            for entry in self._cache.values():
                old = entry.memory
                if old and old.content == memory.content and old.space == memory.space:
                    return old, False
            self._store(memory.id, 1, memory)
        return memory, True

    def update(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        tags: Iterable[str] | None = None,
        pinned: bool | None = None,
        space: str | None = None,
    ) -> Memory:
        """Change fields that are not None. `space` restricts the lookup; it moves nothing."""
        with self._mutex, self._write():
            old = self.get(memory_id, space=space)
            new = replace(
                old,
                content=old.content if content is None else _check_content(content),
                tags=old.tags if tags is None else _check_tags(tags),
                pinned=old.pinned if pinned is None else pinned,
                updated_at=_now(),
            )
            self._store(old.id, self._cache[old.id].stamp.rev + 1, new)
        return new

    def forget(self, memory_id: str, *, space: str | None = None) -> Memory:
        """Delete a memory. An encrypted, empty marker stays, so that other devices delete it
        too instead of sending it back."""
        with self._mutex, self._write():
            old = self.get(memory_id, space=space)
            self._store(old.id, self._cache[old.id].stamp.rev + 1, None)
        return old

    def get(self, memory_id: str, *, space: str | None = None) -> Memory:
        with self._mutex:
            self._refresh()
            entry = self._cache.get(memory_id)
            memory = entry.memory if entry else None
            if memory is None or (space is not None and memory.space != space):
                raise MemlockerError(f"No memory with id {memory_id!r}. Search for it first.")
            return memory

    def memories(self, *, space: str | None = None, tag: str | None = None) -> list[Memory]:
        """All matching memories, most recently updated first."""
        with self._mutex:
            self._refresh()
            found = [
                m
                for entry in self._cache.values()
                if (m := entry.memory) is not None
                and (space is None or m.space == space)
                and (tag is None or tag in m.tags)
            ]
        return sorted(found, key=lambda m: (m.updated_at, m.id), reverse=True)

    def search(
        self, query: str, *, space: str | None = None, tag: str | None = None, limit: int = 8
    ) -> list[Memory]:
        with self._mutex:
            candidates = {m.id: m for m in self.memories(space=space, tag=tag)}
            words = {memory_id: self._cache[memory_id].words for memory_id in candidates}
        return [candidates[memory_id] for memory_id, _ in rank(query, words)[:limit]]

    # --- sync -----------------------------------------------------------------------------

    def envelopes(self) -> Iterator[Envelope]:
        with self._mutex:
            rows = self._db.execute("SELECT id, rev, device, blob FROM records").fetchall()
        for record_id, rev, device, blob in rows:
            yield Envelope(record_id, Stamp(rev, device), blob)

    def is_authentic(self, envelope: Envelope) -> bool:
        try:
            self._decode(envelope)
        except TamperedData:
            return False
        return True

    def merge(self, envelope: Envelope) -> bool:
        """Accept a record from another device if it is authentic and newer than ours."""
        self._decode(envelope)  # raises TamperedData before anything is written
        with self._mutex, self._write():
            row = self._db.execute(
                "SELECT rev, device FROM records WHERE id = ?", (envelope.id,)
            ).fetchone()
            if row and Stamp(*row) >= envelope.stamp:
                return False
            self._put(envelope)
            self._seen_version = None
        return True

    def adopt_header(self, header: Header) -> bool:
        """Take a newer header (a passphrase changed elsewhere) if this vault signed it."""
        data_key = self.export_key()
        with self._mutex, self._write():
            if header.rev <= self._load_header().rev or not header.is_authentic(data_key):
                return False
            self._save_header(header)
        return True

    # --- files ----------------------------------------------------------------------------

    def backup(self, target: Path) -> None:
        """Write a consistent copy. It is encrypted exactly like the vault itself."""
        try:
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            raise MemlockerError(f"{target} already exists.") from None
        copy = sqlite3.connect(target, isolation_level=None)
        try:
            with self._mutex:
                self._db.backup(copy)
            # A copy that kept writing under our device id could collide with our revisions.
            copy.execute("UPDATE meta SET value = ? WHERE key = 'device'", (os.urandom(8).hex(),))
        finally:
            copy.close()

    def meta(self, key: str) -> str | None:
        with self._mutex:
            row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        with self._mutex:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    # --- internals ------------------------------------------------------------------------

    def _meta(self, key: str) -> str:
        value = self.meta(key)
        if value is None:
            raise MemlockerError(f"{self.path} is damaged: {key} is missing. Restore a backup.")
        return value

    def _load_header(self) -> Header:
        return Header.from_json(self._meta("header"))

    def _save_header(self, header: Header) -> None:
        self.set_meta("header", header.to_json())
        self.header = header

    @contextlib.contextmanager
    def _write(self) -> Iterator[None]:
        """A transaction that takes the write lock first, so a read-then-write is atomic even
        when several AI apps each run their own server on this vault."""
        with self._mutex:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                self._clear_cache()
                raise
            self._db.execute("COMMIT")

    def _store(self, record_id: str, rev: int, memory: Memory | None) -> None:
        fields = {"deleted": True} if memory is None else asdict(memory)
        fields.pop("id", None)
        payload = json.dumps(fields, ensure_ascii=False).encode()
        blob = self._unlocked().encrypt(record_id, rev, self.device, payload)
        stamp = Stamp(rev, self.device)
        self._put(Envelope(record_id, stamp, blob))
        self._remember(record_id, stamp, memory)

    def _remember(self, record_id: str, stamp: Stamp, memory: Memory | None) -> None:
        text = "" if memory is None else f"{memory.content} {' '.join(memory.tags)}"
        self._cache[record_id] = _Cached(stamp, memory, tokenize(text))

    def _put(self, envelope: Envelope) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO records VALUES (?, ?, ?, ?)",
            (envelope.id, *envelope.stamp, envelope.blob),
        )

    def _decode(self, envelope: Envelope) -> Memory | None:
        record_id, stamp, blob = envelope
        fields = json.loads(self._unlocked().decrypt(record_id, stamp.rev, stamp.device, blob))
        if fields.get("deleted"):
            return None
        fields["tags"] = tuple(fields["tags"])
        return Memory(id=record_id, **fields)

    def _refresh(self) -> None:
        """Decrypt whatever changed since the last call, including by other processes."""
        self._unlocked()
        # SQLite changes this number when another connection commits. Our own writes go through
        # _store, which updates the cache itself, or reset the number.
        version = self._db.execute("PRAGMA data_version").fetchone()[0]
        if version == self._seen_version:
            return
        for record_id, rev, device, blob in self._changed_rows():
            stamp = Stamp(rev, device)
            self._remember(record_id, stamp, self._decode(Envelope(record_id, stamp, blob)))
        self._seen_version = version

    def _changed_rows(self) -> list[tuple[str, int, str, bytes]]:
        rows = self._db.execute("SELECT id, rev, device FROM records").fetchall()
        changed = [
            record_id
            for record_id, rev, device in rows
            if (known := self._cache.get(record_id)) is None or known.stamp != (rev, device)
        ]
        found = []
        for record_id in changed:
            found += self._db.execute(
                "SELECT id, rev, device, blob FROM records WHERE id = ?", (record_id,)
            ).fetchall()
        return found
