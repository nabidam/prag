"""SQLite connection setup: pragmas, idempotent schema creation, seeding.

Owns connection lifecycle only. The actual SQL text lives in
`pool/schema.sql` (DDL) and `pool/repo.py` (seed/query statements) per the
CONVENTIONS boundary rule — this module just orchestrates them.
"""

from __future__ import annotations

import asyncio
import functools
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeVar

from app.pool import repo

_SCHEMA_PATH = Path(__file__).parent / "pool" / "schema.sql"

# The single connection opened by `open_db` (WAL, `check_same_thread=False`)
# is shared across every API request and the scheduler's background loop.
# `check_same_thread=False` only disables sqlite3's same-thread guard — it
# does NOT make the connection safe for concurrent use from multiple OS
# threads at once. Every caller previously reached for a bare
# `asyncio.to_thread(repo.some_fn, conn, ...)`, which really can run two of
# those calls concurrently (e.g. a scheduled scan and a live-forwarded
# message land on different threads at the same time), corrupting an
# in-flight cursor — observed in production as a well-formed 8-column
# SELECT raising `IndexError: tuple index out of range` on `row["id"]`.
# Routing every DB call through this single-worker executor instead makes
# the whole app serialize on the one connection, closing the race.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db")

_T = TypeVar("_T")


async def to_thread(fn: Callable[..., _T], *args: object, **kwargs: object) -> _T:
    """Drop-in replacement for `asyncio.to_thread` for calls that touch the
    shared connection — runs `fn` on the dedicated single DB thread instead
    of the default thread pool, so no two DB calls ever execute at once.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, functools.partial(fn, *args, **kwargs))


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
