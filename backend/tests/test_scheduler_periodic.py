"""Drives T17's three new `Scheduler` surfaces headlessly, mirroring
`test_scheduler.py`'s faked-seam style (no network, no xray, no real
Telethon):

- `next_scan_at`: a fresh `Scheduler` already exposes a future timestamp,
  and `GET /api/scan/status` (`test_scan_routes.py`) returns it — that
  route-level assertion lives over there; this file adds the unit-level
  check plus AC-V6/FR-31's "fresh settings read" behavior.
- `revalidate_working_set()`: seeds a `working` proxy, fakes the engine to
  return `dead` on revalidation, asserts the row flips to `dead` (via repo)
  and a `proxy_remove {id}` event is published.
- `handle_new_message()`: a message containing a config for an ENABLED
  channel is parsed -> tested -> upserted with a `proxy_upsert` published;
  a message for a channel that's either unknown or disabled is ignored.

`scheduler_loop.test_configs` is monkeypatched exactly like
`test_scheduler.py` does; `app.api.events.EventHub` is used directly (no
fake) since it's already a plain, dependency-free pub/sub primitive
(`test_events.py`'s subject).
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from app.api.events import EventHub
from app.parser.extract import extract_configs
from app.pool import repo
from app.scheduler import loop as scheduler_loop
from app.scheduler.loop import Scheduler
from app.testing.engine import TestResult as EngineTestResult


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService` — unused by these tests
    beyond satisfying `Scheduler`'s constructor signature (none of
    `revalidate_working_set`/`handle_new_message`/the `next_scan_at`
    property touch Telegram at all).
    """

    async def iter_history(
        self, channel_id: int, since: int | None, *, oldest_first: bool = False
    ) -> list[str]:
        return []


def _seed_channel(
    conn: sqlite3.Connection, channel_id: int, title: str, *, enabled: bool = True
) -> None:
    seed = repo.ChannelSeed(
        id=channel_id, username=None, title=title, type="channel", member_count=1
    )
    repo.upsert_channels(conn, [seed])
    repo.set_channel_enabled(conn, channel_id, enabled)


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


def _scheduler(
    telegram: FakeTelegramService, conn: sqlite3.Connection, events: EventHub
) -> Scheduler:
    return Scheduler(  # type: ignore[arg-type]
        telegram, conn, xray_bin=Path("/fake/xray"), events=events
    )


# --- next_scan_at (AC-1 groundwork) -----------------------------------


def test_fresh_scheduler_exposes_a_future_next_scan_at(db_conn: sqlite3.Connection) -> None:
    now = int(time.time())

    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())

    # Default scan_interval_min is 15 (T0 seed) -> next_scan_at is roughly
    # now + 15min, definitely in the future and within that window.
    assert now < scheduler.next_scan_at <= now + 15 * 60


def test_next_scan_at_reflects_a_custom_scan_interval_min(db_conn: sqlite3.Connection) -> None:
    db_conn.execute("UPDATE settings SET value = '5' WHERE key = 'scan_interval_min'")
    db_conn.commit()
    now = int(time.time())

    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())

    assert now < scheduler.next_scan_at <= now + 5 * 60


# --- revalidate_working_set (AC-2: drop a now-dead proxy live) --------


async def test_revalidate_drops_now_dead_proxy_and_publishes_remove(
    db_conn: sqlite3.Connection,
    vless_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vless_uri, first_channel=1001)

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
                identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=None
            )
            for cfg in configs  # type: ignore[attr-defined]
        ]

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)

    events = EventHub()
    async with events.subscribe() as queue:
        scheduler = _scheduler(FakeTelegramService(), db_conn, events)
        await scheduler.revalidate_working_set()

        published: list[dict[str, object]] = []
        while not queue.empty():
            published.append(queue.get_nowait())

    # The row was flipped to dead in the DB (repo-level check).
    row = db_conn.execute(
        "SELECT status, fail_count FROM proxies WHERE id = ?", (seeded.id,)
    ).fetchone()
    assert row["status"] == "dead"
    assert row["fail_count"] == 1

    # No longer in the working set.
    assert repo.list_proxies(db_conn, status="working") == []

    # A proxy_remove {id} event was published.
    remove_events = [e for e in published if e["type"] == "proxy_remove"]
    assert len(remove_events) == 1
    assert remove_events[0]["payload"] == {"id": seeded.id}

    # A status frame in the "revalidating" state was also published.
    status_events = [e for e in published if e["type"] == "status"]
    assert any(e["payload"]["state"] == "revalidating" for e in status_events)  # type: ignore[index]


