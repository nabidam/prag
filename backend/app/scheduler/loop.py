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

T17 adds the unattended periodic loop (`run_periodic()`), revalidation of
the already-working set (`revalidate_working_set()`, FR-19's second half),
and the live-forward ingest path (`handle_new_message()`, FR-3/18). The
periodic loop and live-forward path are both started/wired from
`main.py`'s lifespan (an authorized deviation from this task's predicted
file list — see TASKS.md T17). Revalidation is deliberately only ever run
from the periodic cycle, not from the manual `run_scan()` path (`POST
/api/scan`) — the task's own design guidance frames "periodic cycle =
catch-up + revalidation" as the periodic loop's shape, and `run_scan()`'s
existing contract (no revalidation) is already relied on by T11/T12/T15's
tests, so changing it here would be an unrequested behavior change on a
frozen contract rather than an ambiguity to resolve simplest-interpretation
style. Live-forward is a lightweight, best-effort path that never takes
the single-scan lock (a live message must not queue behind a scheduled
scan cycle).

T19 adds the geo lookup (ARCH §2/§7, EC-10, NFR-9): every place this
module builds a `working` `repo.ProxyUpsert` (catch-up in
`_run_scan_body`, revalidation in `revalidate_working_set`, live-forward
in `_handle_new_message_unsafe`) now also resolves `country_code` from
that `TestResult`'s stage-a `resolved_ip` via `geo/lookup.py`'s pure
`country_for_ip` — no second DNS lookup, and this module is still the only
one orchestrating parse -> test -> persist; `geo/lookup.py` itself touches
nothing but the local mmdb (CONVENTIONS "geo stays pure/leaf"). The
blocking mmdb read is wrapped in `asyncio.to_thread` here (the caller's
job per CONVENTIONS) via the `_country_codes_for` helper below.
`geolite_db` defaults to `None` so every pre-T19 `Scheduler(...)` call
site (this module's existing tests) keeps compiling unchanged — same
pattern as T15's `events: EventHub | None = None` — and a `None` db means
every lookup this batch does is a no-op miss, without even trying to open
a reader.

T24 adds stage-c speed testing (FR-17, VR-7) via `_speed_test_top_n`,
called only from `_run_scan_body`'s catch-up path (not revalidation or
live-forward — PLAN C4 scopes stage-c to "not a global sortable metric",
and the catch-up batch is the one place a fresh `test_configs` run just
produced a full latency-ranked batch to pick a top-N from). Settings are
re-read fresh every cycle already (T17/AC-V6), so a saved
`speedtest_top_n` change applies starting the next cycle like every other
runtime-tunable knob.

T26 adds the user-triggered backfill path (`run_backfill()` /
`_run_backfill_body()`, ARCH §4 `POST /api/backfill`, F3): a user-chosen
minutes window read via the same `iter_history` seam `_run_scan_body`
already uses, blocking on the single-scan lock so a backfill requested
while a scan is running genuinely runs after it (see `run_backfill`'s own
docstring for why that's a different queue shape than `run_scan()`'s).

003 Task 2 adds the manual-test path (`run_manual_test()` /
`_run_manual_test_body()`, `POST /api/proxies/test`): a scoped revalidation
over an explicit, user-selected proxy-id set (any status, not just
`working`), reusing `revalidate_working_set`'s reparse -> test ->
dead/upsert shape but keyed off `repo.list_proxies_by_ids` instead of "the
whole working table", and `run_backfill`'s blocking single-scan-lock
acquire (queue behind a running scan/backfill, never dropped). Reuses the
existing `"testing"` phase literal — no new `state` value, since this is,
mechanically, the same kind of parse->test->persist batch the `testing`
state already names. `mode="speed"` forces stage-c speed-testing on the
WHOLE selected working subset, bypassing `_speed_test_top_n`'s gate
entirely (that gate is a catch-up-only heuristic for picking a scorable
subset out of a big scan batch; a manual test's batch is already the exact
set the user asked to speed-test). Failures use `repo.mark_proxy_tested_dead`
(Task 1), not `mark_proxy_dead` — the selected set may include
`untested`/already-`dead` rows that `mark_proxy_dead`'s `status='working'`
guard would silently ignore.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app import db
from app.api.events import EventHub
from app.geo.lookup import country_for_ip
from app.parser.extract import extract_configs
from app.parser.models import ParsedConfig
from app.pool import repo
from app.telegram.client import HistoryTimeout, TelegramService
from app.testing.engine import SpeedResult, TestResult, speed_test_configs, test_configs

logger = logging.getLogger(__name__)

# A stalled Telegram read (`telegram/client.py::_HISTORY_TIMEOUT_S`) is
# skipped and the cycle moves on — one flaky channel must not cost the whole
# scan. But a *dead* tunnel makes every read stall, and then grinding through
# ~500 channels at one timeout each holds the single-scan lock for hours
# (the UI shows an endless scan; manual scans just report `queued`). After
# this many CONSECUTIVE read timeouts the channel loop stops: what was read
# so far is still parsed/tested/persisted, and untouched channels keep their
# old `last_scanned` so the next cycle retries them.
_MAX_CONSECUTIVE_READ_TIMEOUTS = 3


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


# T17: matches `pool/repo.py`'s seeded default for `scan_interval_min` —
# the fallback used both for a fresh `Scheduler`'s very first `next_scan_at`
# estimate (before `run_periodic()` has completed even one iteration) and
# for a corrupted/missing settings row mid-run (ARCH §7: a bad settings
# value must never crash the unattended loop).
_DEFAULT_SCAN_INTERVAL_MIN = 15


