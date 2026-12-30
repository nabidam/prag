"""Drives `app.scheduler.loop.Scheduler.run_scan()` headlessly (T11).

Two seams are faked, per CONVENTIONS ("engine gets thin tests with the
subprocess faked at the seam") and this task's instructions:
- `TelegramService.iter_history` -> a duck-typed fake returning canned
  message texts (built from the T8 parser fixtures in conftest.py), never
  touching the network.
- `app.scheduler.loop.test_configs` -> monkeypatched to return canned
  `TestResult`s (some working, some dead), never spawning real xray or
  hitting the network.

The DB is the real T0-initialized sqlite (via `db_conn`/`db_path`
fixtures), so the orchestration (lock, dedup-upsert, channel bookkeeping,
parse->test->persist wiring) is exercised against real SQL, not mocks.

Deferred to DEMO GATE 1 (T14): a genuine end-to-end run against a real
Telegram channel's real history, tested over real xray to a real working
proxy. That real known-good path is out of scope here.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from app.pool import repo
from app.scheduler import loop as scheduler_loop
from app.scheduler.loop import Scheduler
from app.telegram.client import HistoryTimeout
from app.testing.engine import SpeedResult as EngineSpeedResult
from app.testing.engine import TestResult as EngineTestResult


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService` — only `iter_history`, the
    one method `Scheduler.run_scan()` calls on it.
    """

    def __init__(self) -> None:
        self.history: dict[int, list[str]] = {}
        self.calls: list[tuple[int, int | None]] = []
        self.fail_for: set[int] = set()
        self.timeout_for: set[int] = set()
        self._block_event: asyncio.Event | None = None

    def block_on(self, event: asyncio.Event) -> None:
        """Make every `iter_history` call await `event` before returning —
        used to hold a scan "in flight" so a second `run_scan()` can be
        driven against a live lock.
        """
        self._block_event = event

    async def iter_history(
        self, channel_id: int, since: int | None, *, oldest_first: bool = False
    ) -> list[str]:
        self.calls.append((channel_id, since))
        if self._block_event is not None:
            await self._block_event.wait()
        if channel_id in self.timeout_for:
            raise HistoryTimeout(channel_id=channel_id)
        if channel_id in self.fail_for:
            raise RuntimeError("simulated telegram failure")
        return self.history.get(channel_id, [])


def _seed_channel(
    conn: sqlite3.Connection, channel_id: int, title: str, *, enabled: bool = True
) -> None:
    seed = repo.ChannelSeed(
        id=channel_id, username=None, title=title, type="channel", member_count=1
    )
    repo.upsert_channels(conn, [seed])
    repo.set_channel_enabled(conn, channel_id, enabled)


def _proxy_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM proxies").fetchone()
    return int(row["n"])


