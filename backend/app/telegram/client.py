"""Owns the single Telethon client (ARCHITECTURE.md §2 `telegram/client.py` row).

This module is the only place in the backend that imports Telethon (ARCH §2
boundary rule: `api/*` never imports Telethon or subprocess code — it calls
this module's `TelegramService` instead, held on `app.state`).

T3 scope: phone -> code -> optional 2FA password login, session persistence
at `SESSION_PATH`, and auth status. T6 adds `list_dialogs` (channel/group
seeding). T11 adds `iter_history` — the manual-scan catch-up read
(`scheduler/loop.py` needs a "read a channel's history since a timestamp"
capability and ARCH §2 puts all Telethon behind this service, so it lands
here rather than in the scheduler). T17 adds the live-forward wiring:
`set_new_message_handler` lets the scheduler register a plain async
callback `(chat_id, text) -> None`; this module owns only the Telethon
`events.NewMessage` plumbing that invokes it (ARCH §2 boundary rule — this
stays the ONLY module importing Telethon, and it must NOT import
`scheduler`, so the wiring runs scheduler -> telegram, never the other
way). `session_expired`/`flood_wait` WS events (T27) are still later.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from telethon import TelegramClient, events
from telethon.errors import (
    AuthKeyError,
    AuthKeyUnregisteredError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    RPCError,
    SessionPasswordNeededError,
)

from app.config import Settings

logger = logging.getLogger(__name__)

# Telethon's `flood_sleep_threshold` (default 60s) silently `asyncio.sleep`s
# through short FloodWaits inside the library call instead of raising. ARCH
# §7 wants FloodWait to surface as a typed error every time (so callers can
# publish the `flood_wait` event / return 429 rather than the event loop
# quietly blocking for up to a minute inside a single await) — set it to 0
# so every FloodWaitError is always raised to us.
_FLOOD_SLEEP_THRESHOLD = 0

# Safety valve on the manual-scan catch-up read (T11): a full user-chosen
# backfill window is T26 scope, not this — this cap just keeps a
# pathologically chatty/never-scanned channel from reading unbounded
# history into memory in one `run_scan()` call.
_HISTORY_LIMIT = 500

LoginStep = Literal["code", "password", "done"]

# T17 live-forward: the scheduler registers one of these with
# `TelegramService.set_new_message_handler`. Invoked with (chat_id, message
# text) for every new text message on every dialog — see `_on_new_message`.
NewMessageCallback = Callable[[int, str], Awaitable[None]]

# URL schemes we accept in `TELEGRAM_PROXY` -> Telethon's `proxy_type` string.
# Telethon's `_parse_proxy` maps these to `python_socks.ProxyType` (async
# path), so `python-socks[asyncio]` must be installed for a proxy to work.
_PROXY_SCHEMES = {"socks5": "socks5", "socks4": "socks4", "http": "http"}


def _parse_proxy(url: str | None) -> dict[str, Any] | None:
    """Turn a `socks5://[user:pass@]host:port` URL into the proxy dict
    Telethon's `TelegramClient(proxy=...)` expects, or `None` for no proxy.

    Raises `ValueError` on a malformed URL / unsupported scheme so a bad
    `TELEGRAM_PROXY` fails loudly at first-connect rather than silently
    connecting to Telegram direct (which would defeat the point of setting it).
    """
    if not url:
        return None
    parsed = urlparse(url)
    scheme = _PROXY_SCHEMES.get(parsed.scheme.lower())
    if scheme is None:
        raise ValueError(
            f"TELEGRAM_PROXY scheme {parsed.scheme!r} unsupported "
            f"(use one of: {', '.join(sorted(_PROXY_SCHEMES))})"
        )
    if not parsed.hostname or not parsed.port:
        raise ValueError("TELEGRAM_PROXY must include a host and port, e.g. socks5://host:1080")
    proxy: dict[str, Any] = {
        "proxy_type": scheme,
        "addr": parsed.hostname,
        "port": parsed.port,
        # rdns=True: resolve DNS through the proxy, not locally — so a host
        # that can't reach Telegram's DNS/IPs directly still works.
        "rdns": True,
    }
    if parsed.username:
        proxy["username"] = parsed.username
    if parsed.password:
        proxy["password"] = parsed.password
    return proxy


@dataclass(frozen=True)
class FloodWait(Exception):
    """Telegram rate-limited us; caller should surface `retry_after` (ARCH §7)."""

    retry_after: int

    def __str__(self) -> str:
        return f"flood wait: retry after {self.retry_after}s"


@dataclass(frozen=True)
class SessionExpired(Exception):
    """The persisted session is no longer valid (ARCH §7, used from T27)."""

    def __str__(self) -> str:
        return "telegram session expired"


@dataclass(frozen=True)
class InvalidPhone(Exception):
    """`send_code` was called with a phone number Telegram rejects (EC-1)."""

    def __str__(self) -> str:
        return "invalid phone number"


@dataclass(frozen=True)
class InvalidCode(Exception):
    """`verify_code` was called with a wrong code (EC-2)."""

    def __str__(self) -> str:
        return "invalid code"


@dataclass(frozen=True)
class CodeExpired(Exception):
    """The login code expired before `verify_code` was called."""

    def __str__(self) -> str:
        return "code expired"


@dataclass(frozen=True)
class WrongPassword(Exception):
    """`verify_password` was called with the wrong 2FA password (EC-3)."""

    def __str__(self) -> str:
        return "wrong password"


@dataclass(frozen=True)
class AuthStatus:
    """Domain shape behind `GET /api/auth/status` (ARCH §4) — no PII beyond phone."""

    authenticated: bool
    phone: str | None = None


@dataclass(frozen=True)
class DialogInfo:
    """One channel/group dialog (ARCH §3 `channels` columns, sans the DB-only
    ones `enabled`/`last_scanned`/`configs_found`/`created_at` the repo owns).

    Plain data — no Telethon type leaks past this module (ARCH §2 boundary
    rule). `pool/repo.py` maps this into its own upsert-input shape so it
    never has to import `telegram/client.py` (ARCH §6 dependency graph has
    no `pool -> telegram` edge).
    """

    id: int
    username: str | None
    title: str
    type: Literal["channel", "group"]
    member_count: int | None


class TelegramService:
    """The single owned Telethon client: login flow + auth status + logout.

    One client instance, one `asyncio.Lock` serializing every Telethon call
    (ARCH §1 concurrency model: "Telegram serial (one Telethon client, one
    lock)"). The client is constructed lazily on first use — building this
    service in `main.py`'s lifespan never touches the network or blocks
    startup on auth.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session_path: Path = settings.session_path
        self._client: TelegramClient | None = None
        self._lock = asyncio.Lock()
        # In-memory only: the phone mid-login, and the phone of the account
        # that completed login this process lifetime. Phone-prefill on a
        # relogin *after a restart* (when this is None again) is T27 scope.
        self._phone: str | None = None
        # T17 live-forward: set by `set_new_message_handler`, invoked by
        # `_on_new_message` once a client is connected. `None` until
        # `main.py`'s lifespan registers the scheduler's callback.
        self._new_message_handler: NewMessageCallback | None = None

    async def send_code(self, phone: str) -> LoginStep:
        """Trigger a real Telegram code send. Always the first login step.

        Telethon only learns whether 2FA is needed once a code is verified
        (`SessionPasswordNeededError` from `sign_in`), so this always
        resolves to `"code"` — kept as a `LoginStep` return (rather than a
        bare `Literal["code"]`) so its shape matches `verify_code`'s for T4.
        """
        async with self._lock:
            client = await self._get_client()
            try:
                await client.send_code_request(phone)
            except FloodWaitError as exc:
                raise FloodWait(retry_after=exc.seconds) from exc
            except PhoneNumberInvalidError as exc:
                logger.warning("telegram.send_code invalid_phone")
                raise InvalidPhone() from exc
            self._phone = phone
            return "code"

    async def verify_code(self, code: str) -> LoginStep:
        """Complete sign-in with the code, or report a 2FA password is needed."""
        async with self._lock:
            if self._phone is None:
                raise RuntimeError("verify_code called before a successful send_code")
            client = await self._get_client()
            try:
                await client.sign_in(phone=self._phone, code=code)
            except SessionPasswordNeededError:
                return "password"
            except FloodWaitError as exc:
                raise FloodWait(retry_after=exc.seconds) from exc
            except PhoneCodeExpiredError as exc:
                logger.warning("telegram.verify_code code_expired")
                raise CodeExpired() from exc
            except PhoneCodeInvalidError as exc:
                logger.warning("telegram.verify_code invalid_code")
                raise InvalidCode() from exc
            self._secure_session_file()
            return "done"

    async def verify_password(self, password: str) -> LoginStep:
        """Complete 2FA sign-in. Never logs the password itself (NFR-2)."""
        async with self._lock:
            client = await self._get_client()
            try:
                await client.sign_in(password=password)
            except FloodWaitError as exc:
                raise FloodWait(retry_after=exc.seconds) from exc
            except PasswordHashInvalidError as exc:
                logger.warning("telegram.verify_password wrong_password")
                raise WrongPassword() from exc
            self._secure_session_file()
            return "done"

    async def is_authenticated(self) -> bool:
        """True iff a usable session is on disk and Telegram still honors it.

        No session file at all is answered from the filesystem alone — no
        client is constructed and no network call is made, so this is safe
        to call at any time (including headless, with no Telegram
        credentials configured).
        """
        if not self._session_path.exists():
            return False
        client = await self._get_client()
        try:
            return bool(await client.is_user_authorized())
        except (AuthKeyError, AuthKeyUnregisteredError):
            # GET /api/auth/status (ARCH §4) has no error case — an invalid
            # session reads as "not authenticated", not a thrown error.
            logger.warning("telegram.session_invalid")
            return False

    async def status(self) -> AuthStatus:
        """Backs `GET /api/auth/status` (ARCH §4)."""
        authenticated = await self.is_authenticated()
        if not authenticated:
            return AuthStatus(authenticated=False)
        return AuthStatus(authenticated=True, phone=self._phone)

    async def list_dialogs(self) -> list[DialogInfo]:
        """Fetch the account's channel/group dialogs (ARCH §4 channels seed).

        Serialized under the same lock as every other Telethon call — ARCH
        §1/§2 "Telegram serial (one Telethon client, one lock)". Private 1:1
        chats are skipped: they have no slot in the `channels` table's
        `type` CHECK constraint (ARCH §3) and aren't a proxy-config source.
        """
        async with self._lock:
            client = await self._get_client()
            try:
                dialogs = await client.get_dialogs()
            except FloodWaitError as exc:
                raise FloodWait(retry_after=exc.seconds) from exc
            result: list[DialogInfo] = []
            for dialog in dialogs:
                dialog_type: Literal["channel", "group"]
                if dialog.is_group:
                    dialog_type = "group"
                elif dialog.is_channel:
                    dialog_type = "channel"
                else:
                    continue
                entity = dialog.entity
                result.append(
                    DialogInfo(
                        id=dialog.id,
                        username=getattr(entity, "username", None),
                        title=dialog.title,
                        type=dialog_type,
                        member_count=getattr(entity, "participants_count", None),
                    )
                )
            return result

    async def iter_history(self, channel_id: int, since: int | None) -> list[str]:
        """Read text messages posted in `channel_id` after `since` (unix
        seconds, exclusive; `None` reads from the beginning of the channel's
        history) — the manual-scan catch-up read (T11 `scheduler/loop.py`,
        ARCH §2 "read history since `channels.last_scanned`"). Non-text
        messages (media-only, service messages) are skipped: only
        `Message.message` is returned, so the parser (a pure function over
        text) never has to know about Telethon message types.

        Serialized under the same lock as every other Telethon call (ARCH
        §1/§2 "Telegram serial"). Bounded by `_HISTORY_LIMIT` per call as a
        safety valve — see its docstring.
        """
        async with self._lock:
            client = await self._get_client()
            offset_date = datetime.fromtimestamp(since, tz=UTC) if since is not None else None
            texts: list[str] = []
            try:
                async for message in client.iter_messages(
                    channel_id, offset_date=offset_date, reverse=True, limit=_HISTORY_LIMIT
                ):
                    if message.message:
                        texts.append(message.message)
            except FloodWaitError as exc:
                raise FloodWait(retry_after=exc.seconds) from exc
            return texts

    def set_new_message_handler(self, callback: NewMessageCallback) -> None:
        """Register the scheduler's live-forward callback (T17, FR-3/18).

        Called once from `main.py`'s lifespan with
        `scheduler.handle_new_message` — this module never imports
        `scheduler` itself (ARCH §2 boundary rule), it only stores and
        later invokes a plain async callable, which is what keeps the
        dependency edge scheduler -> telegram and never the reverse.
        Storing it here (rather than registering the Telethon event
        handler immediately) matches this class's lazy-connect principle:
        the actual `client.add_event_handler` call happens inside
        `_get_client()`, once, the first time a client is actually built.
        """
        self._new_message_handler = callback

    async def _on_new_message(self, event: events.NewMessage.Event) -> None:
        """Telethon's dispatch callback for every new message on every
        dialog (T17 FR-3/18 live-forward). Registered with the broadest
        possible filter — `events.NewMessage()`, no per-chat filter —
        because Telethon has no cheap way to dynamically add/remove a chat
        filter as channels get toggled enabled/disabled later (T6 `PATCH
        /api/channels/{id}`); the registered callback (the scheduler) is
        what decides whether `event.chat_id` is actually a known, enabled
        channel — this module stays DB-free either way (ARCH §2). A
        dynamic per-channel Telethon filter would be a possible future
        refinement, not required by FR-3's "new configs are ingested
        automatically" (ambiguity rule: simplest interpretation, noted
        here per CONVENTIONS).

        Non-text messages are skipped, mirroring `iter_history`. Any
        error — including one raised from the registered callback itself
        — is logged and swallowed here: an unhandled exception would
        otherwise propagate into Telethon's own event-dispatch loop
        (ARCH §7 "never swallow silently, but a live-forward failure must
        never affect the rest of the running app").
        """
        if self._new_message_handler is None:
            return
        text = event.message.message
        if not text:
            return
        try:
            await self._new_message_handler(event.chat_id, text)
        except Exception:
            logger.exception("telegram.new_message_handler_failed chat_id=%s", event.chat_id)

    async def logout(self) -> None:
        """Log out server-side, drop the local client, delete the session.

        Telethon's `log_out()` deletes the on-disk session itself on
        success; we still drop our client handle so the next call rebuilds
        a fresh, unauthenticated one against whatever session file remains.
        """
        async with self._lock:
            if self._client is not None:
                try:
                    await self._client.log_out()
                except RPCError as exc:
                    logger.warning("telegram.logout_failed error=%s", type(exc).__name__)
                finally:
                    await self._client.disconnect()
                    self._client = None
            self._phone = None

    async def close(self) -> None:
        """Disconnect cleanly on process shutdown (called from lifespan)."""
        if self._client is not None and self._client.is_connected():
            await self._client.disconnect()

    async def _get_client(self) -> TelegramClient:
        """Lazily construct + connect the one owned client."""
        if self._client is None:
            api_id, api_hash = self._require_credentials()
            proxy = _parse_proxy(self._settings.telegram_proxy)
            if proxy is not None:
                # Log host:port only — never the username/password (NFR-2).
                logger.info("telegram.proxy_enabled addr=%s:%s", proxy["addr"], proxy["port"])
            self._session_path.parent.mkdir(parents=True, exist_ok=True)
            self._client = TelegramClient(
                str(self._session_path),
                api_id,
                api_hash,
                proxy=proxy,
                flood_sleep_threshold=_FLOOD_SLEEP_THRESHOLD,
            )
            # T17 live-forward: register the broad new-message dispatch
            # once, tied to this one client instance's lifetime (never
            # re-registered on a later reconnect — `self._client` above is
            # only ever (re)built once per process, this `if` branch only
            # runs the first time).
            self._client.add_event_handler(self._on_new_message, events.NewMessage())
        if not self._client.is_connected():
            await self._client.connect()
            self._secure_session_file()
        return self._client

    def _require_credentials(self) -> tuple[int, str]:
        api_id = self._settings.telegram_api_id
        api_hash = self._settings.telegram_api_hash
        if not api_id or not api_hash:
            raise RuntimeError(
                "TELEGRAM_API_ID and TELEGRAM_API_HASH must be set (ARCH §8) "
                "before the Telegram client can connect"
            )
        return int(api_id), api_hash

    def _secure_session_file(self) -> None:
        """Best-effort chmod 600 on the session file (NFR-2). Never crashes."""
        try:
            if self._session_path.exists():
                os.chmod(self._session_path, 0o600)
        except OSError:
            logger.warning("telegram.session_chmod_failed path=%s", self._session_path)
