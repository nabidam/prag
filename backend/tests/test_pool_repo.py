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


# --- scan order: yield first, staleness second ------------------------------


def _seed_channel_row(
    conn: sqlite3.Connection,
    channel_id: int,
    *,
    configs_found: int = 0,
    last_scanned: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO channels (id, username, title, type, member_count, enabled,"
        " last_scanned, configs_found, created_at) VALUES (?, NULL, ?, 'channel', 1, 1, ?, ?, 1)",
        (channel_id, f"c{channel_id}", last_scanned, configs_found),
    )
    conn.commit()


def test_list_scan_order_reads_producers_before_never_productive_channels(
    db_conn: sqlite3.Connection,
) -> None:
    # Ascending ids put every junk channel first; the scan order must not.
    _seed_channel_row(db_conn, 1001, configs_found=0)
    _seed_channel_row(db_conn, 1002, configs_found=0)
    _seed_channel_row(db_conn, 1003, configs_found=0)
    _seed_channel_row(db_conn, 9001, configs_found=42)

    ordered = [row.id for row in repo.list_scan_order_channels(db_conn)]

    assert ordered == [9001, 1001, 1002, 1003]


def test_list_scan_order_prefers_the_least_recently_scanned_within_a_group(
    db_conn: sqlite3.Connection,
) -> None:
    # Never-scanned (NULL) must come before any timestamp, oldest timestamp
    # before newer ones, and both producers and non-producers honour it so a
    # cycle that cannot finish still rotates through the group it reached.
    _seed_channel_row(db_conn, 1001, configs_found=5, last_scanned=500)
    _seed_channel_row(db_conn, 1002, configs_found=5, last_scanned=None)
    _seed_channel_row(db_conn, 1003, configs_found=5, last_scanned=100)
    _seed_channel_row(db_conn, 2001, configs_found=0, last_scanned=50)
    _seed_channel_row(db_conn, 2002, configs_found=0, last_scanned=None)

    ordered = [row.id for row in repo.list_scan_order_channels(db_conn)]

    assert ordered == [1002, 1003, 1001, 2002, 2001]


def test_list_scan_order_returns_the_same_row_shape_as_list_channels(
    db_conn: sqlite3.Connection,
) -> None:
    _seed_channel_row(db_conn, 1001, configs_found=3, last_scanned=1234)

    (row,) = repo.list_scan_order_channels(db_conn)

    assert row == repo.list_channels(db_conn)[0]
    assert (row.id, row.title, row.enabled, row.last_scanned, row.configs_found) == (
        1001,
        "c1001",
        True,
        1234,
        3,
    )
