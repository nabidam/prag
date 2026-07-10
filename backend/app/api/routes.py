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

import sqlite3
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.models import (
    AuthStatusResponse,
    ChannelPatchRequest,
    ChannelPatchResponse,
    ChannelRefreshResponse,
    ChannelResponse,
    CodeRequest,
    PasswordRequest,
    PhoneRequest,
)
from app.pool import repo
from app.telegram.client import (
    CodeExpired,
    DialogInfo,
    FloodWait,
    InvalidCode,
    InvalidPhone,
    SessionExpired,
    TelegramService,
    WrongPassword,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
channels_router = APIRouter(prefix="/api/channels", tags=["channels"])

# VR-1/VR-2 validation errors on these fields reuse the same domain error
# codes ARCH §4 documents for the Telegram-side rejection of the same field
# (e.g. a malformed phone and a Telegram-rejected phone both read as
# `invalid_phone` to the client) — one error code per field, not two.
_FIELD_TO_CODE = {"phone": "invalid_phone", "code": "invalid_code", "password": "wrong_password"}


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


@dataclass(frozen=True)
class NoSession(Exception):
    """No authenticated Telegram session (ARCH §4 channels `401 no_session`)."""

    def __str__(self) -> str:
        return "no telegram session"


@dataclass(frozen=True)
class ChannelNotFound(Exception):
    """`PATCH /api/channels/{id}` targeted an id with no `channels` row."""

    channel_id: int

    def __str__(self) -> str:
        return f"channel {self.channel_id} not found"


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

    @app.exception_handler(NoSession)
    async def _handle_no_session(request: Request, exc: NoSession) -> JSONResponse:
        return _error(401, "no_session", str(exc))

    @app.exception_handler(ChannelNotFound)
    async def _handle_channel_not_found(request: Request, exc: ChannelNotFound) -> JSONResponse:
        return _error(404, "not_found", str(exc))
