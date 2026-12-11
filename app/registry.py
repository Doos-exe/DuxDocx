"""Small SQLite registry. PDF contents are never stored here."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_DOCUMENT_BY_HASH = "SELECT sha256, signature, filename, created_at, size_bytes FROM documents WHERE sha256 = ?"


@dataclass(frozen=True)
class Document:
    sha256: str
    signature: str
    filename: str
    created_at: str
    size_bytes: int

    def metadata(self) -> dict:
        return {
            "sha256": self.sha256, "filename": self.filename,
            "created_at": self.created_at, "size_bytes": self.size_bytes,
        }


class Registry:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
            connection.row_factory = sqlite3.Row
            yield connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    sha256 TEXT PRIMARY KEY,
                    signature TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL CHECK (size_bytes > 0)
                )
                """
            )

    def has_documents(self) -> bool:
        with self._connection() as connection:
            return connection.execute("SELECT 1 FROM documents LIMIT 1").fetchone() is not None

    def find(self, sha256: str) -> Document | None:
        with self._connection() as connection:
            row = connection.execute(_DOCUMENT_BY_HASH, (sha256,)).fetchone()
        return Document(**row) if row else None

    def register(
        self, sha256: str, signature: str, filename: str, size_bytes: int
    ) -> tuple[Document, bool]:
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection() as connection:
            # Parameterized SQL treats filenames as data. Hash uniqueness also
            # makes repeated uploads idempotent, including concurrent requests.
            cursor = connection.execute(
                """
                INSERT INTO documents (sha256, signature, filename, created_at, size_bytes)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(sha256) DO NOTHING
                """,
                (sha256, signature, filename, created_at, size_bytes),
            )
            row = connection.execute(_DOCUMENT_BY_HASH, (sha256,)).fetchone()
            return Document(**row), cursor.rowcount == 1

    def delete(self, sha256: str) -> bool:
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM documents WHERE sha256 = ?", (sha256,))
            return cursor.rowcount == 1

    def recent(self) -> list[dict]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT sha256, filename, created_at, size_bytes "
                "FROM documents ORDER BY created_at DESC, rowid DESC"
            )
            return [dict(row) for row in rows]
