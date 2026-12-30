"""Drives `app.scheduler.loop.Scheduler.run_manual_test()` headlessly (003
Task 2), mirroring `test_scheduler.py`/`test_scheduler_periodic.py`'s
faked-seam style: `test_configs`/`speed_test_configs` are monkeypatched on
`app.scheduler.loop`, never spawning real xray; `app.api.events.EventHub`
is used directly (a plain, dependency-free pub/sub primitive) to capture
published WS frames.

Covers all four Task 2 acceptance criteria:
- latency mode refreshes an already-`working` proxy's `latency_ms`/
  `last_tested` and publishes `proxy_upsert`.
- latency mode flips an `untested` proxy that now fails to `dead` and
  publishes `proxy_remove {id}`.
- `mode="speed"` forces `speed_kbps` onto the persisted row even with
  `speedtest_top_n=0` (proves the top-N gate is bypassed).
- a manual test requested while the single-scan lock is held (a slow
  `run_backfill`) queues behind it rather than running concurrently.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from app.api.events import EventHub
from app.parser.extract import extract_configs
from app.pool import repo
from app.scheduler import loop as scheduler_loop
from app.scheduler.loop import Scheduler
from app.testing.engine import SpeedResult as EngineSpeedResult
from app.testing.engine import TestResult as EngineTestResult


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService` — `run_manual_test` never
    touches Telegram at all, but `Scheduler.__init__` still needs one.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[int, int | None]] = []
        self._block_event: asyncio.Event | None = None

    def block_on(self, event: asyncio.Event) -> None:
        self._block_event = event

    async def iter_history(
        self, channel_id: int, since: int | None, *, oldest_first: bool = False
    ) -> list[str]:
        self.calls.append((channel_id, since))
        if self._block_event is not None:
            await self._block_event.wait()
        return []


def _seed_channel(conn: sqlite3.Connection, channel_id: int, title: str) -> None:
    seed = repo.ChannelSeed(
        id=channel_id, username=None, title=title, type="channel", member_count=1
    )
    repo.upsert_channels(conn, [seed])
    repo.set_channel_enabled(conn, channel_id, True)


def _seed_working_proxy(
    conn: sqlite3.Connection, *, raw_uri: str, first_channel: int | None
) -> repo.ProxyRow:
    cfg = extract_configs(raw_uri)[0]
    now = int(time.time())
    repo.upsert_working_proxies(
        conn,
        [
            repo.ProxyUpsert(
                identity=cfg.identity,
                raw_uri=cfg.raw_uri,
                protocol=cfg.protocol,
                address=cfg.address,
                port=cfg.port,
                remark=cfg.remark,
                transport=cfg.transport,
                security=cfg.security,
                latency_ms=42,
                first_channel=first_channel,
                first_seen=now,
                last_tested=now,
            )
        ],
    )
    working = repo.list_proxies(conn, status="working")
    return next(row for row in working if row.identity == cfg.identity)


def _seed_untested_proxy(conn: sqlite3.Connection, *, raw_uri: str) -> repo.ProxyRow:
    """Insert a raw `untested` row directly (no upsert helper targets that
    status — manual test is the one caller that needs to seed it).
    """
    cfg = extract_configs(raw_uri)[0]
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO proxies (
            identity, raw_uri, protocol, address, port, remark, transport,
            security, status, first_channel, first_seen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'untested', NULL, ?)
        """,
        (
            cfg.identity,
            cfg.raw_uri,
            cfg.protocol,
            cfg.address,
            cfg.port,
            cfg.remark,
            cfg.transport,
            cfg.security,
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT id FROM proxies WHERE identity = ?", (cfg.identity,)).fetchone()
    rows = repo.list_proxies_by_ids(conn, [row["id"]])
    return rows[0]


def _scheduler(
    telegram: FakeTelegramService, conn: sqlite3.Connection, events: EventHub
) -> Scheduler:
    return Scheduler(  # type: ignore[arg-type]
        telegram, conn, xray_bin=Path("/fake/xray"), events=events
    )


def _fake_test_configs_by_identity(monkeypatch: pytest.MonkeyPatch, working: set[str]) -> None:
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
            if cfg.identity in working:
                results.append(
                    EngineTestResult(
                        identity=cfg.identity,
                        status="working",
                        latency_ms=99,
                        resolved_ip="203.0.113.1",
                    )
                )
            else:
                results.append(
                    EngineTestResult(
                        identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=None
                    )
                )
        return results

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)


def _fake_speed_test_configs(monkeypatch: pytest.MonkeyPatch, kbps: int) -> list[list[str]]:
    calls: list[list[str]] = []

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
        return [EngineSpeedResult(identity=i, speed_kbps=kbps) for i in identities]

    monkeypatch.setattr(scheduler_loop, "speed_test_configs", fake_speed_test_configs)
    return calls


# --- AC 1: latency refresh + proxy_upsert -------------------------------


async def test_run_manual_test_refreshes_latency_and_publishes_upsert(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vmess_uri, first_channel=1001)
    assert seeded.latency_ms == 42
    cfg = extract_configs(vmess_uri)[0]
    _fake_test_configs_by_identity(monkeypatch, working={cfg.identity})

    telegram = FakeTelegramService()
    events = EventHub()
    async with events.subscribe() as queue:
        scheduler = _scheduler(telegram, db_conn, events)
        await scheduler.run_manual_test([seeded.id], "latency")

        published: list[dict[str, object]] = []
        while not queue.empty():
            published.append(queue.get_nowait())

    refreshed = repo.list_proxies_by_ids(db_conn, [seeded.id])
    assert len(refreshed) == 1
    assert refreshed[0].latency_ms == 99
    assert refreshed[0].last_tested is not None
    assert refreshed[0].last_tested >= seeded.last_tested  # type: ignore[operator]
    assert refreshed[0].status == "working"

    upsert_events = [e for e in published if e["type"] == "proxy_upsert"]
    assert len(upsert_events) == 1
    assert upsert_events[0]["payload"]["id"] == seeded.id  # type: ignore[index]
    assert upsert_events[0]["payload"]["latency_ms"] == 99  # type: ignore[index]

    assert scheduler.state == "idle"


