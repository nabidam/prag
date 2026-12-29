"""`/api/auth/*` and `/api/channels/*` REST surfaces (ARCH §4 tables).

Thin per ARCH §2 (`api/routes.py` "Thin: validate, call services, shape
responses. Does NOT do business logic."): every handler here validates the
body via `api/models.py` Pydantic models, delegates to the single
`TelegramService` held on `app.state.telegram` and `pool/repo.py` (ARCH §2
boundary rule — this module never imports Telethon or writes SQL), and
shapes the response exactly per the ARCH §4 contract.

Error mapping (ARCH §7 trust boundary) uses one consistent pattern: FastAPI
exception handlers, registered once via `register_exception_handlers` from
`main.py`. Route bodies stay a straight call-through — they don't
try/except the typed domain exceptions themselves; those bubble up and are
caught by the handlers below, which shape the frozen
`{error:{code,message,retry_after?}}` envelope. (Handlers must live on the
`FastAPI` app object, not the `APIRouter` — Starlette only reads
`exception_handlers` off the top-level app.)
"""

from __future__ import annotations

import asyncio
import base64
import logging
import sqlite3
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse

from app import db
from app.api.models import (
    AuthStatusResponse,
    BackfillRequest,
    ChannelBulkPatchRequest,
    ChannelBulkPatchResponse,
    ChannelPatchRequest,
    ChannelPatchResponse,
    ChannelRefreshResponse,
    ChannelResponse,
    CodeRequest,
    PasswordRequest,
    PhoneRequest,
    ProxyPatchRequest,
    ProxyPatchResponse,
    ProxyResponse,
    ProxyTestRequest,
    ScanStartResponse,
    ScanStatusResponse,
    SettingsRequest,
    SettingsResponse,
)
from app.pool import repo
from app.scheduler.loop import Scheduler
from app.telegram.client import (
    CodeExpired,
    DialogInfo,
    FloodWait,
    InvalidCode,
    InvalidPhone,
    SessionExpired,
    TelegramService,
    TelegramUnreachable,
    WrongPassword,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])
channels_router = APIRouter(prefix="/api/channels", tags=["channels"])
scan_router = APIRouter(prefix="/api", tags=["scan"])
sub_router = APIRouter(tags=["subscription"])

# VR-1/VR-2 validation errors on these fields reuse the same domain error
# codes ARCH §4 documents for the Telegram-side rejection of the same field
# (e.g. a malformed phone and a Telegram-rejected phone both read as
# `invalid_phone` to the client) — one error code per field, not two.
# `status` (T23) has no Telegram-side counterpart but the same one-code-
# per-field shape fits: `PATCH /api/proxies/{id}` rejecting an
# out-of-`Literal` status is ARCH §4's `400 invalid_status`.
_FIELD_TO_CODE = {
    "phone": "invalid_phone",
    "code": "invalid_code",
    "password": "wrong_password",
    "status": "invalid_status",
    # T24 (VR-3..7): each settings field gets its own code, same
    # one-code-per-field shape as the entries above; the `RequestValidation
    # Error` handler below still reports `{field}: {msg}` in `message`
    # regardless, so this only sharpens `error.code` for settings fields
    # rather than falling back to the generic "invalid_request".
    "scan_interval_min": "invalid_scan_interval_min",
    "test_workers": "invalid_test_workers",
    "connect_timeout_s": "invalid_connect_timeout_s",
    "probe_timeout_s": "invalid_probe_timeout_s",
    "probe_url": "invalid_probe_url",
    "speed_url": "invalid_speed_url",
    "speedtest_top_n": "invalid_speedtest_top_n",
    # T26 (VR-8): POST /api/backfill's `minutes` field, ARCH §4 `400
    # invalid_minutes`, same one-code-per-field shape as the settings
    # entries above.
    "minutes": "invalid_minutes",
    # Task 3 (003-manual-proxy-test): POST /api/proxies/test's `mode` field,
    # same one-code-per-field shape as the entries above.
    "mode": "invalid_mode",
}


def _telegram(request: Request) -> TelegramService:
    """Fetch the owned Telegram service off app state (ARCH §2 boundary rule).

    Typed as `TelegramService` for signature clarity; `app.state` is
    dynamically typed (`Any`), so tests can substitute a duck-typed fake
    here (FastAPI dependency override / monkeypatch) without needing to
    subclass the real Telethon-backed service.
    """
    telegram: TelegramService = request.app.state.telegram
    return telegram


