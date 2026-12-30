"""The DB access layer (ARCHITECTURE.md §2). All SQL lives in this module.

T0 scope: the settings table (seed/get). T6 adds `channels` seed/list/patch.
T11 adds `proxies` dedup-upsert + a minimal working-set list, plus the
channel scan-bookkeeping update the scheduler calls after each scan. T20
extends `list_proxies` with the full filter/sort surface and adds the pin
mutation backing `PATCH /api/proxies/{id}`.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

# Defaults seeded on first startup if absent (ARCHITECTURE §3/§8).
# live_forward_started_at is stamped with "now" the first time it is
# seeded; INSERT OR IGNORE below means later restarts never overwrite it.
_DEFAULT_SETTINGS: dict[str, str] = {
    "scan_interval_min": "15",
    "test_workers": "20",
    "connect_timeout_s": "5",
    "probe_timeout_s": "10",
    "probe_url": "https://www.gstatic.com/generate_204",
    # Stage-c download target — a real sized payload, NOT the empty-body
    # latency probe_url (204 No Content) which would always measure 0 kbps.
    "speed_url": "https://speed.cloudflare.com/__down?bytes=10000000",
    "speedtest_top_n": "10",
    "live_forward_started_at": str(int(time.time())),
}


def seed_default_settings(conn: sqlite3.Connection) -> None:
    """Insert the 8 default settings rows if absent. Idempotent."""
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


def set_settings(conn: sqlite3.Connection, values: dict[str, str]) -> None:
    """Overwrite the given settings keys in one transaction (T24, `PUT
    /api/settings`, EC-9 "transactional; on failure prior values stay").
    `values` is already validated by `api/models.py` before this is ever
    called — this function itself just performs the write, atomically:
    `executemany` inside sqlite3's default (autocommit-off) transaction
    means either every row updates or, on an unexpected DB error, none do
    (the single `conn.commit()` only runs after all rows succeed).
    """
    conn.executemany(
        "UPDATE settings SET value = ? WHERE key = ?",
        [(value, key) for key, value in values.items()],
    )
    conn.commit()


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


_CHANNEL_COLUMNS = (
    "SELECT id, username, title, type, member_count, enabled, last_scanned, configs_found "
    "FROM channels"
)


def _channel_rows(rows: Iterable[sqlite3.Row]) -> list[ChannelRow]:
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


def list_channels(conn: sqlite3.Connection) -> list[ChannelRow]:
    """All channels, stable id order — backs `GET /api/channels` (ARCH §4)."""
    return _channel_rows(conn.execute(f"{_CHANNEL_COLUMNS} ORDER BY id").fetchall())


def list_scan_order_channels(conn: sqlite3.Connection) -> list[ChannelRow]:
    """All channels in the order the catch-up scan should read them — the
    row shape is `list_channels`', only the ORDER BY differs.

    Yield first, staleness second: a channel that has produced a config
    before (`configs_found > 0`) is read before one that never has, and
    within each group the least recently scanned goes first
    (`COALESCE(last_scanned, 0)` so a never-scanned channel — NULL —
    sorts first, ahead of the oldest timestamp).

    Why not `ORDER BY id` (what this used to be, inherited from
    `list_channels`): ids are creation order, so ascending id reads the
    newest — and in practice least useful — channels first. Measured on a
    494-channel set, only 90 channels had ever yielded a config and their
    median position in id order was #203, while a read costs 0.3-60 s per
    channel; the scan therefore spent roughly two hours on noise before
    reaching the first half-decent channel, and the UI sat at
    `tested=0 total=0` the whole time. Yield-first puts a working config on
    screen in seconds.

    Ordering never affects what is read in a *complete* cycle — every
    enabled channel is still queued exactly once — but a cycle that cannot
    finish now fails toward the productive end, and the untried tail keeps
    its `last_scanned` so the next cycle resumes there.
    """
    rows = conn.execute(
        f"{_CHANNEL_COLUMNS} "
        "ORDER BY (configs_found > 0) DESC, COALESCE(last_scanned, 0) ASC, id ASC"
    ).fetchall()
    return _channel_rows(rows)


def set_channel_enabled(conn: sqlite3.Connection, channel_id: int, enabled: bool) -> bool:
    """Set `channels.enabled` by id — backs `PATCH /api/channels/{id}`.

    Returns whether a row with that id existed, so the route can map a miss
    to `404 not_found` (ARCH §4) without a separate existence SELECT.
    """
    cur = conn.execute("UPDATE channels SET enabled = ? WHERE id = ?", (int(enabled), channel_id))
    conn.commit()
    return cur.rowcount > 0


def set_channels_enabled(
    conn: sqlite3.Connection, channel_ids: Sequence[int], enabled: bool
) -> list[int]:
    """Set `channels.enabled` for every id in `channel_ids` in one
    transaction. Returns the subset of `channel_ids` that didn't exist (so
    the route can all-or-nothing 404 the batch, same contract as
    `set_channel_enabled`'s single-row `existed` bool) — ids that DO exist
    are still updated in this same call even when some don't; the route
    decides whether to accept that or reject the whole request.
    """
    if not channel_ids:
        return []
    existing_ids = {row["id"] for row in conn.execute("SELECT id FROM channels").fetchall()}
    to_update = [cid for cid in channel_ids if cid in existing_ids]
    if to_update:
        conn.executemany(
            "UPDATE channels SET enabled = ? WHERE id = ?",
            [(int(enabled), cid) for cid in to_update],
        )
    conn.commit()
    return [cid for cid in channel_ids if cid not in existing_ids]


def bump_channel_scan_stats(
    conn: sqlite3.Connection, channel_id: int, *, scanned_at: int, configs_found_delta: int
) -> None:
    """Update one channel's scan bookkeeping after the scheduler (T11) reads
    its history: `last_scanned` is set to `scanned_at`, `configs_found` is
    incremented (not overwritten) by `configs_found_delta`.

    `scanned_at` is the read watermark, so it must be an upper bound on what
    the read could have seen. The scheduler passes its scan-start `now`,
    which is sound only because `iter_history` reads newest-first ("nothing
    newer than now exists"); the old oldest-first page plus a `now` stamp
    was what silently skipped every fresh message in a channel.

    Additive rather than overwriting: each scan only reads *new* history
    since the previous `last_scanned` (catch-up, ARCH §2/FR-19), so
    `configs_found` is a running "total configs ever found in this channel"
    counter (the S2 column) — overwriting it on every scan would silently
    lose the count from earlier scans. This is also why the SAME config
    identity seen in two enabled channels in one scan still bumps BOTH
    channels' `configs_found` by their own sighting count: this counter is
    per-channel provenance, independent of the cross-channel dedup that
    `upsert_working_proxies` applies to the `proxies` table itself.
    """
    conn.execute(
        "UPDATE channels SET last_scanned = ?, configs_found = configs_found + ? WHERE id = ?",
        (scanned_at, configs_found_delta, channel_id),
    )
    conn.commit()


@dataclass(frozen=True)
class ProxyUpsert:
    """One working proxy to persist (T11 scheduler dedup-upsert input).

    Built by the scheduler from a `ParsedConfig` + the `TestResult` the
    engine returned for it. Only `status == "working"` results are ever
    turned into one of these — the scheduler does not ask this module to
    persist `dead` results (T11 "no revalidation", `proxies.status` for
    untested/dead/blacklisted is out of scope here).
    """

    identity: str
    raw_uri: str
    protocol: Literal["vmess", "vless", "trojan", "ss"]
    address: str
    port: int
    remark: str | None
    transport: str
    security: str
    latency_ms: int | None
    first_channel: int | None
    first_seen: int
    last_tested: int
    # T19: ISO-2 country code from `geo/lookup.py`, or `None` on a geo-miss
    # (ARCH §3/§7 EC-10). Defaulted so every pre-T19 `ProxyUpsert(...)` call
    # site (this module's own tests, `scheduler/loop.py`'s pre-T19 shape)
    # keeps compiling unchanged — same pattern as T15's `events: EventHub
    # | None = None` on `Scheduler.__init__`.
    country_code: str | None = None
    # T24: stage-c result (FR-17), `None` when this proxy wasn't in this
    # run's top-N speed-test batch (or top-N testing is disabled,
    # speedtest_top_n=0) — same defaulted-for-compat pattern as
    # `country_code` above. Refreshed on every upsert like `latency_ms`
    # (not preserved like `raw_uri`): a proxy that drops out of the top-N
    # on a later run must go back to "—", not keep a stale value (AC-V1).
    speed_kbps: int | None = None


def upsert_working_proxies(conn: sqlite3.Connection, proxies: Sequence[ProxyUpsert]) -> int:
    """Idempotent dedup-upsert into `proxies` on `UNIQUE(identity)` (ARCH §3).

    First sighting of an identity inserts the full row (`status='working'`,
    `first_channel` = the channel that discovered it, ARCH §3 ECg-1). A
    repeat identity — already present from an earlier scan, or seen again
    in the SAME scan via a second channel — does NOT duplicate the row and
    does NOT touch `raw_uri`/`first_channel`/`first_seen`/`pinned`/`status`
    (source + pin/blacklist state stay put); only `latency_ms`/`last_tested`/
    `country_code` are refreshed as lightweight freshness bookkeeping.
    `country_code` is refreshed (not preserved like `raw_uri`) on purpose:
    it's a derived property of the stage-a resolved ip, not user/source
    state, and re-affirming it on every re-test means a proxy that scanned
    as a geo-miss before the mmdb was bundled (T19 ships without the real
    GeoLite2 db, see TASKS.md T19/T28) picks up its real flag automatically
    the next time it's tested, with no backfill step needed. Callers are
    responsible for passing at most one `ProxyUpsert` per identity per call
    (the scheduler dedups its batch before calling this) — this function
    itself only guards against conflicts with rows already in the table.

    Returns the number of genuinely new rows inserted.
    """
    if not proxies:
        return 0
    existing = {row["identity"] for row in conn.execute("SELECT identity FROM proxies").fetchall()}
    conn.executemany(
        """
        INSERT INTO proxies (
            identity, raw_uri, protocol, address, port, remark, transport,
            security, status, latency_ms, speed_kbps, country_code,
            first_channel, first_seen, last_tested
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'working', ?, ?, ?, ?, ?, ?)
        ON CONFLICT(identity) DO UPDATE SET
            latency_ms = excluded.latency_ms,
            speed_kbps = excluded.speed_kbps,
            country_code = excluded.country_code,
            last_tested = excluded.last_tested
        """,
        [
            (
                p.identity,
                p.raw_uri,
                p.protocol,
                p.address,
                p.port,
                p.remark,
                p.transport,
                p.security,
                p.latency_ms,
                p.speed_kbps,
                p.country_code,
                p.first_channel,
                p.first_seen,
                p.last_tested,
            )
            for p in proxies
        ],
    )
    conn.commit()
    return sum(1 for p in proxies if p.identity not in existing)


def mark_proxy_dead(conn: sqlite3.Connection, identity: str, *, tested_at: int) -> int | None:
    """Flip a currently-`working` proxy to `dead` on revalidation failure
    (T17 FR-19 second half, ARCH §2 "all SQL lives in repo.py" — this is
    the one small mutation `scheduler/loop.py`'s revalidation phase needs
    that `upsert_working_proxies`/`list_proxies` don't already cover;
    authorized deviation from T17's predicted file list, see TASKS.md).

    Only ever transitions FROM `working`: a row that's already `dead`,
    still `untested`, or user-`blacklisted` is left untouched — idempotent
    against being called twice for the same identity, and this never
    resurrects/reclassifies a row the user has separately blacklisted.
    `fail_count` increments as the same freshness bookkeeping
    `last_tested` already tracks elsewhere in this module.

    Returns the row's `id` (so the caller can publish `proxy_remove {id}`)
    if a `working` row was actually flipped, else `None` (identity not
    found, or found but not `working`) — a plain SELECT-then-UPDATE rather
    than `UPDATE ... RETURNING` to stay compatible with any SQLite build,
    not just ones new enough to support `RETURNING`.
    """
    row = conn.execute(
        "SELECT id FROM proxies WHERE identity = ? AND status = 'working'", (identity,)
    ).fetchone()
    if row is None:
        return None
    proxy_id = int(row["id"])
    conn.execute(
        "UPDATE proxies SET status = 'dead', last_tested = ?, fail_count = fail_count + 1 "
        "WHERE id = ?",
        (tested_at, proxy_id),
    )
    conn.commit()
    return proxy_id


def mark_proxy_tested_dead(
    conn: sqlite3.Connection, identity: str, *, tested_at: int
) -> int | None:
    """Flip a proxy to `dead` on a manual-test failure (003 Task 1), from
    **any** status except `blacklisted` — a sibling of `mark_proxy_dead`
    above but without that function's `status = 'working'` restriction,
    because a manual test's selected batch may include `untested`/`dead`
    rows too (the scheduler's automatic revalidation only ever re-tests
    `working` rows, but a user can manually re-test anything).

    Never touches a `blacklisted` row, same as `mark_proxy_dead` never
    resurrects/reclassifies one — user intent to blacklist a proxy is
    preserved regardless of how it tests. Same SELECT-then-UPDATE shape
    (not `UPDATE ... RETURNING`) for the same SQLite-build-compatibility
    reasoning `mark_proxy_dead` documents, and the same `fail_count`+1 /
    `last_tested` bookkeeping.

    Returns the row's `id` if a non-blacklisted row was flipped, else
    `None` (identity not found, or found but `blacklisted`).
    """
    row = conn.execute(
        "SELECT id FROM proxies WHERE identity = ? AND status != 'blacklisted'", (identity,)
    ).fetchone()
    if row is None:
        return None
    proxy_id = int(row["id"])
    conn.execute(
        "UPDATE proxies SET status = 'dead', last_tested = ?, fail_count = fail_count + 1 "
        "WHERE id = ?",
        (tested_at, proxy_id),
    )
    conn.commit()
    return proxy_id


@dataclass(frozen=True)
class ProxyRow:
    """One `proxies` row (ARCH §3 columns) — backs `GET /api/proxies` (T12).

    `first_channel_title` is joined in from `channels` (T12 addition) —
    ARCH §4's `GET /api/proxies` response shape names `first_channel_title`
    (a display string), not the raw `first_channel` id this table stores.
    """

    id: int
    identity: str
    raw_uri: str
    protocol: Literal["vmess", "vless", "trojan", "ss"]
    address: str
    port: int
    remark: str | None
    transport: str | None
    security: str | None
    status: Literal["untested", "working", "dead", "blacklisted"]
    latency_ms: int | None
    speed_kbps: int | None
    country_code: str | None
    pinned: bool
    first_channel: int | None
    first_channel_title: str | None
    first_seen: int
    last_tested: int | None
    fail_count: int


ProxyStatus = Literal["untested", "working", "dead", "blacklisted"]

# Whitelisted sort columns for `GET /api/proxies?sort=` (ARCH §4). `sort`
# selects a raw SQL identifier for the ORDER BY clause and can't be
# parameterized like a value, so only names in this map ever reach the
# query string. ARCH §4 documents no error response for this endpoint, so
# an unrecognized `sort` (or `dir`) falls back to the default rather than
# raising — same reasoning as the falls-back-to-default reads below.
_SORT_COLUMNS: dict[str, str] = {
    "latency_ms": "p.latency_ms",
    "speed_kbps": "p.speed_kbps",
    "address": "p.address",
    "protocol": "p.protocol",
    "status": "p.status",
    "country_code": "p.country_code",
    "last_tested": "p.last_tested",
}


def list_proxies(
    conn: sqlite3.Connection,
    *,
    status: ProxyStatus = "working",
    protocol: str | None = None,
    country: str | None = None,
    search: str | None = None,
    sort: str = "latency_ms",
    sort_dir: str = "asc",
) -> list[ProxyRow]:
    """Filtered/sorted proxy list — backs `GET /api/proxies` (ARCH §4, T20).

    `status` defaults to `working` (ARCH §4 default). `protocol`/`country`
    are exact-match filters (falsy/`None` = no filter). `search` matches
    `remark`, `address`, or the joined-in channel title as a case-
    insensitive substring (T20 AC: "matches remark/address/channel").
    `sort` picks a column via `_SORT_COLUMNS` (unrecognized -> `latency_ms`,
    see that map's docstring); `sort_dir` is `"desc"` or anything else ->
    `"asc"`. Pinned rows are always floated to the top regardless of sort
    (T20 AC), matching `idx_proxies_working`'s (status, pinned DESC, ...)
    shape so the default query still hits that covering index.

    LEFT JOINs `channels` so `first_channel_title` (ARCH §4 response shape)
    comes back in the same query — no per-row N+1 lookup from the route. A
    proxy whose `first_channel` is `NULL` (or points at a since-deleted
    channel — the FK is `ON DELETE SET NULL`, ARCH §3) simply gets a `NULL`
    title.
    """
    where = ["p.status = ?"]
    params: list[Any] = [status]
    if protocol:
        where.append("p.protocol = ?")
        params.append(protocol)
    if country:
        where.append("p.country_code = ?")
        params.append(country)
    if search:
        where.append("(p.remark LIKE ? OR p.address LIKE ? OR c.title LIKE ?)")
        like = f"%{search}%"
        params.extend([like, like, like])
    sort_column = _SORT_COLUMNS.get(sort, _SORT_COLUMNS["latency_ms"])
    order_dir = "DESC" if sort_dir == "desc" else "ASC"
    rows = conn.execute(
        f"""
        SELECT p.id, p.identity, p.raw_uri, p.protocol, p.address, p.port, p.remark,
               p.transport, p.security, p.status, p.latency_ms, p.speed_kbps,
               p.country_code, p.pinned, p.first_channel, c.title AS first_channel_title,
               p.first_seen, p.last_tested, p.fail_count
        FROM proxies p
        LEFT JOIN channels c ON c.id = p.first_channel
        WHERE {" AND ".join(where)}
        ORDER BY p.pinned DESC, {sort_column} {order_dir}
        """,
        params,
    ).fetchall()
    return [
        ProxyRow(
            id=row["id"],
            identity=row["identity"],
            raw_uri=row["raw_uri"],
            protocol=row["protocol"],
            address=row["address"],
            port=row["port"],
            remark=row["remark"],
            transport=row["transport"],
            security=row["security"],
            status=row["status"],
            latency_ms=row["latency_ms"],
            speed_kbps=row["speed_kbps"],
            country_code=row["country_code"],
            pinned=bool(row["pinned"]),
            first_channel=row["first_channel"],
            first_channel_title=row["first_channel_title"],
            first_seen=row["first_seen"],
            last_tested=row["last_tested"],
            fail_count=row["fail_count"],
        )
        for row in rows
    ]


def list_proxies_by_ids(conn: sqlite3.Connection, ids: Sequence[int]) -> list[ProxyRow]:
    """Return the `ProxyRow`s whose `id` is in `ids`, any status (003 Task
    1) — backs the manual-test batch: the scheduler reparses/re-tests an
    explicit id set regardless of prior status, and the route diffs the
    returned rows' ids against the request to 404 all-or-nothing on any
    missing id (same existing-id-diff shape `set_channels_enabled` uses off
    `list_channels`, repo.py above).

    A nonexistent id is simply omitted from the result (no raise) — the
    caller is responsible for detecting that omission.
    """
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""
        SELECT p.id, p.identity, p.raw_uri, p.protocol, p.address, p.port, p.remark,
               p.transport, p.security, p.status, p.latency_ms, p.speed_kbps,
               p.country_code, p.pinned, p.first_channel, c.title AS first_channel_title,
               p.first_seen, p.last_tested, p.fail_count
        FROM proxies p
        LEFT JOIN channels c ON c.id = p.first_channel
        WHERE p.id IN ({placeholders})
        """,
        list(ids),
    ).fetchall()
    return [
        ProxyRow(
            id=row["id"],
            identity=row["identity"],
            raw_uri=row["raw_uri"],
            protocol=row["protocol"],
            address=row["address"],
            port=row["port"],
            remark=row["remark"],
            transport=row["transport"],
            security=row["security"],
            status=row["status"],
            latency_ms=row["latency_ms"],
            speed_kbps=row["speed_kbps"],
            country_code=row["country_code"],
            pinned=bool(row["pinned"]),
            first_channel=row["first_channel"],
            first_channel_title=row["first_channel_title"],
            first_seen=row["first_seen"],
            last_tested=row["last_tested"],
            fail_count=row["fail_count"],
        )
        for row in rows
    ]


def patch_proxy(
    conn: sqlite3.Connection,
    proxy_id: int,
    *,
    pinned: bool | None = None,
    status: ProxyStatus | None = None,
) -> tuple[bool, ProxyStatus] | None:
    """Set `proxies.pinned` and/or `proxies.status` by id — backs `PATCH
    /api/proxies/{id}` (ARCH §4; T20 shipped `pinned`, T23 adds `status`
    blacklist/un-blacklist). One SELECT-first, not `UPDATE ... RETURNING` —
    same SQLite-build-compatibility reasoning `mark_proxy_dead` documents
    above — then a single UPDATE covering whichever field(s) the caller
    passed; whichever field isn't being patched keeps its current value
    rather than a second query, since the route always needs both back for
    ARCH §4's `{id, pinned, status}` response shape regardless of which
    field the request body actually set.

    Returns `(pinned, status)` after the patch if a row with that id
    exists, else `None` (404 mapping in the route).
    """
    row = conn.execute("SELECT pinned, status FROM proxies WHERE id = ?", (proxy_id,)).fetchone()
    if row is None:
        return None
    new_pinned = pinned if pinned is not None else bool(row["pinned"])
    new_status: ProxyStatus = status if status is not None else row["status"]
    conn.execute(
        "UPDATE proxies SET pinned = ?, status = ? WHERE id = ?",
        (int(new_pinned), new_status, proxy_id),
    )
    conn.commit()
    return new_pinned, new_status
