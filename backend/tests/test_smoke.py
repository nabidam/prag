"""Smoke tests for T0's observable acceptance criteria:

- fresh start creates all ARCH §3 tables and seeds exactly 7 settings keys
- restarting against the same db file is idempotent (seed count stays 7)
- GET /api/health returns 200 {ok: true}
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.main import app
from app.pool import repo

EXPECTED_TABLES = {"channels", "proxies", "settings"}
EXPECTED_SETTINGS_KEYS = {
    "scan_interval_min",
    "test_workers",
    "connect_timeout_s",
    "probe_timeout_s",
    "probe_url",
    "speed_url",
    "speedtest_top_n",
    "live_forward_started_at",
}


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row["name"] for row in rows}


def test_fresh_start_creates_all_arch_tables(db_conn: sqlite3.Connection) -> None:
    assert EXPECTED_TABLES.issubset(_table_names(db_conn))


def test_fresh_start_seeds_exactly_eight_settings_keys(db_conn: sqlite3.Connection) -> None:
    settings = repo.get_all_settings(db_conn)
    assert set(settings.keys()) == EXPECTED_SETTINGS_KEYS
    assert len(settings) == 8


def test_restart_is_idempotent_and_keeps_seed_count_at_eight(db_path: Path) -> None:
    conn1 = db.open_db(db_path)
    first = repo.get_all_settings(conn1)
    conn1.close()

    # Simulate a process restart reusing the same on-disk db file.
    conn2 = db.open_db(db_path)
    try:
        second = repo.get_all_settings(conn2)
        assert len(second) == 8
        assert second == first  # no rows duplicated, no values overwritten
    finally:
        conn2.close()


def test_health_endpoint_returns_200_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "health.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as client:
            response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"ok": True}
    finally:
        get_settings.cache_clear()
