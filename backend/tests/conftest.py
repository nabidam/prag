"""Shared pytest fixtures: an isolated, initialized temp-db per test."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app import db


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """A fresh, not-yet-created sqlite file path inside pytest's tmp_path."""
    return tmp_path / "app.db"


@pytest.fixture
def db_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """An initialized (schema created + settings seeded) sqlite connection."""
    conn = db.open_db(db_path)
    try:
        yield conn
    finally:
        conn.close()
