"""Wallpaper rows in Postgres, with SQLite for local runs and tests."""

import os
import sqlite3
import uuid
from collections.abc import Mapping
from typing import override

import psycopg

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallpaper (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  filename TEXT NOT NULL,
  status TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 0,
  width INTEGER,
  height INTEGER,
  error TEXT
)
"""


class Database:
    """Storage contract for wallpaper rows, implemented over SQLite and Postgres."""

    def insert(self, wallpaper_id: str, filename: str) -> None:
        """Add a wallpaper row in the initial ``uploaded`` status."""
        raise NotImplementedError

    def list_all(self) -> list[Mapping[str, object]]:
        """Return every wallpaper row, newest first."""
        raise NotImplementedError

    def get(self, wallpaper_id: str) -> Mapping[str, object] | None:
        """Return one wallpaper row, or ``None`` when the id is unknown."""
        raise NotImplementedError

    def set_status(
        self,
        wallpaper_id: str,
        status: str,
        width: int | None,
        height: int | None,
        error: str | None,
    ) -> None:
        """Record the processing outcome (status, dimensions, or error) for a row."""
        raise NotImplementedError

    def set_active(self, wallpaper_id: str, *, active: bool) -> None:
        """Mark one wallpaper as the active (or inactive) selection."""
        raise NotImplementedError

    def delete(self, wallpaper_id: str) -> None:
        """Remove a wallpaper row."""
        raise NotImplementedError

    def set_execution(self, wallpaper_id: str, url: str) -> None:
        """Store the remote execution URL reported back for a wallpaper."""
        raise NotImplementedError

    def active_ready(self) -> list[str]:
        """Return the ids of active wallpapers whose optimization is ready."""
        raise NotImplementedError


def _row(item: dict[str, object]) -> dict[str, object]:
    """Normalize a raw row: coerce the stored active flag to a real bool."""
    item["active"] = bool(item["active"])
    return item


class SQLiteDB(Database):
    """Wallpaper storage backed by a local SQLite file, for dev and tests."""

    def __init__(self, path: str) -> None:
        """Open (creating if needed) the SQLite file at ``path``."""
        self.path = path
        with self._conn() as conn:
            conn.execute(SCHEMA)
            cols = [row[1] for row in conn.execute("PRAGMA table_info(wallpaper)")]
            if "execution_url" not in cols:
                conn.execute("ALTER TABLE wallpaper ADD COLUMN execution_url TEXT")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    @override
    def insert(self, wallpaper_id: str, filename: str) -> None:
        """Add a wallpaper row in the initial uploaded status."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO wallpaper (id, filename, status) VALUES (?, ?, 'uploaded')",
                (wallpaper_id, filename),
            )

    @override
    def list_all(self) -> list[Mapping[str, object]]:
        """Return every wallpaper row, newest first."""
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM wallpaper ORDER BY created_at DESC").fetchall()
        return [_row(dict(row)) for row in rows]

    @override
    def get(self, wallpaper_id: str) -> Mapping[str, object] | None:
        """Return one wallpaper row, or None when the id is unknown."""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM wallpaper WHERE id = ?", (wallpaper_id,)).fetchone()
        return _row(dict(row)) if row else None

    @override
    def set_status(
        self,
        wallpaper_id: str,
        status: str,
        width: int | None,
        height: int | None,
        error: str | None,
    ) -> None:
        """Record the processing outcome (status, dimensions, or error) for a row."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE wallpaper SET status=?, width=?, height=?, error=? WHERE id=?",
                (status, width, height, error, wallpaper_id),
            )

    @override
    def set_active(self, wallpaper_id: str, *, active: bool) -> None:
        """Mark one wallpaper as the active (or inactive) selection."""
        with self._conn() as conn:
            conn.execute("UPDATE wallpaper SET active=? WHERE id=?", (int(active), wallpaper_id))

    @override
    def delete(self, wallpaper_id: str) -> None:
        """Remove a wallpaper row."""
        with self._conn() as conn:
            conn.execute("DELETE FROM wallpaper WHERE id=?", (wallpaper_id,))

    @override
    def set_execution(self, wallpaper_id: str, url: str) -> None:
        """Store the remote execution URL reported back for a wallpaper."""
        with self._conn() as conn:
            conn.execute("UPDATE wallpaper SET execution_url=? WHERE id=?", (url, wallpaper_id))

    @override
    def active_ready(self) -> list[str]:
        """Return the ids of active wallpapers whose optimization is ready."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id FROM wallpaper WHERE active=1 AND status='ready' ORDER BY id"
            ).fetchall()
        return [row["id"] for row in rows]


