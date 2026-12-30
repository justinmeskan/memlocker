"""Who may sign in, and which apps are signed in. Holds no memories and no usable secrets:
tokens and codes are stored as SHA-256 hashes, so a stolen copy of this file opens nothing."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from memlocker.vault import default_path


def store_path() -> Path:
    return default_path().with_name("remote.db")


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Store:
    """Small JSON rows with an expiry time. Commands and the running server share the file, so
    the server reads it on every request and `unlink` takes effect at once."""

    def __init__(self, path: Path | None = None) -> None:
        path = path or store_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS rows (kind TEXT, key TEXT, grp TEXT, expires REAL, "
            "data TEXT NOT NULL, PRIMARY KEY (kind, key)) WITHOUT ROWID"
        )

    def close(self) -> None:
        self._db.close()

    def put(
        self, kind: str, key: str, data: dict[str, Any], *, ttl: float | None = None, grp: str = ""
    ) -> None:
        now = time.time()
        self._db.execute("DELETE FROM rows WHERE expires < ?", (now,))
        self._db.execute(
            "INSERT OR REPLACE INTO rows VALUES (?, ?, ?, ?, ?)",
            (kind, key, grp, None if ttl is None else now + ttl, json.dumps(data)),
        )

    def get(self, kind: str, key: str) -> dict[str, Any] | None:
        row = self._db.execute(
            "SELECT data FROM rows WHERE kind = ? AND key = ? AND (expires IS NULL OR expires > ?)",
            (kind, key, time.time()),
        ).fetchone()
        return None if row is None else dict(json.loads(row[0]))

    def take(self, kind: str, key: str) -> dict[str, Any] | None:
        """Get and delete in one step, so that only one caller can ever win."""
        row = self._db.execute(
            "DELETE FROM rows WHERE kind = ? AND key = ? RETURNING data, expires", (kind, key)
        ).fetchone()
        if row is None or (row[1] is not None and row[1] <= time.time()):
            return None
        return dict(json.loads(row[0]))

    def all(self, kind: str) -> dict[str, dict[str, Any]]:
        rows = self._db.execute(
            "SELECT key, data FROM rows WHERE kind = ? AND (expires IS NULL OR expires > ?)",
            (kind, time.time()),
        ).fetchall()
        return {key: json.loads(data) for key, data in rows}

    def delete(self, kind: str, key: str) -> bool:
        cursor = self._db.execute("DELETE FROM rows WHERE kind = ? AND key = ?", (kind, key))
        return cursor.rowcount > 0

    def delete_group(self, grp: str) -> None:
        self._db.execute("DELETE FROM rows WHERE grp = ?", (grp,))

    def delete_kinds(self, *kinds: str) -> None:
        for kind in kinds:
            self._db.execute("DELETE FROM rows WHERE kind = ?", (kind,))

    def trim(self, kind: str, grp: str, keep: int) -> None:
        """Drop the rows of a group that expire first, until `keep` are left."""
        self._db.execute(
            "DELETE FROM rows WHERE kind = ?1 AND grp = ?2 AND key NOT IN "
            "(SELECT key FROM rows WHERE kind = ?1 AND grp = ?2 ORDER BY expires DESC LIMIT ?3)",
            (kind, grp, keep),
        )