def _error(
    status_code: int, code: str, message: str, *, retry_after: int | None = None
) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if retry_after is not None:
        body["retry_after"] = retry_after
    return JSONResponse(status_code=status_code, content={"error": body})


# Domain exceptions are plain (non-frozen) dataclasses on purpose: Starlette
# clears `exc.__traceback__` after a handled exception, which a frozen
# dataclass rejects with `FrozenInstanceError` — the handler would 500
# instead of returning its mapped status. See `telegram/client.py`'s note.
@dataclass
class NoSession(Exception):
    """No authenticated Telegram session (ARCH §4 channels `401 no_session`)."""

    def __str__(self) -> str:
        return "no telegram session"


@dataclass
class ChannelNotFound(Exception):
    """`PATCH /api/channels/{id}` targeted an id with no `channels` row."""

    channel_id: int

    def __str__(self) -> str:
        return f"channel {self.channel_id} not found"


@dataclass
class ProxyNotFound(Exception):
    """`PATCH /api/proxies/{id}` targeted an id with no `proxies` row."""

    proxy_id: int

    def __str__(self) -> str:
        return f"proxy {self.proxy_id} not found"


@router.get("/status", response_model_exclude_none=True)
async def get_status(request: Request) -> AuthStatusResponse:
    status = await _telegram(request).status()
    return AuthStatusResponse(authenticated=status.authenticated, phone=status.phone)


@router.post("/send-code")
async def send_code(body: PhoneRequest, request: Request) -> dict[str, str]:
    step = await _telegram(request).send_code(body.phone)
    return {"step": step}


@router.post("/verify-code")
async def verify_code(body: CodeRequest, request: Request) -> dict[str, str]:
    step = await _telegram(request).verify_code(body.code)
    return {"step": step}


@router.post("/verify-password")
async def verify_password(body: PasswordRequest, request: Request) -> dict[str, str]:
    step = await _telegram(request).verify_password(body.password)
    return {"step": step}


@router.post("/logout", status_code=204)
async def logout(request: Request) -> None:
    await _telegram(request).logout()


def _db(request: Request) -> sqlite3.Connection:
    """Fetch the owned sqlite connection off app state (ARCH §2 boundary rule)."""
    conn: sqlite3.Connection = request.app.state.db
    return conn


async def _require_session(request: Request) -> TelegramService:
    """Every channels endpoint requires an authenticated session (ARCH §4:
    all three `/api/channels*` routes list `401 no_session`).
    """
    telegram = _telegram(request)
    if not await telegram.is_authenticated():
        raise NoSession()
    return telegram


def _to_channel_seed(dialog: DialogInfo) -> repo.ChannelSeed:
    return repo.ChannelSeed(
        id=dialog.id,
        username=dialog.username,
        title=dialog.title,
        type=dialog.type,
        member_count=dialog.member_count,
    )


def _to_channel_response(row: repo.ChannelRow) -> ChannelResponse:
    return ChannelResponse(
        id=row.id,
        username=row.username,
        title=row.title,
        type=row.type,
        member_count=row.member_count,
        enabled=row.enabled,
        last_scanned=row.last_scanned,
        configs_found=row.configs_found,
    )


@channels_router.get("")
async def list_channels(request: Request) -> list[ChannelResponse]:
    telegram = await _require_session(request)
    conn = _db(request)
    rows = repo.list_channels(conn)
    if not rows:
        # ARCH §10 traceability: "Channels auto-seed on S2 -> GET
        # /api/channels (seeded on first login)" names GET itself as the
        # seeding path. Simplest reading that satisfies both that line and
        # the AC ("after first successful login, GET /api/channels returns
        # the account's channels+groups without any manual entry"): an
        # empty table means this is the first call after login, so seed
        # once here before returning rather than requiring a separate
        # explicit seed call.
        dialogs = await telegram.list_dialogs()
        repo.upsert_channels(conn, [_to_channel_seed(d) for d in dialogs])
        rows = repo.list_channels(conn)
    return [_to_channel_response(row) for row in rows]


@channels_router.post("/refresh")
async def refresh_channels(request: Request) -> ChannelRefreshResponse:
    telegram = await _require_session(request)
    conn = _db(request)
    dialogs = await telegram.list_dialogs()
    added = repo.upsert_channels(conn, [_to_channel_seed(d) for d in dialogs])
    rows = repo.list_channels(conn)
    return ChannelRefreshResponse(added=added, channels=[_to_channel_response(r) for r in rows])


