"""The DB access layer (ARCHITECTURE.md §2). All SQL lives in this module.

Only the settings-table access needed by the T0 scaffold is implemented
here: proxies/channels CRUD, dedup upsert and working-set queries land in
later chunks alongside the code that needs them (parser/testing/scheduler),
per CONVENTIONS "no future-task logic".
"""

from __future__ import annotations

import sqlite3
import time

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