async def test_revalidate_with_no_working_proxies_is_a_noop(db_conn: sqlite3.Connection) -> None:
    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())

    await scheduler.revalidate_working_set()  # must not raise

    assert repo.list_proxies(db_conn, status="working") == []


async def test_revalidate_refreshes_still_working_proxies_without_dropping(
    db_conn: sqlite3.Connection,
    vless_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A")
    seeded = _seed_working_proxy(db_conn, raw_uri=vless_uri, first_channel=1001)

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
                identity=cfg.identity, status="working", latency_ms=99, resolved_ip=None
            )
            for cfg in configs  # type: ignore[attr-defined]
        ]

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)

    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())
    await scheduler.revalidate_working_set()

    rows = repo.list_proxies(db_conn, status="working")
    assert len(rows) == 1
    assert rows[0].id == seeded.id
    assert rows[0].latency_ms == 99  # refreshed by the revalidation pass


# --- handle_new_message (AC-3: live-forward) ---------------------------


async def test_live_forward_upserts_config_for_enabled_channel_and_publishes(
    db_conn: sqlite3.Connection,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A", enabled=True)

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
                identity=cfg.identity, status="working", latency_ms=13, resolved_ip=None
            )
            for cfg in configs  # type: ignore[attr-defined]
        ]

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)

    events = EventHub()
    async with events.subscribe() as queue:
        scheduler = _scheduler(FakeTelegramService(), db_conn, events)
        await scheduler.handle_new_message(1001, f"fresh proxy:\n{vmess_uri}")

        published: list[dict[str, object]] = []
        while not queue.empty():
            published.append(queue.get_nowait())

    rows = repo.list_proxies(db_conn, status="working")
    assert len(rows) == 1
    assert rows[0].latency_ms == 13
    assert rows[0].first_channel == 1001

    upsert_events = [e for e in published if e["type"] == "proxy_upsert"]
    assert len(upsert_events) == 1
    assert upsert_events[0]["payload"]["status"] == "working"  # type: ignore[index]
    assert upsert_events[0]["payload"]["id"] == rows[0].id  # type: ignore[index]


async def test_live_forward_ignores_message_for_disabled_channel(
    db_conn: sqlite3.Connection,
    vmess_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A", enabled=False)

    called = False

    async def fail_if_called(*args: object, **kwargs: object) -> list[EngineTestResult]:
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(scheduler_loop, "test_configs", fail_if_called)

    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())
    await scheduler.handle_new_message(1001, f"fresh proxy:\n{vmess_uri}")

    assert called is False  # never even reached the test engine
    assert repo.list_proxies(db_conn, status="working") == []


async def test_live_forward_ignores_message_for_unknown_channel(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = False

    async def fail_if_called(*args: object, **kwargs: object) -> list[EngineTestResult]:
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(scheduler_loop, "test_configs", fail_if_called)

    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())
    await scheduler.handle_new_message(9999, f"fresh proxy:\n{vmess_uri}")

    assert called is False
    assert repo.list_proxies(db_conn, status="working") == []


async def test_live_forward_with_no_configs_in_text_is_a_noop(
    db_conn: sqlite3.Connection,
) -> None:
    _seed_channel(db_conn, 1001, "Channel A", enabled=True)
    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())

    await scheduler.handle_new_message(1001, "just chatting, no links here")  # must not raise

    assert repo.list_proxies(db_conn, status="working") == []


async def test_live_forward_swallows_engine_exceptions(
    db_conn: sqlite3.Connection, vmess_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ARCH §7: a live-forward failure must never propagate — Telethon's
    own event-dispatch loop awaits `handle_new_message` directly.
    """
    _seed_channel(db_conn, 1001, "Channel A", enabled=True)

    async def boom(*args: object, **kwargs: object) -> list[EngineTestResult]:
        raise RuntimeError("simulated engine failure")

    monkeypatch.setattr(scheduler_loop, "test_configs", boom)

    scheduler = _scheduler(FakeTelegramService(), db_conn, EventHub())

    await scheduler.handle_new_message(1001, f"fresh proxy:\n{vmess_uri}")  # must not raise
