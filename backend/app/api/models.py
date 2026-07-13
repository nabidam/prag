"""Pydantic request/response models for the `/api/auth/*` surface (ARCH §4).

Validated here per the ARCH §7 trust boundary — VR-1 (phone) and VR-2 (code)
are enforced with field validators before any request body ever reaches
`app.state.telegram`. This is the only place untrusted auth input enters the
system; `routes.py` never inspects raw dicts itself.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlparse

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


class ChannelResponse(BaseModel):
    """One `channels` row — the `GET /api/channels` item shape (ARCH §4)."""

    id: int
    username: str | None = None
    title: str
    type: Literal["channel", "group"]
    member_count: int | None = None
    enabled: bool
    last_scanned: int | None = None
    configs_found: int


class ChannelPatchRequest(BaseModel):
    """`PATCH /api/channels/{id}` body (ARCH §4)."""

    enabled: bool


class ChannelPatchResponse(BaseModel):
    """`PATCH /api/channels/{id}` response shape (ARCH §4)."""

    id: int
    enabled: bool


class ChannelBulkPatchRequest(BaseModel):
    """`PATCH /api/channels/bulk` body (ARCH §4 delta, 002-channel-bulk-
    actions Task 2) — same `enabled` field as `ChannelPatchRequest` plus the
    target id list.
    """

    channel_ids: list[int]
    enabled: bool


class ChannelBulkPatchResponse(BaseModel):
    """`PATCH /api/channels/bulk` response shape (002-channel-bulk-actions
    Task 2): the ids that were updated. All-or-nothing per the route (any
    missing id 404s the whole batch), so on success this always equals the
    request's `channel_ids`.
    """

    updated: list[int]


class ChannelRefreshResponse(BaseModel):
    """`POST /api/channels/refresh` response shape (ARCH §4).

    ARCH §4 specifies `{added: number, channels: [...]}` without pinning
    down whether `channels` is the newly-added subset or the full post-
    refresh list. Simplest reading that matches `channels: [...]` having
    the same item shape as `GET /api/channels`: it's the full list, so the
    frontend can refresh its table straight from this response without an
    immediate follow-up GET.
    """

    added: int
    channels: list[ChannelResponse]


class ScanStartResponse(BaseModel):
    """`POST /api/scan` response shape (ARCH §4). Reused as-is for
    `POST /api/backfill` (T26) — ARCH §4 documents the identical
    `202 {status:"started"|"queued"}` shape for both, so this is the same
    response model rather than a duplicate `BackfillStartResponse`.
    """

    status: Literal["started", "queued"]


class BackfillRequest(BaseModel):
    """`POST /api/backfill` body (ARCH §4) — VR-8: integer 1-10080 minutes
    (<= 7 days). A validation failure never reaches the route (same
    `RequestValidationError` -> `400 {field,message}` mapping every other
    field validator here relies on, `routes.py`'s `_FIELD_TO_CODE["minutes"]
    -> "invalid_minutes"` per ARCH §4).
    """

    minutes: int

    @field_validator("minutes")
    @classmethod
    def _validate_minutes(cls, value: int) -> int:
        if not (1 <= value <= 10080):
            raise ValueError("must be between 1 and 10080")
        return value


class ScanStatusResponse(BaseModel):
    """`GET /api/scan/status` response shape (ARCH §4):
    `{state, channel?, tested, total, next_scan_at, flood_wait_until?}`.

    ARCH §4 marks only `channel` and `flood_wait_until` with `?`
    (absent-when-not-applicable); `next_scan_at` has no `?`, so it stays a
    real (if currently always-`null`, T17 scope) key in the body rather
    than being omitted. Because of that mix, this response deliberately
    does NOT use `response_model_exclude_none` (unlike `AuthStatusResponse`)
    — every field is always serialized, `null` where not yet applicable.
    """

    state: Literal["idle", "scanning", "testing", "revalidating", "backfilling"]
    channel: int | None = None
    tested: int
    total: int
    next_scan_at: int | None = None
    flood_wait_until: int | None = None


class ProxyResponse(BaseModel):
    """One `proxies` row — the `GET /api/proxies` item shape (ARCH §4).

    `raw_uri` is included verbatim (ARCH §9) so the frontend builds QR/copy
    (M1, F2) without a round-trip. `first_channel_title` (a joined-in
    string, not the raw `first_channel` id) is what ARCH §4 names in the
    contract.
    """

    id: int
    protocol: Literal["vmess", "vless", "trojan", "ss"]
    address: str
    port: int
    remark: str | None = None
    transport: str | None = None
    security: str | None = None
    status: Literal["untested", "working", "dead", "blacklisted"]
    latency_ms: int | None = None
    speed_kbps: int | None = None
    country_code: str | None = None
    pinned: bool
    first_channel_title: str | None = None
    last_tested: int | None = None
    raw_uri: str


class ProxyPatchRequest(BaseModel):
    """`PATCH /api/proxies/{id}` body (ARCH §4): `{pinned?: bool, status?:
    "blacklisted"|"untested"}`, both optional. `status` is a `Literal` (not
    the full `ProxyStatus`) so any other value — including the two ARCH
    never lists as PATCH-able, `"working"`/`"dead"` — fails Pydantic
    validation and maps to `400 invalid_status` via `routes.py`'s
    `_FIELD_TO_CODE`.
    """

    pinned: bool | None = None
    status: Literal["blacklisted", "untested"] | None = None


class ProxyTestRequest(BaseModel):
    """`POST /api/proxies/test` body (003-manual-proxy-test Task 3):
    `{proxy_ids: int[], mode: "latency"|"speed"}`. `mode` is a `Literal` (not
    a free string) so anything else fails Pydantic validation and maps to
    `400 invalid_mode` via `routes.py`'s `_FIELD_TO_CODE`, before the route
    ever touches the id batch or the scheduler.
    """

    proxy_ids: list[int]
    mode: Literal["latency", "speed"]


class SettingsResponse(BaseModel):
    """`GET`/`PUT /api/settings` response shape (ARCH §4: the settings knobs)."""

    scan_interval_min: int
    test_workers: int
    connect_timeout_s: int
    probe_timeout_s: int
    probe_url: str
    speed_url: str
    speedtest_top_n: int


class SettingsRequest(BaseModel):
    """`PUT /api/settings` body (ARCH §4) — the full settings object, VR-3..7
    enforced field-by-field. VR-9 (Save blocked while any field invalid) is
    the S3 form's own concern (T25); this model is what makes an
    out-of-range field 400 rather than silently persisting (EC-9).
    """

    scan_interval_min: int
    test_workers: int
    connect_timeout_s: int
    probe_timeout_s: int
    probe_url: str
    speed_url: str
    speedtest_top_n: int

    @field_validator("scan_interval_min")
    @classmethod
    def _validate_scan_interval_min(cls, value: int) -> int:
        # VR-3: integer >= 1 minute.
        if value < 1:
            raise ValueError("must be >= 1 minute")
        return value

    @field_validator("test_workers")
    @classmethod
    def _validate_test_workers(cls, value: int) -> int:
        # VR-4: integer 1-100.
        if not (1 <= value <= 100):
            raise ValueError("must be between 1 and 100")
        return value

    @field_validator("connect_timeout_s", "probe_timeout_s")
    @classmethod
    def _validate_timeouts(cls, value: int) -> int:
        # VR-5: integer >= 1 second.
        if value < 1:
            raise ValueError("must be >= 1 second")
        return value

    @field_validator("probe_url", "speed_url")
    @classmethod
    def _validate_probe_url(cls, value: str) -> str:
        # VR-6: valid absolute http(s) URL (probe_url + speed_url share the
        # same rule — both are proxied http(s) GET targets).
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("must be a valid absolute http(s) URL")
        return value

    @field_validator("speedtest_top_n")
    @classmethod
    def _validate_speedtest_top_n(cls, value: int) -> int:
        # VR-7: integer >= 0 (0 disables speed test).
        if value < 0:
            raise ValueError("must be >= 0")
        return value


class ProxyPatchResponse(BaseModel):
    """`PATCH /api/proxies/{id}` response shape (ARCH §4): `{id, pinned,
    status}` — always both fields, whichever of the two the request patched
    (ARCH §4 shape; T23 completes the `status` half T20 deferred).
    """

    id: int
    pinned: bool
    status: Literal["untested", "working", "dead", "blacklisted"]
