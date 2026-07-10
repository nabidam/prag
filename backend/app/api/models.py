"""Pydantic request/response models for the `/api/auth/*` surface (ARCH §4).

Validated here per the ARCH §7 trust boundary — VR-1 (phone) and VR-2 (code)
are enforced with field validators before any request body ever reaches
`app.state.telegram`. This is the only place untrusted auth input enters the
system; `routes.py` never inspects raw dicts itself.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, field_validator

# VR-1: "non-empty, E.164-ish (leading +, digits)". E.164 numbers are a
# leading '+', a country code with no leading 0, then digits, 8-15 digits
# total after the '+' (E.164's own upper bound is 15 digits including the
# country code; we ask for at least 7 so single/short garbage is rejected).
_PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


class PhoneRequest(BaseModel):
    """`POST /api/auth/send-code` body."""

    phone: str

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str) -> str:
        if not _PHONE_RE.match(value):
            raise ValueError("must be E.164 format, e.g. +15551234567")
        return value


class CodeRequest(BaseModel):
    """`POST /api/auth/verify-code` body."""

    code: str

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        # VR-2: "numeric, expected length". The PRD doesn't pin an exact
        # digit count (Telegram varies code length by account/region) and
        # the real length/expiry check happens Telegram-side (CodeExpired /
        # InvalidCode raised from telegram/client.py) — this boundary check
        # only enforces the explicit "reject non-numeric" rule plus
        # non-empty, so garbage never reaches the Telethon call.
        if not value.isdigit():
            raise ValueError("must be numeric")
        return value


class PasswordRequest(BaseModel):
    """`POST /api/auth/verify-password` body."""

    password: str

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be empty")
        return value


class AuthStatusResponse(BaseModel):
    """`GET /api/auth/status` response shape (ARCH §4) — `phone` is optional,
    omitted from the JSON body entirely (not sent as `null`) when absent.
    """

    authenticated: bool
    phone: str | None = None
