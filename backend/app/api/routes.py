"""`/api/auth/*` REST surface (ARCH §4 auth table).

Thin per ARCH §2 (`api/routes.py` "Thin: validate, call services, shape
responses. Does NOT do business logic."): every handler here validates the
body via `api/models.py` Pydantic models, delegates to the single
`TelegramService` held on `app.state.telegram` (ARCH §2 boundary rule — this
module never imports Telethon), and shapes the response exactly per the
ARCH §4 contract.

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

from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.models import AuthStatusResponse, CodeRequest, PasswordRequest, PhoneRequest
from app.telegram.client import (
    CodeExpired,
    FloodWait,
    InvalidCode,
    InvalidPhone,
    SessionExpired,
    TelegramService,
    WrongPassword,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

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
