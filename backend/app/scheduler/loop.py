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
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.parser.extract import extract_configs
from app.parser.models import ParsedConfig
from app.pool import repo
from app.telegram.client import TelegramService
from app.testing.engine import TestResult, test_configs

logger = logging.getLogger(__name__)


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
    ) -> None:
        self._telegram = telegram
        self._conn = conn
        self._xray_bin = xray_bin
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
