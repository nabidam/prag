"""The single orchestrator of parse -> test -> persist (ARCHITECTURE.md §2
`scheduler/loop.py` row — "the scheduler is the only thing that
orchestrates parse->test->persist").

T11 scope: the manual-scan path only (`Scheduler.run_scan()`). Per enabled
channel: read new history via the telegram service (`iter_history`), parse
it with `parser.extract.extract_configs` (pure), stage-test the batch with
`testing.engine.test_configs` (bounded pool), and persist `working` results
+ channel bookkeeping through `pool/repo.py` (the only module that writes
SQL). This module holds no SQL itself and never imports Telethon — it only
calls the `telegram`/`testing`/`pool` service objects/functions, per the
ARCH §2 boundary rule.

Not built here (later chunks): the periodic timer (T17), live-forward
(T17/T26), revalidation of the already-working set (FR-19's second half),
geo lookup, and backfill's user-chosen window (T26).

T15 adds best-effort WS event publishing (ARCH §4 WS table, §6 dependency
graph): `status` frames at scan phase transitions and one `proxy_upsert`
per resolved working proxy, via an optional `EventHub` (`app.api.events`)
threaded into the constructor. Importing `EventHub` here reads as crossing
the "no scheduler -> api edge" boundary rule at first glance, but ARCH §6
draws this exact edge explicitly ("scheduler/engine -> api/events.py
(publish)", "events.py decouples producers... from the WS consumer") —
that rule is about `api/routes.py`/`api/models.py` (the REST/business
layer this module must never reach into, e.g. building a `ProxyResponse`),
not `api/events.py` (a plain pub/sub primitive with no business logic).
`events` defaults to `None` so every existing `Scheduler(...)` call site in
`test_scheduler.py`/`test_scan_routes.py` keeps compiling unchanged; a
`None` hub makes every publish a no-op.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.api.events import EventHub
from app.parser.extract import extract_configs
from app.parser.models import ParsedConfig
from app.pool import repo
from app.telegram.client import TelegramService
from app.testing.engine import TestResult, test_configs

logger = logging.getLogger(__name__)


def _proxy_row_to_upsert_payload(row: repo.ProxyRow) -> dict[str, Any]:
    """Build the WS `proxy_upsert` payload (ARCH §4: "one proxy row, same
    shape as GET item") directly from a `repo.ProxyRow` rather than by
    importing `api/models.py::ProxyResponse` (ARCH §2 boundary rule: no
    `scheduler -> api/routes.py|api/models.py` edge). This intentionally
    duplicates `api/routes.py::_to_proxy_response`'s field list/order — the
    small duplication the task spec calls out as the accepted tradeoff for
    keeping that boundary. `identity`/`first_channel`/`first_seen`/
    `fail_count` (DB-internal columns on `ProxyRow`) are deliberately
    excluded, matching the GET `/api/proxies` item shape exactly.
    """
    return {
        "id": row.id,
        "protocol": row.protocol,
        "address": row.address,
        "port": row.port,
        "remark": row.remark,
        "transport": row.transport,
        "security": row.security,
        "status": row.status,
        "latency_ms": row.latency_ms,
        "speed_kbps": row.speed_kbps,
        "country_code": row.country_code,
        "pinned": row.pinned,
        "first_channel_title": row.first_channel_title,
        "last_tested": row.last_tested,
        "raw_uri": row.raw_uri,
    }


@dataclass(frozen=True)
class ScanResult:
    """What one `run_scan()` call actually did — useful for logging/tests.
    T12's `GET /api/scan/status` reads the scheduler's live `is_scanning`/
    `is_queued` properties instead of this return value (that endpoint is
    out of scope here).
    """

    started: bool
    channels_scanned: int
    configs_parsed: int
    proxies_inserted: int
    working: int
    dead: int


class Scheduler:
    """Owns the single-scan lock + the manual scan path (ARCH §1/§2).

    Constructed with its dependencies explicitly (the telegram service, the
    open DB connection, and the xray binary path) rather than reaching into
    `app.state` itself — T12 constructs one of these in the app lifespan and
    holds it on `app.state.scheduler`; that wiring is not this task's scope.
    """

    def __init__(
        self,
        telegram: TelegramService,
        conn: sqlite3.Connection,
        *,
        xray_bin: Path,
        events: EventHub | None = None,
    ) -> None:
        self._telegram = telegram
        self._conn = conn
        self._xray_bin = xray_bin
        # T15: optional so every pre-T15 `Scheduler(...)` call site keeps
        # compiling unchanged (see module docstring). `None` -> every
        # `_publish` call below is a no-op.
        self._events = events
        self._lock = asyncio.Lock()
        self._queued = False
        # T12 status-poll progress (ARCH §4 `GET /api/scan/status`): coarse,
        # phase-level counters, NOT per-config streaming progress — genuine
        # incremental progress would need a callback hook threaded through
        # `testing/engine.py`'s bounded `asyncio.gather` batch, which is
        # deferred to the WS live-push work (T15/T16) rather than added
        # here. `total` becomes known once parsing finishes; `tested` jumps
        # from 0 to `total` when the whole `test_configs` batch resolves
        # (it's one bounded-concurrency gather, not incremental). That is
        # still enough for the REST status poll to visibly ADVANCE across a
        # scan's phases: idle -> scanning -> testing(total known, tested=0)
        # -> testing(tested==total) -> idle.
        self._state: Literal["idle", "scanning", "testing"] = "idle"
        self._channel: int | None = None
        self._tested = 0
        self._total = 0

    @property
    def is_scanning(self) -> bool:
        """True while a scan holds the single-scan lock (T12 status poll)."""
        return self._lock.locked()

    @property
    def is_queued(self) -> bool:
        """True if a `run_scan()` call was turned away while one was already
        running, and hasn't yet been superseded by a fresh call (T12 status
        poll surfaces this so the UI can show "queued").
        """
        return self._queued

    @property
    def state(self) -> Literal["idle", "scanning", "testing"]:
        """Current scan phase (T12 status poll `state` field). `idle`
        between scans; `scanning` while reading channel history;
        `testing` while the test engine batch is running.
        `revalidating`/`backfilling` (ARCH §4's other two states) aren't
        reachable yet — those are T17/T26 scope.
        """
        return self._state

    @property
    def channel(self) -> int | None:
        """The channel currently being read during the `scanning` phase,
        else `None` (T12 status poll `channel` field, ARCH §4 optional)."""
        return self._channel

    @property
    def tested(self) -> int:
        """Configs tested so far this scan (T12 status poll `tested`
        field) — see the coarse-progress note in `__init__`."""
        return self._tested

    @property
    def total(self) -> int:
        """Total configs to test this scan, known once parsing finishes
        (T12 status poll `total` field); `0` before that point."""
        return self._total

    def _publish(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Best-effort publish to the event hub (T15). `EventHub.publish`
        itself already never blocks/raises (`api/events.py`), but this is
        the scan's own safety net per the task spec's "a publish failure
        can never break a scan" requirement — any future bug in a payload
        builder here must never abort an in-flight scan.
        """
        if self._events is None:
            return
        try:
            self._events.publish(event_type, payload)
        except Exception:
            logger.exception("scheduler.publish_failed type=%s", event_type)

    def _publish_status(self) -> None:
        """Publish the current phase as a `status` WS frame (ARCH §4 WS
        table). `next_scan_at` is always `None` here — the periodic timer
        that fills it in is T17 scope (this task's contract explicitly
        pins it to `null` at T15).
        """
        self._publish(
            "status",
            {
                "state": self._state,
                "channel": self._channel,
                "tested": self._tested,
                "total": self._total,
                "next_scan_at": None,
            },
        )

    async def run_scan(self) -> ScanResult:
        """The manual-scan path (ARCH §2, FR-19/20).

        If a scan is already running, this call is a NO-OP: it flips
        `is_queued` and returns immediately WITHOUT blocking on the lock and
        WITHOUT touching Telegram/the engine/the DB (AC: "does not run
        concurrently"). The `self._lock.locked()` check followed by
        `async with self._lock` below is race-free under asyncio's
        single-threaded cooperative scheduling: acquiring an unlocked
        `asyncio.Lock` completes synchronously (no suspension point) before
        any other coroutine gets a chance to run, so nothing can slip
        between the check and the acquire.
        """
        if self._lock.locked():
            self._queued = True
            logger.info("scheduler.scan_queued")
            return ScanResult(
                started=False,
                channels_scanned=0,
                configs_parsed=0,
                proxies_inserted=0,
                working=0,
                dead=0,
            )
        async with self._lock:
            self._queued = False
            return await self._run_scan_locked()

    async def _run_scan_locked(self) -> ScanResult:
        """Only ever runs with `self._lock` held — `async with` in
        `run_scan` guarantees the lock is released in a `finally` even if
        this raises (ARCH §7 "the single-scan lock is always released in
        `finally`"). This wrapper carries the analogous guarantee for the
        T12 status-poll phase: `state`/`channel`/`tested`/`total` always
        reset to idle/0 once the scan ends, success or failure.
        """
        self._state = "scanning"
        self._channel = None
        self._tested = 0
        self._total = 0
        try:
            return await self._run_scan_body()
        finally:
            self._state = "idle"
            self._channel = None
            # T15: back-to-idle `status` frame at scan end (AC-1 "status
            # frames ... with the GET-item shape" — this covers the
            # "state" side; runs whether the scan body returned normally
            # or raised, mirroring the lock-release guarantee above).
            self._publish_status()

    async def _run_scan_body(self) -> ScanResult:
        """The actual scan body (ARCH §2, FR-19/20) — T11 logic, with T12
        status-poll progress bookkeeping (`self._channel` while reading
        each channel's history; `self._state`/`self._total`/`self._tested`
        around the test phase) layered in.
        """
        all_channels = await asyncio.to_thread(repo.list_channels, self._conn)
        channels = [c for c in all_channels if c.enabled]
        if not channels:
            logger.info("scheduler.scan_no_enabled_channels")
            return ScanResult(
                started=True,
                channels_scanned=0,
                configs_parsed=0,
                proxies_inserted=0,
                working=0,
                dead=0,
            )

        settings = await asyncio.to_thread(repo.get_all_settings, self._conn)
        test_workers = int(settings["test_workers"])
        connect_timeout_s = float(settings["connect_timeout_s"])
        probe_timeout_s = float(settings["probe_timeout_s"])
        probe_url = settings["probe_url"]

        now = int(time.time())
        per_channel_configs: dict[int, list[ParsedConfig]] = {}
        for channel in channels:
            self._channel = channel.id
            # T15: `status` frame entering/advancing through the scanning
            # phase, with the channel currently being read (ARCH §4
            # `channel?` field).
            self._publish_status()
            try:
                messages = await self._telegram.iter_history(channel.id, channel.last_scanned)
            except Exception:
                # ARCH §7 scheduler resilience: an exception reading one
                # channel is logged and skipped, the cycle continues — this
                # channel's bookkeeping simply isn't updated this round, so
                # the next scan retries from the same `last_scanned`.
                logger.exception("scheduler.channel_history_failed channel=%s", channel.id)
                continue
            parsed: list[ParsedConfig] = []
            for text in messages:
                parsed.extend(extract_configs(text))
            per_channel_configs[channel.id] = parsed
            logger.info(
                "scheduler.channel_parsed channel=%s messages=%d configs=%d",
                channel.id,
                len(messages),
                len(parsed),
            )
        self._channel = None

        # Dedup within this scan batch BEFORE testing: the same identity
        # showing up in two channels must be tested (and later persisted)
        # exactly once, not twice (AC: "yields exactly one proxy row"). The
        # first channel (in stable id order) that carried an identity this
        # scan is recorded as its `first_channel` for newly-inserted rows.
        unique_by_identity: dict[str, ParsedConfig] = {}
        first_channel_by_identity: dict[str, int] = {}
        for channel_id, parsed in per_channel_configs.items():
            for cfg in parsed:
                if cfg.identity not in unique_by_identity:
                    unique_by_identity[cfg.identity] = cfg
                    first_channel_by_identity[cfg.identity] = channel_id

        configs_parsed_total = sum(len(v) for v in per_channel_configs.values())
        unique_configs = list(unique_by_identity.values())

        self._state = "testing"
        self._total = len(unique_configs)
        self._tested = 0
        # T15: `status` frame entering the testing phase (`total` now
        # known, `tested=0`).
        self._publish_status()
        results: list[TestResult] = []
        if unique_configs:
            results = await test_configs(
                unique_configs,
                xray_bin=self._xray_bin,
                test_workers=test_workers,
                connect_timeout_s=connect_timeout_s,
                probe_timeout_s=probe_timeout_s,
                probe_url=probe_url,
            )
        self._tested = len(results)
        # T15: `status` frame after the whole bounded-concurrency batch
        # resolves (`tested == total` — this engine batch isn't
        # per-config incremental, see the T12 status-poll note in
        # `__init__`, so this is the one point progress actually jumps).
        self._publish_status()

        # Only `working` results are persisted (T11 "not doing: no
        # revalidation" — `dead` configs are simply not stored at this
        # stage; a later chunk owns revalidating/dropping already-stored
        # proxies).
        working_upserts = [
            repo.ProxyUpsert(
                identity=result.identity,
                raw_uri=unique_by_identity[result.identity].raw_uri,
                protocol=unique_by_identity[result.identity].protocol,
                address=unique_by_identity[result.identity].address,
                port=unique_by_identity[result.identity].port,
                remark=unique_by_identity[result.identity].remark,
                transport=unique_by_identity[result.identity].transport,
                security=unique_by_identity[result.identity].security,
                latency_ms=result.latency_ms,
                first_channel=first_channel_by_identity[result.identity],
                first_seen=now,
                last_tested=now,
            )
            for result in results
            if result.status == "working"
        ]
        working_count = len(working_upserts)
        dead_count = sum(1 for result in results if result.status == "dead")

        inserted = 0
        if working_upserts:
            inserted = await asyncio.to_thread(
                repo.upsert_working_proxies, self._conn, working_upserts
            )
            # T15: one `proxy_upsert` WS frame per resolved (working)
            # proxy this scan (AC-1). Simplest interpretation that stays
            # inside this task's file scope (engine.py is explicitly not
            # modified here, so there's no per-config streaming callback
            # threaded through the bounded-concurrency gather): re-read
            # the now-persisted working rows and publish only the ones
            # THIS scan's batch touched (matched by identity) — the
            # working table can already hold untouched rows from earlier
            # scans that must not be re-broadcast.
            touched_identities = {u.identity for u in working_upserts}
            working_rows = await asyncio.to_thread(
                repo.list_proxies, self._conn, status="working"
            )
            for row in working_rows:
                if row.identity in touched_identities:
                    self._publish("proxy_upsert", _proxy_row_to_upsert_payload(row))

        for channel_id, parsed in per_channel_configs.items():
            await asyncio.to_thread(
                repo.bump_channel_scan_stats,
                self._conn,
                channel_id,
                scanned_at=now,
                configs_found_delta=len(parsed),
            )

        logger.info(
            "scheduler.scan_done channels=%d configs=%d working=%d dead=%d inserted=%d",
            len(per_channel_configs),
            configs_parsed_total,
            working_count,
            dead_count,
            inserted,
        )
        return ScanResult(
            started=True,
            channels_scanned=len(per_channel_configs),
            configs_parsed=configs_parsed_total,
            proxies_inserted=inserted,
            working=working_count,
            dead=dead_count,
        )