@channels_router.patch("/bulk")
async def patch_channels_bulk(
    body: ChannelBulkPatchRequest, request: Request
) -> ChannelBulkPatchResponse:
    # Registered BEFORE `/{channel_id}` below: Starlette matches path
    # patterns in registration order on the literal path shape first (int
    # conversion of `channel_id` only happens after a path match), so
    # `/bulk` would otherwise be swallowed by `/{channel_id}` and fail as a
    # bad int rather than ever reaching this handler.
    await _require_session(request)
    conn = _db(request)
    # All-or-nothing (002-channel-bulk-actions Task 2 AC): compute missing
    # ids BEFORE mutating anything, off the already-existing `list_channels`
    # read (no new SQL here — ARCH §2 boundary keeps all SQL in
    # `pool/repo.py`), so a batch with any bad id 404s without touching the
    # real ones (`set_channels_enabled` itself would still update the valid
    # ids even when some are missing — that's fine for Task 1's contract,
    # but this route rejects the whole request before ever calling it).
    existing_ids = {row.id for row in repo.list_channels(conn)}
    missing_ids = [cid for cid in body.channel_ids if cid not in existing_ids]
    if missing_ids:
        raise ChannelNotFound(missing_ids[0])
    repo.set_channels_enabled(conn, body.channel_ids, body.enabled)
    return ChannelBulkPatchResponse(updated=body.channel_ids)


@channels_router.patch("/{channel_id}")
async def patch_channel(
    channel_id: int, body: ChannelPatchRequest, request: Request
) -> ChannelPatchResponse:
    await _require_session(request)
    conn = _db(request)
    existed = repo.set_channel_enabled(conn, channel_id, body.enabled)
    if not existed:
        raise ChannelNotFound(channel_id)
    return ChannelPatchResponse(id=channel_id, enabled=body.enabled)


# --- Scans / proxies / subscription (T12, T20, ARCH §4) --------------------
#
# T12's explicit endpoint list is POST /api/scan, GET /api/scan/status,
# GET /api/proxies, GET /sub, GET /api/export — NOT `POST /api/backfill`
# (ARCH §4 lists it in the same "Scans" table, but the scheduler's backfill
# path doesn't exist yet; `scheduler/loop.py`'s own module docstring names
# it T26 scope), which stays a separate later task. T20 added the
# `status/protocol/country/search/sort/dir` query params on `GET
# /api/proxies` and the `pinned` half of `PATCH /api/proxies/{id}`; T23
# completes it with the `status` half (blacklist/un-blacklist).


def _scheduler(request: Request) -> Scheduler:
    """Fetch the owned `Scheduler` off app state (ARCH §2 boundary rule —
    scan orchestration only ever happens through this one service object;
    this module never runs a scan inline or imports Telethon/subprocess).
    """
    scheduler: Scheduler = request.app.state.scheduler
    return scheduler


