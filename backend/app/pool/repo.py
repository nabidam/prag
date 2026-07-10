"""The DB access layer (ARCHITECTURE.md §2). All SQL lives in this module.

T0 scope: the settings table (seed/get). T6 adds `channels` seed/list/patch.
Proxies CRUD, dedup upsert and working-set queries land in later chunks
alongside the code that needs them (parser/testing/scheduler), per
CONVENTIONS "no future-task logic".
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

# Defaults seeded on first startup if absent (ARCHITECTURE §3/§8).
# live_forward_started_at is stamped with "now" the first time it is
# seeded; INSERT OR IGNORE below means later restarts never overwrite it.
_DEFAULT_SETTINGS: dict[str, str] = {
    "scan_interval_min": "15",
    "test_workers": "20",
    "connect_timeout_s": "5",
    "probe_timeout_s": "10",
    "probe_url": "https://www.gstatic.com/generate_204",
    "speedtest_top_n": "10",
    "live_forward_started_at": str(int(time.time())),
}


def seed_default_settings(conn: sqlite3.Connection) -> None:
    """Insert the 7 default settings rows if absent. Idempotent."""
    conn.executemany(
        "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
        list(_DEFAULT_SETTINGS.items()),
    )
    conn.commit()


def get_all_settings(conn: sqlite3.Connection) -> dict[str, str]:
    """Return every settings row as a key -> value dict."""
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {row["key"]: row["value"] for row in rows}


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    """Return one settings value by key, or None if absent."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


@dataclass(frozen=True)
class ChannelSeed:
    """One dialog to upsert into `channels` (ARCH §3 columns this module
    owns). Plain data so this module never imports `telegram/client.py`
    (ARCH §6 dependency graph has no `pool -> telegram` edge) — the caller
    (`api/routes.py`) maps the Telegram service's `DialogInfo` into this
    shape.
    """

    id: int
    username: str | None
    title: str
    type: Literal["channel", "group"]
    member_count: int | None


@dataclass(frozen=True)
class ChannelRow:
    """One `channels` row as returned by `GET /api/channels` (ARCH §4)."""

    id: int
    username: str | None
    title: str
    type: Literal["channel", "group"]
    member_count: int | None
    enabled: bool
    last_scanned: int | None
    configs_found: int


def upsert_channels(conn: sqlite3.Connection, dialogs: Sequence[ChannelSeed]) -> int:
    """Idempotent UPSERT of dialogs into `channels` (ARCH §4 refresh semantics).

    Only metadata (`username`/`title`/`type`/`member_count`) is updated on
    conflict — `enabled` (and `last_scanned`/`configs_found`) are never
    written by this function, so an already-toggled row's `enabled` value
    survives a re-seed/refresh untouched (FR-2, AC-K2 "existing rows'
    `enabled` values unchanged"). Re-upserting the same dialogs is a no-op
    beyond the metadata refresh — no duplicate rows, no flipped toggles.

    Returns the number of genuinely *new* rows inserted (the `added` count
    for `POST /api/channels/refresh`). sqlite3's `cursor.rowcount` doesn't
    distinguish an `INSERT` from an `ON CONFLICT DO UPDATE` on the same
    statement, so new-ness is computed by diffing ids before/after instead.
    """
    if not dialogs:
        return 0
    existing_ids = {row["id"] for row in conn.execute("SELECT id FROM channels").fetchall()}
    now = int(time.time())
    conn.executemany(
        """
        INSERT INTO channels (id, username, title, type, member_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            username = excluded.username,
            title = excluded.title,
            type = excluded.type,
            member_count = excluded.member_count
        """,
        [(d.id, d.username, d.title, d.type, d.member_count, now) for d in dialogs],
    )
    conn.commit()
    return sum(1 for d in dialogs if d.id not in existing_ids)


def list_channels(conn: sqlite3.Connection) -> list[ChannelRow]:
    """All channels, stable id order — backs `GET /api/channels` (ARCH §4)."""
    rows = conn.execute(
        "SELECT id, username, title, type, member_count, enabled, last_scanned, configs_found "
        "FROM channels ORDER BY id"
    ).fetchall()
    return [
        ChannelRow(
            id=row["id"],
            username=row["username"],
            title=row["title"],
            type=row["type"],
            member_count=row["member_count"],
            enabled=bool(row["enabled"]),
            last_scanned=row["last_scanned"],
            configs_found=row["configs_found"],
        )
        for row in rows
    ]


def set_channel_enabled(conn: sqlite3.Connection, channel_id: int, enabled: bool) -> bool:
    """Set `channels.enabled` by id — backs `PATCH /api/channels/{id}`.

    Returns whether a row with that id existed, so the route can map a miss
    to `404 not_found` (ARCH §4) without a separate existence SELECT.
    """
    cur = conn.execute(
        "UPDATE channels SET enabled = ? WHERE id = ?", (int(enabled), channel_id)
    )
    conn.commit()
    return cur.rowcount > 0
