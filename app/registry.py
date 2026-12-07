"""Small SQLite registry. PDF contents are never stored here."""

import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class Document:
    sha256: str
    signature: str
    filename: str
    created_at: str
    size_bytes: int

    def metadata(self) -> dict:
        values = asdict(self)
        del values["signature"]
        return values


class Registry:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(self._connect()) as connection, connection:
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
        with closing(self._connect()) as connection:
            return connection.execute("SELECT 1 FROM documents LIMIT 1").fetchone() is not None

    def find(self, sha256: str) -> Document | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM documents WHERE sha256 = ?", (sha256,)
            ).fetchone()
        return Document(**dict(row)) if row else None

    def register(
        self, sha256: str, signature: str, filename: str, size_bytes: int
    ) -> tuple[Document, bool]:
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(self._connect()) as connection, connection:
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
            row = connection.execute(
                "SELECT * FROM documents WHERE sha256 = ?", (sha256,)
            ).fetchone()
            return Document(**dict(row)), cursor.rowcount == 1

    def delete(self, sha256: str) -> bool:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute("DELETE FROM documents WHERE sha256 = ?", (sha256,))
            return cursor.rowcount == 1

    def recent(self) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM documents ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        return [Document(**dict(row)).metadata() for row in rows]