def _log_task_exception(task: asyncio.Task[Any]) -> None:
    """Done-callback: a fire-and-forget background task's exception would
    otherwise only surface as an unretrieved-exception warning at GC time
    (ARCH §7 "never swallow silently") — log it here instead. The scan
    itself already can't throw past `_test_one_config_safe`/the per-channel
    try/except (ARCH §7 scheduler resilience), so this is a last-resort net
    for anything genuinely unexpected.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("api.background_task_failed", exc_info=exc)


def _fire_and_forget(request: Request, coro: Coroutine[Any, Any, Any]) -> None:
    """Kick a scheduler coroutine as a background asyncio task so
    `POST /api/scan` returns promptly (ARCH §4) instead of blocking the HTTP
    response on the whole scan. A strong reference is kept in
    `app.state.background_tasks` until the task finishes — asyncio only
    weakly tracks fire-and-forget tasks otherwise, and a task can be
    garbage-collected mid-flight.
    """
    tasks: set[asyncio.Task[Any]] = request.app.state.background_tasks
    task = asyncio.create_task(coro)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    task.add_done_callback(_log_task_exception)


@scan_router.post("/scan", status_code=202)
async def start_scan(request: Request) -> ScanStartResponse:
    """`POST /api/scan` (ARCH §4 scans). Reads `scheduler.is_scanning`
    BEFORE kicking the background task, with no `await` in between — that
    is what makes the "started" vs "queued" read race-free under asyncio's
    cooperative scheduling (same reasoning `Scheduler.run_scan()` itself
    documents for its own lock check): nothing else can acquire/release the
    single-scan lock between this read and `_fire_and_forget` scheduling
    the task. The scheduler's own lock (not this route) is what actually
    prevents two scans running concurrently (FR-20, "the scheduler already
    enforces the lock") — this route only decides which status string to
    report back, and still calls `run_scan()` unconditionally so the
    scheduler's own `is_queued` bookkeeping stays accurate too.
    """
    await _require_session(request)
    scheduler = _scheduler(request)
    already_scanning = scheduler.is_scanning
    _fire_and_forget(request, scheduler.run_scan())
    return ScanStartResponse(status="queued" if already_scanning else "started")


@scan_router.post("/backfill", status_code=202)
async def start_backfill(body: BackfillRequest, request: Request) -> ScanStartResponse:
    """`POST /api/backfill` (ARCH §4 scans, VR-8, F3, AC-V7 backfill half).
    Same race-free `is_scanning`-snapshot-before-fire shape as `start_scan`
    above — the difference is what happens on the scheduler side: unlike
    `run_scan()`'s no-op-when-busy queue, `Scheduler.run_backfill()` blocks
    on the single-scan lock, so a "queued" backfill genuinely runs once the
    in-flight scan releases it (UX.md M2: "if a scan is already running,
    the button reads Queue backfill" — it still fires, it just waits its
    turn) rather than being dropped.
    """
    await _require_session(request)
    scheduler = _scheduler(request)
    already_scanning = scheduler.is_scanning
    _fire_and_forget(request, scheduler.run_backfill(body.minutes))
    return ScanStartResponse(status="queued" if already_scanning else "started")


@scan_router.get("/scan/status")
async def scan_status(request: Request) -> ScanStatusResponse:
    """`GET /api/scan/status` (ARCH §4) — reads the scheduler's live
    progress; no SQL, no session requirement (ARCH §4 lists no errors for
    this endpoint). `next_scan_at` now reflects the scheduler's real
    periodic schedule (T17 — the StatusStrip derives its countdown from
    it). `flood_wait_until` (T27, EC-4) reads the telegram service's own
    in-memory deadline — set while an `iter_history` FloodWait sleep is in
    progress, `None` otherwise — so a freshly (re)connected client can
    reconstruct the S2 banner countdown via this REST fallback even if it
    missed the transient `flood_wait` WS event.
    """
    scheduler = _scheduler(request)
    return ScanStatusResponse(
        state=scheduler.state,
        channel=scheduler.channel,
        tested=scheduler.tested,
        total=scheduler.total,
        next_scan_at=scheduler.next_scan_at,
        flood_wait_until=_telegram(request).flood_wait_until,
    )


def _to_proxy_response(row: repo.ProxyRow) -> ProxyResponse:
    return ProxyResponse(
        id=row.id,
        protocol=row.protocol,
        address=row.address,
        port=row.port,
        remark=row.remark,
        transport=row.transport,
        security=row.security,
        status=row.status,
        latency_ms=row.latency_ms,
        speed_kbps=row.speed_kbps,
        country_code=row.country_code,
        pinned=row.pinned,
        first_channel_title=row.first_channel_title,
        last_tested=row.last_tested,
        raw_uri=row.raw_uri,
    )


@scan_router.get("/proxies")
async def get_proxies(
    request: Request,
    status: repo.ProxyStatus = "working",
    protocol: Literal["vmess", "vless", "trojan", "ss"] | None = None,
    country: str | None = None,
    search: str | None = None,
    sort: str = "latency_ms",
    dir: str = "asc",
) -> list[ProxyResponse]:
    """`GET /api/proxies` (ARCH §4, T20) — `status/protocol/country/search/
    sort/dir` all optional, default `status=working`. `sort`/`dir` are
    plain `str` (not `Literal`) rather than FastAPI-validated enums: ARCH §4
    documents no error response for this endpoint, so an unrecognized value
    falls back to the default inside `repo.list_proxies` instead of 400ing
    (see that function's `_SORT_COLUMNS` docstring). All SQL stays in
    `pool/repo.py`.
    """
    conn = _db(request)
    rows = repo.list_proxies(
        conn,
        status=status,
        protocol=protocol,
        country=country,
        search=search,
        sort=sort,
        sort_dir=dir,
    )
    return [_to_proxy_response(row) for row in rows]


@scan_router.patch("/proxies/{proxy_id}")
async def patch_proxy(
    proxy_id: int, body: ProxyPatchRequest, request: Request
) -> ProxyPatchResponse:
    """`PATCH /api/proxies/{id}` (ARCH §4) — `pinned` and/or `status`, both
    optional. `status` is Pydantic-restricted to `"blacklisted"|"untested"`
    (`ProxyPatchRequest`), so anything else 400s as `invalid_status` before
    this body even runs (ARCH §4). Blacklisting removes the row from the
    default `status=working` `GET /api/proxies` view immediately (F4
    step 3); un-blacklisting (`status:"untested"`) returns it to testing
    rotation (F4 step 4). One `repo.patch_proxy` round trip covers either
    field alone or both together.
    """
    conn = _db(request)
    result = repo.patch_proxy(conn, proxy_id, pinned=body.pinned, status=body.status)
    if result is None:
        raise ProxyNotFound(proxy_id)
    pinned, status = result
    return ProxyPatchResponse(id=proxy_id, pinned=pinned, status=status)


@scan_router.post("/proxies/test", status_code=202)
async def start_manual_test(body: ProxyTestRequest, request: Request) -> ScanStartResponse:
    """`POST /api/proxies/test` (003-manual-proxy-test Task 3) — a scoped
    revalidation over `body.proxy_ids`. All-or-nothing: any id not present
    in `proxies` 404s the WHOLE batch (`ProxyNotFound`, same shape `PATCH
    /api/proxies/{id}` uses) BEFORE `run_manual_test` is ever scheduled — no
    partial test. Same race-free `is_scanning`-snapshot-before-fire shape as
    `start_scan`/`start_backfill` above; `Scheduler.run_manual_test` shares
    `run_backfill`'s blocking-lock queue behavior (ARCH/SPEC 003 design
    spine), so "queued" here genuinely runs once the in-flight scan/backfill
    releases the lock.
    """
    conn = _db(request)
    scheduler = _scheduler(request)
    rows = repo.list_proxies_by_ids(conn, body.proxy_ids)
    found = {row.id for row in rows}
    missing = [proxy_id for proxy_id in body.proxy_ids if proxy_id not in found]
    if missing:
        raise ProxyNotFound(missing[0])
    already_scanning = scheduler.is_scanning
    _fire_and_forget(request, scheduler.run_manual_test(body.proxy_ids, body.mode))
    return ScanStartResponse(status="queued" if already_scanning else "started")


@scan_router.get("/export")
async def export_proxies(request: Request, format: Literal["txt"] = "txt") -> PlainTextResponse:
    """`GET /api/export?format=txt` (ARCH §4) — plain newline-joined
    `raw_uri`s (NOT base64, unlike `/sub`). `format` only ever validates to
    `"txt"` at v1 (ARCH §4 lists no other export format); any other value
    fails FastAPI/Pydantic query validation and is mapped to `400` by the
    existing `RequestValidationError` handler below.
    """
    conn = _db(request)
    rows = repo.list_proxies(conn)
    body = "\n".join(row.raw_uri for row in rows)
    return PlainTextResponse(body, media_type="text/plain")


def _to_settings_response(values: dict[str, str]) -> SettingsResponse:
    return SettingsResponse(
        scan_interval_min=int(values["scan_interval_min"]),
        test_workers=int(values["test_workers"]),
        connect_timeout_s=int(values["connect_timeout_s"]),
        probe_timeout_s=int(values["probe_timeout_s"]),
        probe_url=values["probe_url"],
        speed_url=values["speed_url"],
        speedtest_top_n=int(values["speedtest_top_n"]),
    )


@scan_router.get("/settings")
async def get_settings_endpoint(request: Request) -> SettingsResponse:
    """`GET /api/settings` (ARCH §4) — the 6 S3 tunables, typed on read
    from the `settings` KV table (ARCH §9 "typed on read, not a one-row
    wide table").
    """
    conn = _db(request)
    values = await db.to_thread(repo.get_all_settings, conn)
    return _to_settings_response(values)


@scan_router.put("/settings")
async def put_settings(body: SettingsRequest, request: Request) -> SettingsResponse:
    """`PUT /api/settings` (ARCH §4, FR-31) — `body` is already VR-3..7
    validated by Pydantic before this ever runs (a validation failure never
    reaches here at all — `RequestValidationError` maps it to `400 {field,
    message}` via the handler below), so this is a straight persist-then-
    reread. Applied from the next scan cycle (AC-V6) — `scheduler/loop.py`
    re-reads settings fresh at the start of every cycle, never mid-cycle.
    """
    conn = _db(request)
    await db.to_thread(
        repo.set_settings,
        conn,
        {
            "scan_interval_min": str(body.scan_interval_min),
            "test_workers": str(body.test_workers),
            "connect_timeout_s": str(body.connect_timeout_s),
            "probe_timeout_s": str(body.probe_timeout_s),
            "probe_url": body.probe_url,
            "speed_url": body.speed_url,
            "speedtest_top_n": str(body.speedtest_top_n),
        },
    )
    values = await db.to_thread(repo.get_all_settings, conn)
    return _to_settings_response(values)


@sub_router.get("/sub")
async def get_subscription(request: Request) -> PlainTextResponse:
    """`GET /sub` (ARCH §4/§9) — TOP-LEVEL path, not under `/api`, because
    v2rayNG/subscription clients fetch this URL directly. Base64 of the
    newline-joined WORKING `raw_uri`s, re-served byte-for-byte verbatim
    (ARCH §9 — the app never rewrites configs).
    """
    conn = _db(request)
    rows = repo.list_proxies(conn)
    joined = "\n".join(row.raw_uri for row in rows)
    encoded = base64.b64encode(joined.encode("utf-8")).decode("ascii")
    return PlainTextResponse(encoded, media_type="text/plain")


def register_exception_handlers(app: FastAPI) -> None:
    """Wire the ARCH §7 typed-exception -> HTTP mapping onto `app`.

    Called once from `main.py` alongside `app.include_router(router)`.
    """

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first = exc.errors()[0]
        field = str(first["loc"][-1]) if first["loc"] else ""
        code = _FIELD_TO_CODE.get(field, "invalid_request")
        return _error(400, code, f"{field}: {first['msg']}" if field else first["msg"])

    @app.exception_handler(FloodWait)
    async def _handle_flood_wait(request: Request, exc: FloodWait) -> JSONResponse:
        return _error(429, "flood_wait", str(exc), retry_after=exc.retry_after)

    @app.exception_handler(InvalidPhone)
    async def _handle_invalid_phone(request: Request, exc: InvalidPhone) -> JSONResponse:
        return _error(400, "invalid_phone", str(exc))

    @app.exception_handler(InvalidCode)
    async def _handle_invalid_code(request: Request, exc: InvalidCode) -> JSONResponse:
        return _error(400, "invalid_code", str(exc))

    @app.exception_handler(CodeExpired)
    async def _handle_code_expired(request: Request, exc: CodeExpired) -> JSONResponse:
        return _error(401, "code_expired", str(exc))

    @app.exception_handler(WrongPassword)
    async def _handle_wrong_password(request: Request, exc: WrongPassword) -> JSONResponse:
        return _error(400, "wrong_password", str(exc))

    @app.exception_handler(SessionExpired)
    async def _handle_session_expired(request: Request, exc: SessionExpired) -> JSONResponse:
        return _error(401, "session_expired", str(exc))

    @app.exception_handler(TelegramUnreachable)
    async def _handle_telegram_unreachable(
        request: Request, exc: TelegramUnreachable
    ) -> JSONResponse:
        # ARCH §4/§7: a Telegram connect that can't be established at all
        # (proxy down, network blocks MTProto) is a typed 503 — never a hung
        # request or a bare 500. `GET /api/auth/status` deliberately never
        # reaches this: it degrades to `authenticated:false`
        # (client.py::is_authenticated) so the App guard can render S4
        # immediately instead of parking on "Loading…".
        return _error(
            503,
            "telegram_unreachable",
            "Cannot reach Telegram — check the network/proxy (TELEGRAM_PROXY) and try again.",
        )

    @app.exception_handler(NoSession)
    async def _handle_no_session(request: Request, exc: NoSession) -> JSONResponse:
        return _error(401, "no_session", str(exc))

    @app.exception_handler(ChannelNotFound)
    async def _handle_channel_not_found(request: Request, exc: ChannelNotFound) -> JSONResponse:
        return _error(404, "not_found", str(exc))

    @app.exception_handler(ProxyNotFound)
    async def _handle_proxy_not_found(request: Request, exc: ProxyNotFound) -> JSONResponse:
        return _error(404, "not_found", str(exc))
