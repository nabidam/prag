"""SQLite connection setup: pragmas, idempotent schema creation, seeding.

Owns connection lifecycle only. The actual SQL text lives in
`pool/schema.sql` (DDL) and `pool/repo.py` (seed/query statements) per the
CONVENTIONS boundary rule — this module just orchestrates them.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.pool import repo

_SCHEMA_PATH = Path(__file__).parent / "pool" / "schema.sql"


def connect(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with WAL + foreign keys, row access by name."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create all tables/indexes if absent, then seed default settings.

    Both steps are idempotent — safe to call on every process start.
    """
    schema_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    repo.seed_default_settings(conn)


def open_db(db_path: Path) -> sqlite3.Connection:
    """Connect and initialize in one call — the standard startup path."""
    conn = connect(db_path)
    init_db(conn)
    return conn