# --- AC 2: dead-flip of an untested proxy + proxy_remove ------------------


async def test_run_manual_test_flips_untested_proxy_to_dead_and_publishes_remove(
    db_conn: sqlite3.Connection, vless_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = _seed_untested_proxy(db_conn, raw_uri=vless_uri)
    assert seeded.status == "untested"
    _fake_test_configs_by_identity(monkeypatch, working=set())  # everything dead

    telegram = FakeTelegramService()
    events = EventHub()
    async with events.subscribe() as queue:
        scheduler = _scheduler(telegram, db_conn, events)
        await scheduler.run_manual_test([seeded.id], "latency")

        published: list[dict[str, object]] = []
        while not queue.empty():
            published.append(queue.get_nowait())

    refreshed = repo.list_proxies_by_ids(db_conn, [seeded.id])
    assert len(refreshed) == 1
    assert refreshed[0].status == "dead"
    assert refreshed[0].fail_count == 1

    remove_events = [e for e in published if e["type"] == "proxy_remove"]
    assert len(remove_events) == 1
    assert remove_events[0]["payload"] == {"id": seeded.id}


# --- transient proxy_testing badge frames --------------------------------


async def test_run_manual_test_emits_transient_proxy_testing_on_then_off(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vmess_uri, first_channel=1001)
    cfg = extract_configs(vmess_uri)[0]
    _fake_test_configs_by_identity(monkeypatch, working={cfg.identity})

    telegram = FakeTelegramService()
    events = EventHub()
    async with events.subscribe() as queue:
        scheduler = _scheduler(telegram, db_conn, events)
        await scheduler.run_manual_test([seeded.id], "latency")

        published: list[dict[str, object]] = []
        while not queue.empty():
            published.append(queue.get_nowait())

    testing = [e for e in published if e["type"] == "proxy_testing"]
    # Exactly one "on" then one "off", both carrying the resolved id set.
    assert [e["payload"]["testing"] for e in testing] == [True, False]  # type: ignore[index]
    assert testing[0]["payload"]["ids"] == [seeded.id]  # type: ignore[index]
    assert testing[0]["payload"]["mode"] == "latency"  # type: ignore[index]
    assert testing[-1]["payload"]["ids"] == [seeded.id]  # type: ignore[index]


# --- AC 3: mode="speed" forced even with speedtest_top_n=0 ----------------


async def test_run_manual_test_speed_mode_sets_speed_kbps_with_top_n_zero(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vmess_uri, first_channel=1001)
    cfg = extract_configs(vmess_uri)[0]
    _fake_test_configs_by_identity(monkeypatch, working={cfg.identity})
    speed_calls = _fake_speed_test_configs(monkeypatch, kbps=777)
    repo.set_settings(db_conn, {"speedtest_top_n": "0"})

    telegram = FakeTelegramService()
    scheduler = _scheduler(telegram, db_conn, EventHub())
    await scheduler.run_manual_test([seeded.id], "speed")

    # Stage-c WAS invoked despite speedtest_top_n=0 — the manual-test path
    # bypasses that gate entirely.
    assert speed_calls == [[cfg.identity]]
    refreshed = repo.list_proxies_by_ids(db_conn, [seeded.id])
    assert refreshed[0].speed_kbps == 777


async def test_run_manual_test_latency_mode_does_not_invoke_speed_test(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vmess_uri, first_channel=1001)
    cfg = extract_configs(vmess_uri)[0]
    _fake_test_configs_by_identity(monkeypatch, working={cfg.identity})
    speed_calls = _fake_speed_test_configs(monkeypatch, kbps=777)

    telegram = FakeTelegramService()
    scheduler = _scheduler(telegram, db_conn, EventHub())
    await scheduler.run_manual_test([seeded.id], "latency")

    assert speed_calls == []


# --- AC 4: queued behind the single-scan lock, not concurrent -------------


async def test_run_manual_test_queues_behind_a_running_backfill(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vmess_uri, first_channel=1001)
    cfg = extract_configs(vmess_uri)[0]
    _fake_test_configs_by_identity(monkeypatch, working={cfg.identity})

    telegram = FakeTelegramService()
    block = asyncio.Event()
    telegram.block_on(block)

    scheduler = _scheduler(telegram, db_conn, EventHub())
    backfill_task = asyncio.create_task(scheduler.run_backfill(60))

    for _ in range(1000):
        if telegram.calls:
            break
        await asyncio.sleep(0)
    else:
        pytest.fail("backfill never reached the blocked telegram call")
    assert scheduler.is_scanning is True

    manual_task = asyncio.create_task(scheduler.run_manual_test([seeded.id], "latency"))
    # Give the manual-test task every chance to run if it (incorrectly)
    # didn't block on the lock.
    for _ in range(50):
        await asyncio.sleep(0)
    assert not manual_task.done()
    # Proof the manual test genuinely hasn't started its own body yet: the
    # scheduler's state is still "backfilling", never "testing", while the
    # backfill holds the lock.
    assert scheduler.state == "backfilling"

    block.set()
    await backfill_task
    await manual_task

    refreshed = repo.list_proxies_by_ids(db_conn, [seeded.id])
    assert refreshed[0].latency_ms == 99
    assert scheduler.is_scanning is False
    assert scheduler.state == "idle"