class PostgresDB(Database):
    """Wallpaper storage backed by Postgres, the production backend."""

    def __init__(self, url: str) -> None:
        """Connect to the Postgres database at ``url`` and ensure its schema."""
        self.url = url
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wallpaper (
                  id TEXT PRIMARY KEY,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                  filename TEXT NOT NULL,
                  status TEXT NOT NULL,
                  active BOOLEAN NOT NULL DEFAULT FALSE,
                  width INTEGER,
                  height INTEGER,
                  error TEXT,
                  execution_url TEXT
                )
                """
            )
            conn.execute("ALTER TABLE wallpaper ADD COLUMN IF NOT EXISTS execution_url TEXT")

    def _conn(self) -> psycopg.Connection[tuple[object, ...]]:
        """Open a fresh autocommit connection to the Postgres database."""
        return psycopg.connect(self.url, autocommit=True)

    def enqueue(self, wallpaper_id: str, filename: str) -> None:
        """Use the row itself as the durable outbox, distinct from legacy uploads."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO wallpaper (id, filename, status) VALUES (%s, %s, 'queued')",
                (wallpaper_id, filename),
            )

    def next_ticket(self) -> str | None:
        """Select only unclaimed new uploads, never old processing rows."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id FROM wallpaper WHERE status='queued' ORDER BY created_at,id LIMIT 1"
            ).fetchone()
            return str(row[0]) if row else None

    def claim_ticket(self, wallpaper_id: str) -> bool:
        """Commit ownership before settlement even across concurrent consumers."""
        with self._conn() as conn:
            return (
                conn.execute(
                    "UPDATE wallpaper SET status='processing' WHERE id=%s AND status='queued'",
                    (wallpaper_id,),
                ).rowcount
                == 1
            )

    @override
    def insert(self, wallpaper_id: str, filename: str) -> None:
        """Add a wallpaper row in the initial uploaded status."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO wallpaper (id, filename, status) VALUES (%s, %s, 'uploaded')",
                (wallpaper_id, filename),
            )

    @override
    def list_all(self) -> list[Mapping[str, object]]:
        """Return every wallpaper row, newest first."""
        with self._conn() as conn:
            cur = conn.execute(
                "SELECT id, created_at::text, filename, status, active, width, height,"
                " error, execution_url FROM wallpaper ORDER BY created_at DESC"
            )
            return [
                _row(
                    {
                        "id": r[0],
                        "created_at": r[1],
                        "filename": r[2],
                        "status": r[3],
                        "active": r[4],
                        "width": r[5],
                        "height": r[6],
                        "error": r[7],
                        "execution_url": r[8],
                    }
                )
                for r in cur.fetchall()
            ]

    @override
    def get(self, wallpaper_id: str) -> Mapping[str, object] | None:
        """Return one wallpaper row, or None when the id is unknown."""
        with self._conn() as conn:
            cur = conn.execute(
                "SELECT id, created_at::text, filename, status, active, width, height,"
                " error, execution_url FROM wallpaper WHERE id=%s",
                (wallpaper_id,),
            )
            row = cur.fetchone()
        if not row:
            return None
        return _row(
            {
                "id": row[0],
                "created_at": row[1],
                "filename": row[2],
                "status": row[3],
                "active": row[4],
                "width": row[5],
                "height": row[6],
                "error": row[7],
                "execution_url": row[8],
            }
        )

    @override
    def set_status(
        self,
        wallpaper_id: str,
        status: str,
        width: int | None,
        height: int | None,
        error: str | None,
    ) -> None:
        """Record the processing outcome (status, dimensions, or error) for a row."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE wallpaper SET status=%s, width=%s, height=%s, error=%s WHERE id=%s",
                (status, width, height, error, wallpaper_id),
            )

    @override
    def set_active(self, wallpaper_id: str, *, active: bool) -> None:
        """Mark one wallpaper as the active (or inactive) selection."""
        with self._conn() as conn:
            conn.execute("UPDATE wallpaper SET active=%s WHERE id=%s", (active, wallpaper_id))

    @override
    def delete(self, wallpaper_id: str) -> None:
        """Remove a wallpaper row."""
        with self._conn() as conn:
            conn.execute("DELETE FROM wallpaper WHERE id=%s", (wallpaper_id,))

    @override
    def set_execution(self, wallpaper_id: str, url: str) -> None:
        """Store the remote execution URL reported back for a wallpaper."""
        with self._conn() as conn:
            conn.execute("UPDATE wallpaper SET execution_url=%s WHERE id=%s", (url, wallpaper_id))

    @override
    def active_ready(self) -> list[str]:
        """Return the ids of active wallpapers whose optimization is ready."""
        with self._conn() as conn:
            cur = conn.execute(
                "SELECT id FROM wallpaper WHERE active AND status='ready' ORDER BY id"
            )
            return [str(row[0]) for row in cur.fetchall()]


DEFAULT_SQLITE = "/tmp/authwall.sqlite"


def open_db() -> Database:
    """Return the configured backend: Postgres when DATABASE_URL points there."""
    url = os.environ.get("DATABASE_URL", "")
    if url.startswith("postgres"):
        return PostgresDB(url)
    return SQLiteDB(os.environ.get("WALLPAPER_SQLITE", DEFAULT_SQLITE))


def new_id() -> str:
    """Return a fresh hex wallpaper id for an upload."""
    return uuid.uuid4().hex
