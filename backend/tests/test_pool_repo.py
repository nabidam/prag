"""Unit tests for `app/pool/repo.py`'s 003 Task 1 additions:
`list_proxies_by_ids` and `mark_proxy_tested_dead`.
"""

from __future__ import annotations

import sqlite3
import time

from app.pool import repo


def _insert_proxy(
    conn: sqlite3.Connection,
    *,
    identity: str,
    status: str,
    fail_count: int = 0,
) -> int:
    now = int(time.time())
    cur = conn.execute(
        "INSERT INTO proxies (identity, raw_uri, protocol, address, port, status, "
        "first_seen, fail_count) VALUES (?, ?, 'vless', 'host.example.com', 443, ?, ?, ?)",
        (identity, f"vless://{identity}@host.example.com:443", status, now, fail_count),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_list_proxies_by_ids_returns_only_requested_ids_any_status(
    db_conn: sqlite3.Connection,
) -> None:
    working_id = _insert_proxy(db_conn, identity="id-working", status="working")
    untested_id = _insert_proxy(db_conn, identity="id-untested", status="untested")
    _insert_proxy(db_conn, identity="id-blacklisted", status="blacklisted")

    rows = repo.list_proxies_by_ids(db_conn, [working_id, untested_id])

    assert {row.id for row in rows} == {working_id, untested_id}
    assert {row.status for row in rows} == {"working", "untested"}


def test_list_proxies_by_ids_omits_nonexistent_id_without_raising(
    db_conn: sqlite3.Connection,
) -> None:
    working_id = _insert_proxy(db_conn, identity="id-working", status="working")

    rows = repo.list_proxies_by_ids(db_conn, [working_id, 999999])

    assert [row.id for row in rows] == [working_id]


def test_list_proxies_by_ids_empty_input_returns_empty_list(db_conn: sqlite3.Connection) -> None:
    assert repo.list_proxies_by_ids(db_conn, []) == []


def test_mark_proxy_tested_dead_flips_untested_row_to_dead(db_conn: sqlite3.Connection) -> None:
    identity = "id-untested"
    proxy_id = _insert_proxy(db_conn, identity=identity, status="untested", fail_count=2)
    tested_at = 1_700_000_000

    flipped_id = repo.mark_proxy_tested_dead(db_conn, identity, tested_at=tested_at)

    assert flipped_id == proxy_id
    row = db_conn.execute(
        "SELECT status, fail_count, last_tested FROM proxies WHERE id = ?", (proxy_id,)
    ).fetchone()
    assert row["status"] == "dead"
    assert row["fail_count"] == 3
    assert row["last_tested"] == tested_at


def test_mark_proxy_tested_dead_never_flips_blacklisted_row(db_conn: sqlite3.Connection) -> None:
    identity = "id-blacklisted"
    proxy_id = _insert_proxy(db_conn, identity=identity, status="blacklisted")

    flipped_id = repo.mark_proxy_tested_dead(db_conn, identity, tested_at=1_700_000_000)

    assert flipped_id is None
    row = db_conn.execute("SELECT status FROM proxies WHERE id = ?", (proxy_id,)).fetchone()
    assert row["status"] == "blacklisted"


def test_mark_proxy_tested_dead_returns_none_for_unknown_identity(
    db_conn: sqlite3.Connection,
) -> None:
    assert repo.mark_proxy_tested_dead(db_conn, "no-such-identity", tested_at=1) is None