def _read_scan_interval_min(conn: sqlite3.Connection) -> int:
    """Read `scan_interval_min` fresh from settings (AC-V6/FR-31 — re-read
    at the start of every cycle so a saved settings change applies
    starting the NEXT cycle, never mid-cycle), falling back to the seeded
    default on a missing or non-numeric/non-positive value rather than
    raising.
    """
    value = repo.get_setting(conn, "scan_interval_min")
    if value is None:
        return _DEFAULT_SCAN_INTERVAL_MIN
    try:
        parsed = int(value)
    except ValueError:
        logger.warning("scheduler.invalid_scan_interval_min value=%r", value)
        return _DEFAULT_SCAN_INTERVAL_MIN
    return parsed if parsed > 0 else _DEFAULT_SCAN_INTERVAL_MIN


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
        geolite_db: Path | None = None,
    ) -> None:
        self._telegram = telegram
        self._conn = conn
        self._xray_bin = xray_bin
        # T15: optional so every pre-T15 `Scheduler(...)` call site keeps
        # compiling unchanged (see module docstring). `None` -> every
        # `_publish` call below is a no-op.
        self._events = events
        # T19: optional for the same reason (see module docstring). `None`
        # -> `_country_codes_for` returns an all-miss batch without trying
        # to open a reader (matches "missing DB" degrading to a geo-miss,
        # ARCH §7 EC-10, rather than raising).
        self._geolite_db = geolite_db
        self._lock = asyncio.Lock()
        self._queued = False
        # T12 status-poll progress (ARCH §4 `GET /api/scan/status`): coarse,
        # phase-level counters, NOT per-config streaming progress — genuine
        # incremental progress would need a callback hook threaded through
        # `testing/engine.py`'s bounded `asyncio.gather` batch, which is
        # deferred to the WS live-push work (T15/T16) rather than added
        # here. The counters are re-based per phase: while `scanning` they
        # count CHANNELS read / channels to read (incremented per channel
        # attempt, so the read phase visibly advances); from `testing` on
        # they count configs — `total` becomes known once parsing finishes
        # and `tested` jumps from 0 to `total` when the whole
        # `test_configs` batch resolves (it's one bounded-concurrency
        # gather, not incremental). That is still enough for the REST
        # status poll to visibly ADVANCE across a scan's phases: idle ->
        # scanning(0..N/N channels) -> testing(total configs known,
        # tested=0) -> testing(tested==total) -> idle.
        self._state: Literal["idle", "scanning", "testing", "revalidating", "backfilling"] = "idle"
        self._channel: int | None = None
        self._tested = 0
        self._total = 0
        # Consecutive read failures per channel id, used to sort a stalled
        # channel to the BACK of the next scan's queue. Without it the
        # read-stall guard livelocks: the heaviest channels sort first
        # (yield-first order), 3 of them stall back-to-back, the cycle
        # aborts having read nothing, and the next cycle starts at the exact
        # same three — observed in production as a run of
        # `scan_read_stalled consecutive=3 scanned_so_far=0` and one channel
        # with 18 timeouts. In-memory on purpose: it only needs to survive
        # for the process that is running the cycles, and a restart is a
        # perfectly good reason to give those channels another chance.
        self._read_failures: dict[int, int] = {}
        # T17: seeded eagerly here (a direct, synchronous, one-time SQL
        # read — `__init__` isn't async, so this can't `asyncio.to_thread`
        # like the rest of this module does) so `next_scan_at` is already a
        # real future timestamp the instant a `Scheduler` exists, not only
        # once `run_periodic()`'s first loop iteration has run. That matters
        # for tests that construct a `Scheduler` directly and immediately
        # read `GET /api/scan/status` (see TASKS.md T17 test-safety note),
        # and it means the value is correct even in the brief window before
        # `main.py`'s lifespan gets a chance to schedule the periodic task.
        self._next_scan_at: int = int(time.time()) + _read_scan_interval_min(self._conn) * 60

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
    def state(self) -> Literal["idle", "scanning", "testing", "revalidating", "backfilling"]:
        """Current scan phase (T12/T17 status poll `state` field). `idle`
        between scans; `scanning` while reading channel history;
        `testing` while the test engine batch is running; `revalidating`
        while the periodic cycle re-tests the working set (T17);
        `backfilling` for the whole duration of a user-triggered backfill
        (T26) — unlike the catch-up path, backfill doesn't split its own
        read/test phases into separate `state` values (ARCH §4 lists
        `backfilling` as one flat phase, not `scanning`+`testing`).
        """
        return self._state

    @property
    def channel(self) -> int | None:
        """The channel currently being read during the `scanning` phase,
        else `None` (T12 status poll `channel` field, ARCH §4 optional)."""
        return self._channel

    @property
    def tested(self) -> int:
        """Progress so far in the current phase (T12 status poll `tested`
        field): channels read while `state == "scanning"`, configs tested
        once parsing is done — see the phase-rebasing note in `__init__`."""
        return self._tested

    @property
    def total(self) -> int:
        """Size of the current phase (T12 status poll `total` field):
        enabled channels to read while `state == "scanning"`, then configs
        to test once parsing finishes — `0` before either is known."""
        return self._total

    @property
    def next_scan_at(self) -> int:
        """Unix-seconds timestamp of the next scheduled periodic scan (T17
        status poll `next_scan_at` field) — the frontend StatusStrip
        derives its countdown from this. Always a real value, never
        `None`: seeded from the current `scan_interval_min` setting at
        construction time, then kept fresh every cycle by `run_periodic()`
        (AC-V6/FR-31).
        """
        return self._next_scan_at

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
        table), including the real `next_scan_at` (T17 — always a live
        value, see the `next_scan_at` property).
        """
        self._publish(
            "status",
            {
                "state": self._state,
                "channel": self._channel,
                "tested": self._tested,
                "total": self._total,
                "next_scan_at": self._next_scan_at,
            },
        )

    async def _country_codes_for(self, results: Sequence[TestResult]) -> list[str | None]:
        """Resolve one country code per `TestResult` (T19, ARCH §2/§7) from
        each result's stage-a `resolved_ip` — never a second DNS lookup
        (NFR-9), never raises (a geo-miss is `None`, `geo/lookup.py`'s own
        contract). Order matches `results` (`asyncio.gather` preserves
        argument order), so callers can `zip` this back onto `results`.

        When `self._geolite_db` is `None` (no db configured — every
        pre-T19 call site/test), this is a no-op miss for the whole batch
        without even trying to open a reader.
        """
        if self._geolite_db is None:
            return [None] * len(results)
        geolite_db = self._geolite_db
        return list(
            await asyncio.gather(
                *(asyncio.to_thread(country_for_ip, r.resolved_ip, geolite_db) for r in results)
            )
        )

    async def _speed_test_top_n(
        self,
        working_results: Sequence[TestResult],
        configs_by_identity: Mapping[str, ParsedConfig],
        settings: Mapping[str, str],
    ) -> dict[str, int]:
        """T24 stage-c (FR-17, VR-7): speed-test the top-N lowest-latency
        configs from THIS batch of `working_results` (the scan run that
        just finished stage-a/b), keyed by identity. `speedtest_top_n=0`
        disables stage-c entirely — returns an empty dict, so every
        `ProxyUpsert` this cycle gets `speed_kbps=None` via `.get()` (AC:
        "k=0 disables speed testing entirely, all speed_kbps null"). A
        config stage-c couldn't measure (spawn/timeout/HTTP failure) is
        simply absent from the returned dict too — same `.get()` fallback,
        it does not demote the proxy's already-decided `working` status.
        """
        top_n = int(settings["speedtest_top_n"])
        if top_n <= 0 or not working_results:
            return {}
        ranked = sorted(
            working_results,
            key=lambda r: r.latency_ms if r.latency_ms is not None else 0,
        )
        top_batch = ranked[:top_n]
        configs = [configs_by_identity[r.identity] for r in top_batch]
        speed_results: list[SpeedResult] = await speed_test_configs(
            configs,
            xray_bin=self._xray_bin,
            test_workers=int(settings["test_workers"]),
            connect_timeout_s=float(settings["connect_timeout_s"]),
            probe_timeout_s=float(settings["probe_timeout_s"]),
            speed_url=settings["speed_url"],
        )
        return {r.identity: r.speed_kbps for r in speed_results if r.speed_kbps is not None}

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
        status-poll progress bookkeeping (`self._channel`/`self._tested`/
        `self._total` while reading each channel's history, then the same
        three fields re-based onto configs for the test phase) layered in.
        """
        # Yield-first read order — see `repo.list_scan_order_channels` —
        # then demoted towards the back if this channel recently stalled
        # (see `_read_failures`). `sort` is stable, so channels with the
        # same failure count keep the repo's yield/staleness order.
        all_channels = await db.to_thread(repo.list_scan_order_channels, self._conn)
        channels = [c for c in all_channels if c.enabled]
        channels.sort(key=lambda channel: self._read_failures.get(channel.id, 0))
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

        settings = await db.to_thread(repo.get_all_settings, self._conn)
        test_workers = int(settings["test_workers"])
        connect_timeout_s = float(settings["connect_timeout_s"])
        probe_timeout_s = float(settings["probe_timeout_s"])
        probe_url = settings["probe_url"]

        now = int(time.time())
        per_channel_configs: dict[int, list[ParsedConfig]] = {}
        consecutive_read_timeouts = 0
        # Read-phase progress: while `state == "scanning"`, `tested`/`total`
        # count CHANNELS walked, not configs (`total` is 0 for the entire
        # read phase otherwise, so the UI could only ever show
        # `Scanning <title>…` with no sign of movement — a 494-channel read
        # looked identical to a hung one). Re-based onto configs once
        # reading ends, below.
        self._tested = 0
        self._total = len(channels)
        for channel in channels:
            self._channel = channel.id
            # T15: `status` frame entering/advancing through the scanning
            # phase, with the channel currently being read (ARCH §4
            # `channel?` field) and how far along the read is.
            self._publish_status()
            try:
                messages = await self._telegram.iter_history(channel.id, channel.last_scanned)
            except HistoryTimeout:
                # A stalled read already logged its own warning in
                # `telegram/client.py` (with the channel id); count how many
                # land back-to-back so a dead tunnel can't grind through the
                # whole channel list one timeout at a time (see
                # `_MAX_CONSECUTIVE_READ_TIMEOUTS`), and record the failure
                # so the next cycle starts with a readable channel instead of
                # this one again (see `_read_failures`).
                self._read_failures[channel.id] = self._read_failures.get(channel.id, 0) + 1
                consecutive_read_timeouts += 1
                if consecutive_read_timeouts >= _MAX_CONSECUTIVE_READ_TIMEOUTS:
                    logger.error(
                        "scheduler.scan_read_stalled consecutive=%d scanned_so_far=%d",
                        consecutive_read_timeouts,
                        len(per_channel_configs),
                    )
                    break
                continue
            except Exception:
                # ARCH §7 scheduler resilience: an exception reading one
                # channel is logged and skipped, the cycle continues — this
                # channel's bookkeeping simply isn't updated this round, so
                # the next scan retries from the same `last_scanned`.
                logger.exception("scheduler.channel_history_failed channel=%s", channel.id)
                continue
            finally:
                # One channel attempt is one unit of read progress whether it
                # yielded messages, stalled, or failed — `finally` so the
                # `continue`/`break` paths above advance it too.
                self._tested += 1
            consecutive_read_timeouts = 0
            # A completed read (even an empty one) clears this channel's
            # demotion: the stall was transient, not a property of the channel.
            self._read_failures.pop(channel.id, None)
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
        working_results = [result for result in results if result.status == "working"]
        # T19: one country-code lookup per working result, keyed off each
        # result's own stage-a `resolved_ip` (NFR-9 — no second DNS call).
        country_codes = await self._country_codes_for(working_results)
        # T24 stage-c (FR-17): speed-test the top-N lowest-latency configs
        # from THIS batch, keyed by identity — see `_speed_test_top_n`.
        speed_by_identity = await self._speed_test_top_n(
            working_results, unique_by_identity, settings
        )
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
                speed_kbps=speed_by_identity.get(result.identity),
                country_code=country_code,
                first_channel=first_channel_by_identity[result.identity],
                first_seen=now,
                last_tested=now,
            )
            for result, country_code in zip(working_results, country_codes, strict=True)
        ]
        working_count = len(working_upserts)
        dead_count = sum(1 for result in results if result.status == "dead")

        inserted = 0
        if working_upserts:
            inserted = await db.to_thread(repo.upsert_working_proxies, self._conn, working_upserts)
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
            working_rows = await db.to_thread(repo.list_proxies, self._conn, status="working")
            for row in working_rows:
                if row.identity in touched_identities:
                    self._publish("proxy_upsert", _proxy_row_to_upsert_payload(row))

        for channel_id, parsed in per_channel_configs.items():
            # `scanned_at=now` is the read watermark, and it is only sound
            # because `iter_history` reads NEWEST-first: `now` is an upper
            # bound on "everything posted up to this moment", so the stamp
            # never claims coverage of history the read never looked at.
            # With the old oldest-first page, this same line skipped the
            # fresh messages and left the pool re-testing month-old ones.
            await db.to_thread(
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

    # --- T17: unattended periodic loop + revalidation -----------------

    async def run_periodic(self) -> None:
        """The unattended periodic loop (ARCH §2/§7, FR-19/29/31, AC-V6).

        Runs forever until cancelled — `main.py`'s lifespan holds this as a
        tracked background `asyncio.Task` and cancels it cleanly on
        shutdown (an authorized deviation from this task's predicted file
        list, see TASKS.md T17). Each iteration: read `scan_interval_min`
        FRESH from settings (AC-V6/FR-31 — a settings change saved mid-cycle
        only takes effect starting the NEXT cycle), publish the freshly
        computed `next_scan_at`, sleep until then, then run one cycle
        (catch-up scan body + revalidation of the working set, FR-19).
        Wrapped in try/except per cycle (ARCH §7 "the loop wraps each cycle
        in try/except; ... the cycle continues") so one bad cycle — a DB
        hiccup, an unexpected exception anywhere in catch-up/revalidation —
        never kills the unattended loop; it's logged and the loop goes
        right back to sleeping for the next interval.

        Deliberately does NOT run a scan immediately on startup: sleeping
        first, before the very first cycle, matches FR-29's "scans happen
        unattended on an interval" (not "on every process start") and is
        also TEST-SAFETY — this loop starts from `main.py`'s lifespan, so
        pytest's `TestClient` apps start it too, and a short test run must
        never race a real auto-fired scan. `next_scan_at` is still correct
        immediately on startup regardless (see `Scheduler.__init__`), so
        `GET /api/scan/status`/the StatusStrip countdown work from the very
        first request.

        `asyncio.sleep` is itself cancel-safe (a cancellation raises
        `CancelledError` out of the sleep immediately, which — being a
        `BaseException`, not caught by the `except Exception` below —
        propagates straight out of this loop), which is what makes
        `main.py`'s `task.cancel()` + await a clean shutdown.
        """
        while True:
            interval_min = await db.to_thread(_read_scan_interval_min, self._conn)
            self._next_scan_at = int(time.time()) + interval_min * 60
            self._publish_status()
            await asyncio.sleep(interval_min * 60)
            try:
                await self._run_periodic_cycle()
            except Exception:
                logger.exception("scheduler.periodic_cycle_failed")

    async def _run_periodic_cycle(self) -> None:
        """One periodic cycle: the catch-up scan body, then revalidation of
        the working set — both under the single-scan lock (ARCH §7 "the
        single-scan lock is always released in `finally`") so a periodic
        cycle can never interleave with a concurrent manual `run_scan()`
        call, and vice versa (this task's "must not overlap a manual scan"
        AC).

        Unlike `run_scan()`'s non-blocking locked-check-then-bail (built so
        a second `POST /api/scan` gets an instant "queued" HTTP response),
        this simply awaits the lock: a periodic cycle has no caller waiting
        on fast feedback, so blocking until any concurrent manual scan
        finishes, then still running, is the simplest safe behavior. If a
        manual `run_scan()` arrives WHILE this cycle holds the lock, its own
        existing `self._lock.locked()` check sees it locked and reports
        "queued" exactly as it already does for two overlapping manual
        scans — no changes needed there.
        """
        async with self._lock:
            self._state = "scanning"
            self._channel = None
            self._tested = 0
            self._total = 0
            try:
                scan_result = await self._run_scan_body()
                await self.revalidate_working_set()
                logger.info(
                    "scheduler.periodic_cycle_done channels=%d working=%d dead=%d",
                    scan_result.channels_scanned,
                    scan_result.working,
                    scan_result.dead,
                )
            finally:
                self._state = "idle"
                self._channel = None
                self._tested = 0
                self._total = 0
                self._publish_status()

    async def revalidate_working_set(self) -> None:
        """FR-19's second half: re-test every currently `working` proxy;
        anything that no longer passes is flipped to `dead` (`pool/repo.py`
        `mark_proxy_dead`, this task's authorized repo.py deviation, see
        TASKS.md T17) and dropped live via a `proxy_remove {id}` WS frame
        (AC-2). Not prefixed with `_` (unlike this module's other internal
        phase helpers) so tests can drive it directly without waiting on a
        full periodic cycle — the same testability reasoning `run_scan()`
        already gets as this module's other public entry point.

        Reuses the exact seams catch-up uses: `repo.list_proxies`,
        `parser.extract.extract_configs` re-parsing each row's stored
        `raw_uri` back into a `ParsedConfig` (lossless — `extract.py` is
        pure and `raw_uri` is stored/served byte-for-byte verbatim, ARCH
        §9, so re-parsing it reconstructs the exact config originally
        tested), and `testing.engine.test_configs`.

        Only ever called from `_run_periodic_cycle`, under the single-scan
        lock — never from the manual `run_scan()` path (see this module's
        docstring for why revalidation isn't bolted onto that contract).
        """
        self._state = "revalidating"
        self._channel = None
        working_rows = await db.to_thread(repo.list_proxies, self._conn, status="working")

        configs_by_identity: dict[str, ParsedConfig] = {}
        rows_by_identity: dict[str, repo.ProxyRow] = {}
        for row in working_rows:
            parsed = extract_configs(row.raw_uri)
            if not parsed:
                # A stored raw_uri that no longer re-parses shouldn't
                # happen (the parser is deterministic/pure over the same
                # stored bytes) — skipped defensively rather than crashing
                # the cycle (ARCH §7).
                logger.warning(
                    "scheduler.revalidate_reparse_failed id=%s identity=%s", row.id, row.identity
                )
                continue
            cfg = parsed[0]
            configs_by_identity[cfg.identity] = cfg
            rows_by_identity[cfg.identity] = row

        self._total = len(configs_by_identity)
        self._tested = 0
        self._publish_status()
        if not configs_by_identity:
            return

        settings = await db.to_thread(repo.get_all_settings, self._conn)
        results = await test_configs(
            list(configs_by_identity.values()),
            xray_bin=self._xray_bin,
            test_workers=int(settings["test_workers"]),
            connect_timeout_s=float(settings["connect_timeout_s"]),
            probe_timeout_s=float(settings["probe_timeout_s"]),
            probe_url=settings["probe_url"],
        )
        self._tested = len(results)
        self._publish_status()

        now = int(time.time())
        # T19: one country-code lookup per still-passing result, computed
        # up front for the whole revalidation batch (same reasoning as
        # `_run_scan_body`) — re-affirmed here too so a proxy that first
        # scanned as a geo-miss (no mmdb bundled yet) picks up its real
        # flag on the next revalidation once one is (see `repo.py`
        # `upsert_working_proxies` docstring).
        still_passing = [result for result in results if result.status != "dead"]
        country_by_identity = dict(
            zip(
                (result.identity for result in still_passing),
                await self._country_codes_for(still_passing),
                strict=True,
            )
        )
        still_working: list[repo.ProxyUpsert] = []
        dropped = 0
        for result in results:
            row = rows_by_identity[result.identity]
            if result.status == "dead":
                dead_id = await db.to_thread(
                    repo.mark_proxy_dead, self._conn, result.identity, tested_at=now
                )
                if dead_id is not None:
                    dropped += 1
                    self._publish("proxy_remove", {"id": dead_id})
                continue
            cfg = configs_by_identity[result.identity]
            still_working.append(
                repo.ProxyUpsert(
                    identity=result.identity,
                    raw_uri=cfg.raw_uri,
                    protocol=cfg.protocol,
                    address=cfg.address,
                    port=cfg.port,
                    remark=cfg.remark,
                    transport=cfg.transport,
                    security=cfg.security,
                    latency_ms=result.latency_ms,
                    country_code=country_by_identity[result.identity],
                    first_channel=row.first_channel,
                    first_seen=row.first_seen,
                    last_tested=now,
                )
            )

        if still_working:
            # Refreshes latency_ms/last_tested on the still-working rows
            # (via upsert_working_proxies's on-conflict update — see that
            # function's docstring); re-publish proxy_upsert for exactly
            # the rows this revalidation batch touched, same pattern the
            # catch-up phase uses above.
            await db.to_thread(repo.upsert_working_proxies, self._conn, still_working)
            touched = {u.identity for u in still_working}
            refreshed_rows = await db.to_thread(repo.list_proxies, self._conn, status="working")
            for row in refreshed_rows:
                if row.identity in touched:
                    self._publish("proxy_upsert", _proxy_row_to_upsert_payload(row))

        logger.info(
            "scheduler.revalidate_done total=%d dropped=%d refreshed=%d",
            len(configs_by_identity),
            dropped,
            len(still_working),
        )

    # --- T17: live-forward ingest ---------------------------------------

    async def handle_new_message(self, chat_id: int, text: str) -> None:
        """The live-forward callback (FR-3/18) — registered on the telegram
        service via `telegram.set_new_message_handler(self.handle_new_message)`
        from `main.py`'s lifespan (authorized deviation, see TASKS.md T17).
        `telegram/client.py` invokes this for every new text message on
        every dialog; it never imports this module (ARCH §2 boundary rule
        — the wiring only ever runs scheduler -> telegram), so this is the
        one place that decides whether `chat_id` is a known, ENABLED
        channel before doing anything.

        Deliberately does NOT take the single-scan lock: FR-3 wants a live
        message ingested promptly, not queued behind a scheduled scan
        cycle. This is a lightweight, best-effort path — every failure is
        logged and swallowed (ARCH §7) so one bad message, or a transient
        test-engine hiccup, can never affect the rest of the app or take
        down Telethon's own event-dispatch loop (which awaits this
        coroutine directly).

        Does not bump `channels.last_scanned`/`configs_found` — those are
        catch-up bookkeeping for `run_scan()`'s "read history since
        last_scanned" window; a live-forwarded message isn't part of that
        window. The next catch-up scan may therefore re-read the same
        message from history and re-test it, but `upsert_working_proxies`'s
        dedup-by-identity makes that a harmless no-op (a fresh
        latency_ms/last_tested refresh, not a duplicate row).
        """
        try:
            await self._handle_new_message_unsafe(chat_id, text)
        except Exception:
            logger.exception("scheduler.live_forward_failed chat_id=%s", chat_id)

    async def _handle_new_message_unsafe(self, chat_id: int, text: str) -> None:
        """The actual live-forward body; see `handle_new_message` for the
        try/except boundary around this.
        """
        channels = await db.to_thread(repo.list_channels, self._conn)
        enabled_ids = {c.id for c in channels if c.enabled}
        if chat_id not in enabled_ids:
            return

        configs = extract_configs(text)
        if not configs:
            return

        settings = await db.to_thread(repo.get_all_settings, self._conn)
        results = await test_configs(
            configs,
            xray_bin=self._xray_bin,
            test_workers=int(settings["test_workers"]),
            connect_timeout_s=float(settings["connect_timeout_s"]),
            probe_timeout_s=float(settings["probe_timeout_s"]),
            probe_url=settings["probe_url"],
        )

        configs_by_identity = {cfg.identity: cfg for cfg in configs}
        now = int(time.time())
        working_results = [result for result in results if result.status == "working"]
        # T19: same per-batch country-code resolution as the catch-up path.
        country_codes = await self._country_codes_for(working_results)
        working_upserts = [
            repo.ProxyUpsert(
                identity=result.identity,
                raw_uri=configs_by_identity[result.identity].raw_uri,
                protocol=configs_by_identity[result.identity].protocol,
                address=configs_by_identity[result.identity].address,
                port=configs_by_identity[result.identity].port,
                remark=configs_by_identity[result.identity].remark,
                transport=configs_by_identity[result.identity].transport,
                security=configs_by_identity[result.identity].security,
                latency_ms=result.latency_ms,
                country_code=country_code,
                first_channel=chat_id,
                first_seen=now,
                last_tested=now,
            )
            for result, country_code in zip(working_results, country_codes, strict=True)
        ]
        if not working_upserts:
            return

        await db.to_thread(repo.upsert_working_proxies, self._conn, working_upserts)
        touched = {u.identity for u in working_upserts}
        working_rows = await db.to_thread(repo.list_proxies, self._conn, status="working")
        for row in working_rows:
            if row.identity in touched:
                self._publish("proxy_upsert", _proxy_row_to_upsert_payload(row))

    # --- T26: user-triggered backfill ------------------------------------

    async def run_backfill(self, minutes: int) -> None:
        """The backfill path (ARCH §4 `POST /api/backfill`, F3, AC-V7
        backfill half). Blocks on the single-scan lock — deliberately NOT
        `run_scan()`'s non-blocking check-then-bail shape. UX.md M2's
        contract is "Queue backfill ... runs after any current scan
        finishes", not "dropped like a redundant second Scan-now click", so
        this simply awaits the lock (same blocking-acquire shape
        `_run_periodic_cycle` already uses for its own "wait then run"
        case): if a scan is running, this call sits in the lock's FIFO
        wait queue and starts the moment that scan's `finally` releases it.
        `api/routes.py::start_backfill` decides the `202 started/queued`
        response word from a pre-fire `is_scanning` snapshot, the same
        race-free pattern `POST /api/scan` already uses — this method's
        own job is only ever "eventually run it once", never the HTTP
        wording.
        """
        async with self._lock:
            await self._run_backfill_body(minutes)

    async def _run_backfill_body(self, minutes: int) -> None:
        """The actual backfill body; see `run_backfill` for the lock
        boundary around this. Reuses `iter_history(channel_id, since,
        oldest_first=True)` — the same Telethon read `_run_scan_body` uses,
        pointed the other way — rather than adding a new Telethon call:
        `since` is computed as `live_forward_started_at - minutes` (that
        settings key is stamped once, at the app's first-ever boot,
        `pool/repo.py`'s `_DEFAULT_SETTINGS` docstring), so the read window
        starts *before* live-forward ever began and walks forward from
        there, one `_HISTORY_LIMIT` page per channel — "surfaces
        older-than-live-forward configs" (TASKS.md T26 AC). The window's
        tail end necessarily overlaps everything catch-up/live-forward
        already read since boot; that overlap is intentional, not a bug —
        `upsert_working_proxies`'s dedup-by-identity makes re-reading an
        already-known config a harmless refresh, never a duplicate row
        (PLAN C5: "dedup makes re-reads no-ops").

        Deliberately does NOT bump `channels.last_scanned`/`configs_found`
        — same precedent `_handle_new_message_unsafe` already sets for "a
        read outside the catch-up window": that bookkeeping belongs only to
        `run_scan()`'s own "history since `last_scanned`" watermark, and
        touching it here on a user-chosen, possibly-overlapping window
        could make a future catch-up scan skip real history instead of
        re-reading it. Also deliberately skips T24's stage-c speed test —
        that stage is scoped to the catch-up path only (see
        `_speed_test_top_n`'s docstring), and neither TASKS.md T26 nor
        PLAN C5 asks for it here.
        """
        self._state = "backfilling"
        self._channel = None
        self._tested = 0
        self._total = 0
        self._publish_status()
        try:
            # Same yield-first order as the catch-up scan: a backfill reads
            # every enabled channel over one shared window, and spending its
            # first hours on channels that have never carried a config
            # buries the useful ones exactly like it did for `run_scan`.
            all_channels = await db.to_thread(repo.list_scan_order_channels, self._conn)
            channels = [c for c in all_channels if c.enabled]
            if not channels:
                logger.info("scheduler.backfill_no_enabled_channels")
                return

            settings = await db.to_thread(repo.get_all_settings, self._conn)
            test_workers = int(settings["test_workers"])
            connect_timeout_s = float(settings["connect_timeout_s"])
            probe_timeout_s = float(settings["probe_timeout_s"])
            probe_url = settings["probe_url"]

            live_forward_started_at = await db.to_thread(
                repo.get_setting, self._conn, "live_forward_started_at"
            )
            since = (
                int(live_forward_started_at) - minutes * 60
                if live_forward_started_at is not None
                else None
            )

            per_channel_configs: dict[int, list[ParsedConfig]] = {}
            for channel in channels:
                self._channel = channel.id
                self._publish_status()
                try:
                    # `oldest_first`: backfill walks FORWARD from the start of
                    # the user's window, which is the deep history it exists to
                    # surface — the catch-up default (newest-first) would return
                    # the same recent page a normal scan already has.
                    messages = await self._telegram.iter_history(
                        channel.id, since, oldest_first=True
                    )
                except Exception:
                    # Same per-channel resilience as _run_scan_body (ARCH
                    # §7): one channel's read failure is logged and
                    # skipped, the rest of the backfill continues.
                    logger.exception(
                        "scheduler.backfill_channel_history_failed channel=%s", channel.id
                    )
                    continue
                parsed: list[ParsedConfig] = []
                for text in messages:
                    parsed.extend(extract_configs(text))
                per_channel_configs[channel.id] = parsed
            self._channel = None

            # Same cross-channel dedup-before-testing as _run_scan_body: an
            # identity read from two channels this batch is tested/persisted
            # once, first-channel-in-stable-order wins for `first_channel`.
            unique_by_identity: dict[str, ParsedConfig] = {}
            first_channel_by_identity: dict[str, int] = {}
            for channel_id, parsed in per_channel_configs.items():
                for cfg in parsed:
                    if cfg.identity not in unique_by_identity:
                        unique_by_identity[cfg.identity] = cfg
                        first_channel_by_identity[cfg.identity] = channel_id

            unique_configs = list(unique_by_identity.values())
            self._total = len(unique_configs)
            self._tested = 0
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
            self._publish_status()

            working_results = [result for result in results if result.status == "working"]
            country_codes = await self._country_codes_for(working_results)
            now = int(time.time())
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
                    country_code=country_code,
                    first_channel=first_channel_by_identity[result.identity],
                    first_seen=now,
                    last_tested=now,
                )
                for result, country_code in zip(working_results, country_codes, strict=True)
            ]
            inserted = 0
            if working_upserts:
                inserted = await db.to_thread(
                    repo.upsert_working_proxies, self._conn, working_upserts
                )
                touched_identities = {u.identity for u in working_upserts}
                working_rows = await db.to_thread(repo.list_proxies, self._conn, status="working")
                for row in working_rows:
                    if row.identity in touched_identities:
                        self._publish("proxy_upsert", _proxy_row_to_upsert_payload(row))

            logger.info(
                "scheduler.backfill_done channels=%d minutes=%d configs=%d working=%d inserted=%d",
                len(per_channel_configs),
                minutes,
                len(unique_configs),
                len(working_results),
                inserted,
            )
        finally:
            self._state = "idle"
            self._channel = None
            self._tested = 0
            self._total = 0
            self._publish_status()

    # --- 003 Task 2: user-triggered manual test over selected proxy ids --

    async def run_manual_test(
        self, proxy_ids: Sequence[int], mode: Literal["latency", "speed"]
    ) -> None:
        """The manual-test path (`POST /api/proxies/test`, 003 SPEC.md).

        Blocks on the single-scan lock — exactly `run_backfill`'s shape,
        NOT `run_scan()`'s non-blocking check-then-bail: a manual test
        requested while a scan/backfill/periodic cycle holds the lock sits
        in the lock's FIFO wait queue and starts the moment that holder's
        `finally` releases it (`api/routes.py::start_manual_test` decides
        the `202 started/queued` HTTP wording off a pre-fire `is_scanning`
        snapshot, same race-free pattern `POST /api/scan`/`POST
        /api/backfill` already use — this method's own job is only ever
        "eventually run it once").
        """
        async with self._lock:
            await self._run_manual_test_body(proxy_ids, mode)

    async def _run_manual_test_body(
        self, proxy_ids: Sequence[int], mode: Literal["latency", "speed"]
    ) -> None:
        """The actual manual-test body; see `run_manual_test` for the lock
        boundary around this. Mirrors `revalidate_working_set`'s
        reparse -> test -> dead/upsert shape (see that method's docstring
        for why re-parsing each row's stored `raw_uri` is lossless), but
        over the explicit `proxy_ids` batch (`repo.list_proxies_by_ids`,
        any status) instead of "every currently `working` row".
        """
        self._state = "testing"
        self._channel = None
        self._tested = 0
        self._total = 0
        self._publish_status()
        # Transient per-row "testing" badge: mark the resolved rows testing
        # while this batch runs, cleared in `finally` (never persisted — a
        # crash can't leave a row stuck "testing"; S1 just drops the badge
        # on the next status frame / reconnect).
        testing_ids: list[int] = []
        try:
            rows = await db.to_thread(repo.list_proxies_by_ids, self._conn, list(proxy_ids))
            testing_ids = [row.id for row in rows]
            if testing_ids:
                self._publish("proxy_testing", {"ids": testing_ids, "testing": True, "mode": mode})

            configs_by_identity: dict[str, ParsedConfig] = {}
            rows_by_identity: dict[str, repo.ProxyRow] = {}
            for row in rows:
                parsed = extract_configs(row.raw_uri)
                if not parsed:
                    # Defensive, shouldn't happen (parser is deterministic
                    # over the same stored bytes) — skipped rather than
                    # crashing the batch, same precedent
                    # `revalidate_working_set` sets (ARCH §7).
                    logger.warning(
                        "scheduler.manual_test_reparse_failed id=%s identity=%s",
                        row.id,
                        row.identity,
                    )
                    continue
                cfg = parsed[0]
                configs_by_identity[cfg.identity] = cfg
                rows_by_identity[cfg.identity] = row

            self._total = len(configs_by_identity)
            self._tested = 0
            self._publish_status()
            if not configs_by_identity:
                return

            settings = await db.to_thread(repo.get_all_settings, self._conn)
            test_workers = int(settings["test_workers"])
            connect_timeout_s = float(settings["connect_timeout_s"])
            probe_timeout_s = float(settings["probe_timeout_s"])
            probe_url = settings["probe_url"]

            results = await test_configs(
                list(configs_by_identity.values()),
                xray_bin=self._xray_bin,
                test_workers=test_workers,
                connect_timeout_s=connect_timeout_s,
                probe_timeout_s=probe_timeout_s,
                probe_url=probe_url,
            )
            self._tested = len(results)
            self._publish_status()

            now = int(time.time())
            working_results = [result for result in results if result.status != "dead"]
            country_by_identity = dict(
                zip(
                    (result.identity for result in working_results),
                    await self._country_codes_for(working_results),
                    strict=True,
                )
            )

            # `mode == "speed"` forces stage-c on the WHOLE selected working
            # subset — deliberately bypassing `_speed_test_top_n`'s gate
            # (that gate ranks/samples a big catch-up batch; here the user
            # already chose the exact batch to speed-test). Latency mode
            # leaves this dict empty, so every `ProxyUpsert` below gets
            # `speed_kbps=None` via `.get()` — the same "refreshed, not
            # preserved" semantics `revalidate_working_set` already has for
            # every field `upsert_working_proxies` refreshes on conflict.
            speed_by_identity: dict[str, int] = {}
            if mode == "speed" and working_results:
                speed_configs = [configs_by_identity[result.identity] for result in working_results]
                speed_results = await speed_test_configs(
                    speed_configs,
                    xray_bin=self._xray_bin,
                    test_workers=test_workers,
                    connect_timeout_s=connect_timeout_s,
                    probe_timeout_s=probe_timeout_s,
                    speed_url=settings["speed_url"],
                )
                speed_by_identity = {
                    result.identity: result.speed_kbps
                    for result in speed_results
                    if result.speed_kbps is not None
                }

            working_upserts: list[repo.ProxyUpsert] = []
            for result in working_results:
                row = rows_by_identity[result.identity]
                cfg = configs_by_identity[result.identity]
                working_upserts.append(
                    repo.ProxyUpsert(
                        identity=result.identity,
                        raw_uri=cfg.raw_uri,
                        protocol=cfg.protocol,
                        address=cfg.address,
                        port=cfg.port,
                        remark=cfg.remark,
                        transport=cfg.transport,
                        security=cfg.security,
                        latency_ms=result.latency_ms,
                        speed_kbps=speed_by_identity.get(result.identity),
                        country_code=country_by_identity[result.identity],
                        first_channel=row.first_channel,
                        first_seen=row.first_seen,
                        last_tested=now,
                    )
                )

            if working_upserts:
                await db.to_thread(repo.upsert_working_proxies, self._conn, working_upserts)
                # One `proxy_upsert` per touched row (same publish pattern
                # `revalidate_working_set`/`_run_scan_body` use) — re-fetched
                # by the ORIGINAL row ids (known up front, unlike the
                # working-table-wide re-list those methods use) since this
                # batch is already an explicit id set.
                touched_ids = [rows_by_identity[u.identity].id for u in working_upserts]
                refreshed_rows = await db.to_thread(
                    repo.list_proxies_by_ids, self._conn, touched_ids
                )
                for row in refreshed_rows:
                    self._publish("proxy_upsert", _proxy_row_to_upsert_payload(row))

            dropped = 0
            for result in results:
                if result.status != "dead":
                    continue
                dead_id = await db.to_thread(
                    repo.mark_proxy_tested_dead, self._conn, result.identity, tested_at=now
                )
                if dead_id is not None:
                    dropped += 1
                    self._publish("proxy_remove", {"id": dead_id})

            logger.info(
                "scheduler.manual_test_done mode=%s total=%d working=%d dropped=%d",
                mode,
                len(configs_by_identity),
                len(working_upserts),
                dropped,
            )
        finally:
            if testing_ids:
                self._publish("proxy_testing", {"ids": testing_ids, "testing": False})
            self._state = "idle"
            self._channel = None
            self._tested = 0
            self._total = 0
            self._publish_status()