def _configs_found(conn: sqlite3.Connection, channel_id: int) -> int:
    row = conn.execute("SELECT configs_found FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return int(row["configs_found"])


def _last_scanned(conn: sqlite3.Connection, channel_id: int) -> int | None:
    row = conn.execute("SELECT last_scanned FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return row["last_scanned"]


def _all_working_fake_test_configs(
    monkeypatch: pytest.MonkeyPatch, *, dead_identities: set[str] | None = None
) -> None:
    dead = dead_identities or set()

    async def fake_test_configs(
        configs: object,
        *,
        xray_bin: Path,
        test_workers: int,
        connect_timeout_s: float,
        probe_timeout_s: float,
        probe_url: str,
    ) -> list[EngineTestResult]:
        results = []
        for cfg in configs:  # type: ignore[attr-defined]
            if cfg.identity in dead:
                results.append(
                    EngineTestResult(
                        identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=None
                    )
                )
            else:
                results.append(
                    EngineTestResult(
                        identity=cfg.identity,
                        status="working",
                        latency_ms=42,
                        resolved_ip="203.0.113.1",
                    )
                )
        return results

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)


# --- AC bullet 1: inserts working rows + updates channel bookkeeping -----


async def test_run_scan_inserts_working_rows_and_updates_channel_bookkeeping(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    vless_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    _seed_channel(db_conn, 2002, "Channel B")
    telegram = FakeTelegramService()
    telegram.history = {1001: [f"free proxy:\n{vmess_uri}"], 2002: [f"more:\n{vless_uri}"]}
    _all_working_fake_test_configs(monkeypatch)

    before_a = _last_scanned(db_conn, 1001)
    before_b = _last_scanned(db_conn, 2002)
    assert before_a is None
    assert before_b is None
    assert _proxy_count(db_conn) == 0

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    assert result.started is True
    assert result.channels_scanned == 2
    assert result.configs_parsed == 2
    assert result.working == 2
    assert result.proxies_inserted == 2

    # Working rows were inserted (before/after: 0 -> 2).
    assert _proxy_count(db_conn) == 2
    rows = db_conn.execute("SELECT identity, status, raw_uri FROM proxies ORDER BY id").fetchall()
    assert all(row["status"] == "working" for row in rows)

    # Channel bookkeeping: last_scanned advanced, configs_found bumped.
    after_a = _last_scanned(db_conn, 1001)
    after_b = _last_scanned(db_conn, 2002)
    assert after_a is not None and after_a > 0
    assert after_b is not None and after_b > 0
    assert _configs_found(db_conn, 1001) == 1
    assert _configs_found(db_conn, 2002) == 1


async def test_run_scan_only_persists_working_not_dead(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    vless_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [f"{vmess_uri}\n{vless_uri}"]}
    from app.parser.extract import extract_configs

    dead_identity = extract_configs(vless_uri)[0].identity
    _all_working_fake_test_configs(monkeypatch, dead_identities={dead_identity})

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    assert result.working == 1
    assert result.dead == 1
    assert result.proxies_inserted == 1
    assert _proxy_count(db_conn) == 1
    # configs_found still counts BOTH sightings (parsed, not "tested working").
    assert _configs_found(db_conn, 1001) == 2


# --- AC bullet 2: same identity across two channels -> exactly one row ---


async def test_same_identity_in_two_channels_yields_exactly_one_proxy_row(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vless_uri: str,
    vless_uri_same_endpoint_reordered: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    _seed_channel(db_conn, 2002, "Channel B")
    telegram = FakeTelegramService()
    # Same endpoint (same identity), different remark/param order — must
    # still collapse to the same identity (T8 dedup guarantee) and, in
    # turn, to exactly one proxy row.
    telegram.history = {
        1001: [vless_uri],
        2002: [vless_uri_same_endpoint_reordered],
    }
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    from app.parser.extract import extract_configs

    identity = extract_configs(vless_uri)[0].identity
    assert extract_configs(vless_uri_same_endpoint_reordered)[0].identity == identity

    # Exactly ONE proxy row for the shared identity.
    rows = db_conn.execute(
        "SELECT COUNT(*) AS n FROM proxies WHERE identity = ?", (identity,)
    ).fetchall()
    assert rows[0]["n"] == 1
    assert _proxy_count(db_conn) == 1

    # configs_found reflects BOTH sightings (one per channel), even though
    # they collapsed to a single proxy row.
    assert result.configs_parsed == 2
    assert _configs_found(db_conn, 1001) == 1
    assert _configs_found(db_conn, 2002) == 1

    # first_channel is the first-seen channel (stable id order: 1001 first).
    row = db_conn.execute(
        "SELECT first_channel FROM proxies WHERE identity = ?", (identity,)
    ).fetchone()
    assert row["first_channel"] == 1001


# --- AC bullet 3: a second concurrent scan is a no-op/queued -------------


async def test_second_run_scan_while_one_is_running_is_queued_not_concurrent(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    block = asyncio.Event()
    telegram.block_on(block)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]

    assert scheduler.is_scanning is False
    first_task = asyncio.create_task(scheduler.run_scan())
    # Deterministically wait until the first scan has actually reached (and
    # is blocked inside) `iter_history`, rather than guessing a sleep(0)
    # count — the two `asyncio.to_thread` repo calls ahead of it in
    # `_run_scan_locked` have real (if small) thread-pool scheduling
    # latency, so a fixed number of sleep(0)s would be flaky.
    for _ in range(1000):
        if telegram.calls:
            break
        await asyncio.sleep(0)
    else:
        pytest.fail("first scan never reached the blocked telegram call")
    assert scheduler.is_scanning is True

    second_result = await scheduler.run_scan()

    # The second call did NOT run: no scan body, no telegram/test/persist.
    assert second_result.started is False
    assert scheduler.is_queued is True
    assert len(telegram.calls) == 1  # only the first scan's channel read happened

    block.set()
    first_result = await first_task

    assert first_result.started is True
    assert first_result.proxies_inserted == 1
    assert scheduler.is_scanning is False
    # Only one proxy row exists — the "second" call never touched anything.
    assert _proxy_count(db_conn) == 1


async def test_run_scan_with_no_enabled_channels_is_a_started_noop(
    db_conn: sqlite3.Connection, db_path: Path
) -> None:
    _seed_channel(db_conn, 1001, "Channel A", enabled=False)
    telegram = FakeTelegramService()

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    assert result.started is True
    assert result.channels_scanned == 0
    assert _proxy_count(db_conn) == 0
    assert telegram.calls == []


async def test_run_scan_skips_channel_whose_history_read_fails(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Broken Channel")
    _seed_channel(db_conn, 2002, "Good Channel")
    telegram = FakeTelegramService()
    telegram.history = {2002: [vmess_uri]}
    telegram.fail_for = {1001}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    # The whole scan does not blow up because one channel's read failed.
    assert result.started is True
    assert result.channels_scanned == 1
    assert result.working == 1
    assert _proxy_count(db_conn) == 1

    # The broken channel's bookkeeping is untouched (so a retry next scan
    # reads from the same `last_scanned`, not silently skipping history).
    assert _last_scanned(db_conn, 1001) is None
    assert _configs_found(db_conn, 1001) == 0
    # The good channel's bookkeeping still updated normally.
    assert _last_scanned(db_conn, 2002) is not None
    assert _configs_found(db_conn, 2002) == 1


# --- repo-level: upsert_working_proxies dedup semantics directly ---------


def test_upsert_working_proxies_preserves_first_channel_on_conflict(db_path: Path) -> None:
    from app import db as db_module

    conn = db_module.open_db(db_path)
    try:
        _seed_channel(conn, 1001, "Channel A")
        _seed_channel(conn, 2002, "Channel B")
        now = int(time.time())
        first = repo.ProxyUpsert(
            identity="id-1",
            raw_uri="vless://uuid@host:443",
            protocol="vless",
            address="host",
            port=443,
            remark=None,
            transport="tcp",
            security="none",
            latency_ms=100,
            first_channel=1001,
            first_seen=now,
            last_tested=now,
        )
        inserted_first = repo.upsert_working_proxies(conn, [first])
        assert inserted_first == 1

        later = now + 60
        repeat = repo.ProxyUpsert(
            identity="id-1",
            raw_uri="vless://uuid@host:443",
            protocol="vless",
            address="host",
            port=443,
            remark=None,
            transport="tcp",
            security="none",
            latency_ms=55,
            first_channel=2002,  # a different channel saw it the second time
            first_seen=later,
            last_tested=later,
        )
        inserted_second = repo.upsert_working_proxies(conn, [repeat])
        assert inserted_second == 0

        rows = conn.execute("SELECT * FROM proxies WHERE identity = 'id-1'").fetchall()
        assert len(rows) == 1
        row = rows[0]
        # first_channel/first_seen stay from the FIRST insert (ECg-1).
        assert row["first_channel"] == 1001
        assert row["first_seen"] == now
        # latency_ms/last_tested were refreshed by the repeat.
        assert row["latency_ms"] == 55
        assert row["last_tested"] == later
    finally:
        conn.close()


def test_list_proxies_defaults_to_working_status(db_path: Path) -> None:
    from app import db as db_module

    conn = db_module.open_db(db_path)
    try:
        now = int(time.time())
        repo.upsert_working_proxies(
            conn,
            [
                repo.ProxyUpsert(
                    identity="id-working",
                    raw_uri="vless://uuid@host:443",
                    protocol="vless",
                    address="host",
                    port=443,
                    remark=None,
                    transport="tcp",
                    security="none",
                    latency_ms=10,
                    first_channel=None,
                    first_seen=now,
                    last_tested=now,
                )
            ],
        )
        conn.execute(
            "INSERT INTO proxies (identity, raw_uri, protocol, address, port, status, first_seen) "
            "VALUES ('id-dead', 'vless://uuid@dead:443', 'vless', 'dead', 443, 'dead', ?)",
            (now,),
        )
        conn.commit()

        rows = repo.list_proxies(conn)

        assert len(rows) == 1
        assert rows[0].identity == "id-working"
        assert rows[0].status == "working"
    finally:
        conn.close()


# --- T19: geo lookup wired into the persist path -------------------------
#
# `app.scheduler.loop.country_for_ip` (the `geo/lookup.py` seam) is faked
# here, same seam-faking approach `_all_working_fake_test_configs` already
# uses for the engine — no real mmdb needed to prove the scheduler calls
# it with the stage-a `resolved_ip` and persists whatever it returns.


def _fake_country_for_ip(monkeypatch: pytest.MonkeyPatch, mapping: dict[str, str]) -> None:
    def fake(ip: str | None, db_path: Path) -> str | None:
        if ip is None:
            return None
        return mapping.get(ip)

    monkeypatch.setattr(scheduler_loop, "country_for_ip", fake)


async def test_run_scan_stores_country_code_from_geo_lookup(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC bullet 1: a working row's flag/country is derived from the
    stage-a resolved server ip, via `geo/lookup.py`, with no separate DNS
    lookup — `_all_working_fake_test_configs` already fakes every working
    `TestResult`'s `resolved_ip` as `"203.0.113.1"`; this test fakes the
    geo seam to map that exact ip to `"DE"` and asserts it lands on the
    persisted row.
    """
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)
    _fake_country_for_ip(monkeypatch, {"203.0.113.1": "DE"})

    # A non-`None` `geolite_db` so `_country_codes_for` actually calls the
    # (faked) lookup instead of short-circuiting to an all-miss batch.
    scheduler = Scheduler(
        telegram,
        db_conn,
        xray_bin=Path("/fake/xray"),
        geolite_db=Path("/fake/GeoLite2-Country.mmdb"),
    )  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    assert result.working == 1
    rows = repo.list_proxies(db_conn, status="working")
    assert len(rows) == 1
    assert rows[0].country_code == "DE"


async def test_run_scan_geo_miss_still_lists_row_with_null_country_code(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC bullet 2: a geo-miss (here: no `geolite_db` configured at all,
    the actual T19 runtime state before T28 bundles the real mmdb) never
    drops the row and never raises — the proxy is still inserted/listed,
    just with `country_code = NULL` (rendered as the neutral placeholder
    flag by the frontend, not this backend's concern).
    """
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    # Default `geolite_db=None` — no db configured, matching every
    # pre-T19 `Scheduler(...)` call site/this task's real deferred state.
    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    assert result.working == 1
    assert result.proxies_inserted == 1
    rows = repo.list_proxies(db_conn, status="working")
    assert len(rows) == 1
    assert rows[0].country_code is None


async def test_revalidate_working_set_refreshes_country_code(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proxy first stored with a geo-miss (`country_code = NULL`, e.g.
    scanned before the real mmdb was bundled) picks up its real flag on
    the next revalidation once a db/lookup IS available — `repo.py`
    `upsert_working_proxies` refreshes `country_code` on conflict rather
    than preserving the original NULL, exactly like `latency_ms`.
    """
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_scan()
    rows = repo.list_proxies(db_conn, status="working")
    assert rows[0].country_code is None

    # Now simulate the mmdb becoming available: swap in a configured
    # geolite_db + a faked lookup, then revalidate.
    scheduler._geolite_db = Path("/fake/GeoLite2-Country.mmdb")
    _fake_country_for_ip(monkeypatch, {"203.0.113.1": "NL"})

    await scheduler.revalidate_working_set()

    refreshed = repo.list_proxies(db_conn, status="working")
    assert len(refreshed) == 1
    assert refreshed[0].country_code == "NL"


# --- T24 stage-c: speed-test top-N (FR-17, VR-7, AC-V1) -----------------


def _varying_latency_fake_test_configs(
    monkeypatch: pytest.MonkeyPatch, latency_by_identity: dict[str, int]
) -> None:
    """Like `_all_working_fake_test_configs` but with a caller-chosen
    latency per identity, so the top-N ranking has something to actually
    rank by (the shared-latency fake elsewhere makes ranking ambiguous).
    """

    async def fake_test_configs(
        configs: object,
        *,
        xray_bin: Path,
        test_workers: int,
        connect_timeout_s: float,
        probe_timeout_s: float,
        probe_url: str,
    ) -> list[EngineTestResult]:
        return [
            EngineTestResult(
                identity=cfg.identity,  # type: ignore[attr-defined]
                status="working",
                latency_ms=latency_by_identity[cfg.identity],  # type: ignore[attr-defined]
                resolved_ip="203.0.113.1",
            )
            for cfg in configs  # type: ignore[attr-defined]
        ]

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)


def _speed_kbps_500_fake_speed_test_configs(
    monkeypatch: pytest.MonkeyPatch, calls: list[list[str]]
) -> None:
    """Fakes `speed_test_configs`, recording each call's identities (in
    order) into `calls` so a test can assert exactly which configs stage-c
    was invoked on, and returns a fixed 500 kbps for each.
    """

    async def fake_speed_test_configs(
        configs: object,
        *,
        xray_bin: Path,
        test_workers: int,
        connect_timeout_s: float,
        probe_timeout_s: float,
        speed_url: str,
    ) -> list[EngineSpeedResult]:
        identities = [cfg.identity for cfg in configs]  # type: ignore[attr-defined]
        calls.append(identities)
        return [EngineSpeedResult(identity=i, speed_kbps=500) for i in identities]

    monkeypatch.setattr(scheduler_loop, "speed_test_configs", fake_speed_test_configs)


async def test_run_scan_speed_tests_only_top_n_lowest_latency_working_proxies(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    vless_uri: str,
    trojan_uri: str,
    ss_sip002_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.parser.extract import extract_configs

    identity_of = {
        "vmess": extract_configs(vmess_uri)[0].identity,
        "vless": extract_configs(vless_uri)[0].identity,
        "trojan": extract_configs(trojan_uri)[0].identity,
        "ss": extract_configs(ss_sip002_uri)[0].identity,
    }
    latency_by_identity = {
        identity_of["vless"]: 10,  # lowest -> in top-2
        identity_of["ss"]: 20,  # 2nd lowest -> in top-2
        identity_of["trojan"]: 30,  # not in top-2
        identity_of["vmess"]: 50,  # not in top-2
    }

    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [f"{vmess_uri}\n{vless_uri}\n{trojan_uri}\n{ss_sip002_uri}"]}
    _varying_latency_fake_test_configs(monkeypatch, latency_by_identity)
    speed_calls: list[list[str]] = []
    _speed_kbps_500_fake_speed_test_configs(monkeypatch, speed_calls)
    repo.set_settings(db_conn, {"speedtest_top_n": "2"})

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    assert result.working == 4
    # Stage-c was invoked exactly once, on exactly the 2 lowest-latency
    # identities (VR-7 top-N=2).
    assert speed_calls == [[identity_of["vless"], identity_of["ss"]]]

    rows = {row.identity: row for row in repo.list_proxies(db_conn, status="working")}
    assert rows[identity_of["vless"]].speed_kbps == 500
    assert rows[identity_of["ss"]].speed_kbps == 500
    # The rest ("—" in the UI) got no speed test at all.
    assert rows[identity_of["trojan"]].speed_kbps is None
    assert rows[identity_of["vmess"]].speed_kbps is None


async def test_run_scan_speedtest_top_n_zero_disables_speed_test_entirely(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    vless_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [f"{vmess_uri}\n{vless_uri}"]}
    _all_working_fake_test_configs(monkeypatch)
    speed_calls: list[list[str]] = []
    _speed_kbps_500_fake_speed_test_configs(monkeypatch, speed_calls)
    repo.set_settings(db_conn, {"speedtest_top_n": "0"})

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_scan()

    # speedtest_top_n=0 -> stage-c never even invoked, all speed_kbps null.
    assert speed_calls == []
    rows = repo.list_proxies(db_conn, status="working")
    assert len(rows) == 2
    assert all(row.speed_kbps is None for row in rows)


# --- T26: run_backfill ------------------------------------------------------


async def test_run_backfill_reads_since_live_forward_started_at_minus_minutes(
    db_conn: sqlite3.Connection, db_path: Path
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()

    live_forward_started_at = int(repo.get_setting(db_conn, "live_forward_started_at") or "0")
    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_backfill(60)

    assert telegram.calls == [(1001, live_forward_started_at - 60 * 60)]


async def test_run_backfill_only_reads_enabled_channels(
    db_conn: sqlite3.Connection, db_path: Path
) -> None:
    _seed_channel(db_conn, 1001, "Enabled", enabled=True)
    _seed_channel(db_conn, 2002, "Disabled", enabled=False)
    telegram = FakeTelegramService()

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_backfill(60)

    assert [call[0] for call in telegram.calls] == [1001]


async def test_run_backfill_persists_working_and_dedupes_across_channels(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    _seed_channel(db_conn, 2002, "Channel B")
    telegram = FakeTelegramService()
    # The same config surfaces in both channels' backfilled history — must
    # persist as exactly one row (same cross-channel dedup as run_scan()).
    telegram.history = {1001: [vmess_uri], 2002: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_backfill(60)

    assert _proxy_count(db_conn) == 1
    rows = repo.list_proxies(db_conn, status="working")
    assert rows[0].status == "working"


async def test_run_backfill_does_not_bump_channel_last_scanned_or_configs_found(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    assert _last_scanned(db_conn, 1001) is None
    assert _configs_found(db_conn, 1001) == 0

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_backfill(60)

    # Backfill reads a separate, user-chosen window — it must never advance
    # run_scan()'s own "history since last_scanned" catch-up watermark.
    assert _last_scanned(db_conn, 1001) is None
    assert _configs_found(db_conn, 1001) == 0
    assert _proxy_count(db_conn) == 1


async def test_run_backfill_state_transitions_to_backfilling_then_idle(
    db_conn: sqlite3.Connection, db_path: Path
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    block = asyncio.Event()
    telegram.block_on(block)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    assert scheduler.state == "idle"
    task = asyncio.create_task(scheduler.run_backfill(60))

    for _ in range(1000):
        if telegram.calls:
            break
        await asyncio.sleep(0)
    else:
        pytest.fail("backfill never reached the blocked telegram call")
    assert scheduler.state == "backfilling"

    block.set()
    await task
    assert scheduler.state == "idle"


async def test_run_backfill_waits_for_a_running_scan_to_finish_before_running(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    vless_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    telegram = FakeTelegramService()
    telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    block = asyncio.Event()
    telegram.block_on(block)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    scan_task = asyncio.create_task(scheduler.run_scan())

    for _ in range(1000):
        if telegram.calls:
            break
        await asyncio.sleep(0)
    else:
        pytest.fail("scan never reached the blocked telegram call")
    assert scheduler.is_scanning is True

    # Unlike run_scan()'s own no-op-when-busy queue, a backfill requested
    # while the scan holds the lock genuinely waits (blocking lock acquire)
    # rather than being dropped — this task must still be running (not yet
    # returned) once the underlying scan is unblocked and awaited below.
    backfill_task = asyncio.create_task(scheduler.run_backfill(60))
    await asyncio.sleep(0)
    assert not backfill_task.done()

    block.set()
    await scan_task
    await backfill_task

    # The backfill's own telegram.iter_history call (channel 1001, backfill
    # window) landed after the scan's — proof it actually ran, not just
    # returned "queued" and got dropped.
    assert len(telegram.calls) == 2
    assert scheduler.is_scanning is False
    assert scheduler.state == "idle"


# --- stalled reads must not hold the scan lock for hours --------------------


async def test_run_scan_stops_channel_loop_after_consecutive_read_timeouts(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ids sort ascending, so 1001 is read first, then the three stalled ones.
    _seed_channel(db_conn, 1001, "Healthy")
    _seed_channel(db_conn, 2002, "Stalled A")
    _seed_channel(db_conn, 3003, "Stalled B")
    _seed_channel(db_conn, 4004, "Stalled C")
    _seed_channel(db_conn, 5005, "Never reached")
    telegram = FakeTelegramService()
    telegram.history = {1001: [f"free proxy:\n{vmess_uri}"]}
    telegram.timeout_for = {2002, 3003, 4004, 5005}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    # The three consecutive timeouts break the loop: the healthy channel is
    # still parsed/tested/persisted, the stalled ones and everything after
    # them are simply left for the next cycle.
    assert [call[0] for call in telegram.calls] == [1001, 2002, 3003, 4004]
    assert result.channels_scanned == 1
    assert result.working == 1
    assert _proxy_count(db_conn) == 1
    # Channel 5005 was never read, so its bookkeeping is untouched.
    assert _last_scanned(db_conn, 5005) is None


async def test_run_scan_tolerates_isolated_read_timeouts(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Stalled")
    _seed_channel(db_conn, 2002, "Healthy A")
    _seed_channel(db_conn, 3003, "Healthy B")
    telegram = FakeTelegramService()
    telegram.history = {2002: [f"one:\n{vmess_uri}"], 3003: ["nothing here"]}
    telegram.timeout_for = {1001}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    result = await scheduler.run_scan()

    # Non-consecutive timeouts never abort: the rest of the batch still runs.
    assert result.channels_scanned == 2
    assert _proxy_count(db_conn) == 1


# --- yield-first read order + read-phase progress ---------------------------


class _FakeEventHub:
    """Captures every published frame (T15 EventHub seam), so the read-phase
    `status` payloads can be asserted without a live websocket."""

    def __init__(self) -> None:
        self.frames: list[tuple[str, dict[str, object]]] = []

    def publish(self, event_type: str, payload: dict[str, object]) -> None:
        self.frames.append((event_type, dict(payload)))

    def statuses(self, state: str) -> list[dict[str, object]]:
        return [
            payload
            for event_type, payload in self.frames
            if event_type == "status" and payload["state"] == state
        ]


def _set_configs_found(conn: sqlite3.Connection, channel_id: int, value: int) -> None:
    conn.execute("UPDATE channels SET configs_found = ? WHERE id = ?", (value, channel_id))
    conn.commit()


async def test_run_scan_reads_channels_that_have_yielded_before_first(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1001 sorts before 9001 by id, so id order would read the junk channel
    # first and only reach the producer hours later on a real set.
    _seed_channel(db_conn, 1001, "Never productive")
    _seed_channel(db_conn, 9001, "Has yielded configs")
    _set_configs_found(db_conn, 9001, 500)
    telegram = FakeTelegramService()
    telegram.history = {9001: [f"free proxy:\n{vmess_uri}"], 1001: ["chat only"]}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]
    await scheduler.run_scan()

    assert [call[0] for call in telegram.calls] == [9001, 1001]


async def test_run_scan_publishes_channel_level_read_progress(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "A")
    _seed_channel(db_conn, 2002, "B")
    _seed_channel(db_conn, 3003, "C")
    telegram = FakeTelegramService()
    telegram.history = {2002: [f"proxy:\n{vmess_uri}"]}
    _all_working_fake_test_configs(monkeypatch)
    events = _FakeEventHub()

    scheduler = Scheduler(  # type: ignore[arg-type]
        telegram, db_conn, xray_bin=Path("/fake/xray"), events=events
    )
    await scheduler.run_scan()

    # While reading, `tested`/`total` count channels walked — one frame per
    # channel attempt, so the strip advances instead of sitting at 0/0 for
    # the whole read phase.
    read_phase = [frame for frame in events.statuses("scanning") if frame["total"]]
    assert [frame["tested"] for frame in read_phase] == [0, 1, 2]
    assert {frame["total"] for frame in read_phase} == {3}
    # Then they re-base onto configs for the test phase (1 parsed config).
    testing = events.statuses("testing")
    assert testing[-1]["total"] == 1
    assert testing[-1]["tested"] == 1


async def test_a_stalled_channel_is_demoted_so_the_next_scan_does_not_livelock(
    db_conn: sqlite3.Connection,
    db_path: Path,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The heaviest channels sort first (yield-first) and are exactly the ones
    # that stall; without demotion every cycle opened on them, hit the
    # 3-consecutive-timeout guard and aborted having read nothing.
    _seed_channel(db_conn, 1001, "Stalls every time")
    _seed_channel(db_conn, 2002, "Also stalls")
    _seed_channel(db_conn, 3003, "Readable")
    _set_configs_found(db_conn, 1001, 900)
    _set_configs_found(db_conn, 2002, 800)
    telegram = FakeTelegramService()
    telegram.history = {3003: [f"proxy:\n{vmess_uri}"]}
    telegram.timeout_for = {1001, 2002}
    _all_working_fake_test_configs(monkeypatch)

    scheduler = Scheduler(telegram, db_conn, xray_bin=Path("/fake/xray"))  # type: ignore[arg-type]

    await scheduler.run_scan()
    assert [call[0] for call in telegram.calls] == [1001, 2002, 3003]

    # Second cycle: the two that stalled move behind the readable one.
    telegram.calls.clear()
    await scheduler.run_scan()
    assert [call[0] for call in telegram.calls] == [3003, 1001, 2002]

    assert scheduler._read_failures == {1001: 2, 2002: 2}

    # They still trail while demoted, but a completed read now clears the
    # record — the next cycle is back to the full yield-first order.
    telegram.timeout_for.clear()
    telegram.calls.clear()
    await scheduler.run_scan()
    assert [call[0] for call in telegram.calls] == [3003, 1001, 2002]
    assert scheduler._read_failures == {}

    telegram.calls.clear()
    await scheduler.run_scan()
    assert [call[0] for call in telegram.calls] == [1001, 2002, 3003]
