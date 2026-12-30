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
way).

T27 adds `flood_wait`/`session_expired` WS events (ARCH §7: "Telegram
errors are caught in `telegram/client.py` and mapped ... publish
`flood_wait`/`session_expired`"). This module takes an optional `EventHub`
(same `events: EventHub | None = None` shape `scheduler/loop.py` already
uses) and publishes directly — ARCH §6's dependency diagram only draws
`scheduler/loop.py`/`api/routes.py` as publishers, but §7's prose assigns
this responsibility to this module by name, and it's the only module that
ever sees the raw Telethon errors, so publishing anywhere else would mean
re-throwing typed exceptions across a module boundary just to publish
them one frame later (the same "the diagram doesn't spell out every edge"
reasoning `scheduler/loop.py`'s own module docstring already gives for its
`api/events.py` import). Only `iter_history` (T11, the scheduler's
catch-up/backfill read — never awaited from a synchronous HTTP handler)
gets the new resilience behavior: a `FloodWaitError` there publishes
`flood_wait` + sleeps + retries automatically (FR-6/EC-4 "scan resumes
automatically"), and an invalid session (`AuthKeyError`/
`AuthKeyUnregisteredError`) publishes `session_expired` once per episode
then raises `SessionExpired` so the scheduler's existing per-channel
try/except (ARCH §7) skips this round. `list_dialogs` deliberately keeps
its original raise-`FloodWait` behavior unchanged: it backs `POST
/api/channels/refresh`'s documented `429 flood_wait` response (ARCH §4) —
a synchronous request that must 429 promptly, not silently block on a
sleep.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable, Mapping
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

from app.api.events import EventHub
from app.config import Settings

logger = logging.getLogger(__name__)

# Telethon's `flood_sleep_threshold` (default 60s) silently `asyncio.sleep`s
# through short FloodWaits inside the library call instead of raising. ARCH
# §7 wants FloodWait to surface as a typed error every time (so callers can
# publish the `flood_wait` event / return 429 rather than the event loop
# quietly blocking for up to a minute inside a single await) — set it to 0
# so every FloodWaitError is always raised to us.
_FLOOD_SLEEP_THRESHOLD = 0

# Hard cap on one `TelegramClient.connect()` attempt. Telethon's own retry
# loop (`connection_retries`, default 5) walks 5 attempts with backoff before
# it gives up — against a dead proxy that measured ~150s of wall time inside a
# single HTTP request. `_get_client()` bounds the whole thing with
# `asyncio.wait_for`, so `GET /api/auth/status` and the login steps answer
# (or fail as `TelegramUnreachable`) in seconds instead of minutes. Kept well
# above a healthy handshake (a few hundred ms) and below any browser/client
# timeout.
_CONNECT_TIMEOUT_S = 15.0

# Hard cap on ONE `iter_history` read (one channel, one call). A silent
# MTProto stall — connection established through the proxy but the server
# never answers, or the proxy freezing mid-stream — leaves `iter_messages`
# awaiting forever. That read holds the scheduler's single-scan lock, so
# every later `POST /api/scan` answers `202 queued` and the UI shows a scan
# that never ends (observed in production: stuck ~28 min on one channel,
# `tested=0 total=0`, no DB writes for weeks). Timing out frees the lock,
# the scheduler's per-channel `except Exception: continue` skips that channel
# and the cycle continues.
_HISTORY_TIMEOUT_S = 60.0

# Safety valve on the manual-scan catch-up read (T11): a full user-chosen
# backfill window is T26 scope, not this — this cap just keeps a
# pathologically chatty/never-scanned channel from reading unbounded
# history into memory in one `run_scan()` call.
#
# Sized to Telethon's own page size (`_MAX_CHUNK_SIZE` = 100) on purpose:
# one 100-message `GetHistory` is ONE round-trip, measured at 0.6 s through
# the deployment's proxy. 500 made every read a 5-request chain, and on a
# tunnel that drops mid-stream the SECOND request never answers — measured
# on a real channel: `limit=100` returned 100 messages in 0.6 s, `limit=500`
# hung until it was killed at 180 s (the 60 s `_HISTORY_TIMEOUT_S` would
# have fired). That chain is why almost every channel with a backlog paid
# the full timeout, and why a 494-channel scan took hours.
_HISTORY_LIMIT = 100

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


# Domain exceptions are deliberately NOT frozen dataclasses: Starlette clears
# `exc.__traceback__` on an exception it has handled, and a frozen dataclass
# forbids that attribute write — the handler itself would then raise
# `FrozenInstanceError` and the request would 500 instead of returning the
# mapped status (Starlette >=1.x does this reset, so this is not cosmetic).
@dataclass
class FloodWait(Exception):
    """Telegram rate-limited us; caller should surface `retry_after` (ARCH §7)."""

    retry_after: int

    def __str__(self) -> str:
        return f"flood wait: retry after {self.retry_after}s"


@dataclass
class SessionExpired(Exception):
    """The persisted session is no longer valid (ARCH §7, used from T27)."""

    def __str__(self) -> str:
        return "telegram session expired"


@dataclass
class HistoryTimeout(Exception):
    """One `iter_history` read got no complete answer within
    `_HISTORY_TIMEOUT_S` (stalled MTProto/proxy) — see that constant.

    Raised after the stalled connection is dropped, so the next read starts
    from a fresh one. The scheduler already treats any exception from a
    channel read as "skip this channel this round" (ARCH §7), so this frees
    the single-scan lock instead of wedging every later scan as `queued`.
    """

    channel_id: int

    def __str__(self) -> str:
        return f"telegram history read timed out (channel {self.channel_id})"


@dataclass
class TelegramUnreachable(Exception):
    """The MTProto connection could not be established at all — proxy down,
    Telegram blocked, or no route out (ARCH §7 typed errors: never let a
    wedged `connect()` become a hung HTTP request).

    Surfaced by `_get_client()` when the bounded connect attempt fails.
    """

    def __str__(self) -> str:
        return "telegram unreachable"


@dataclass
class InvalidPhone(Exception):
    """`send_code` was called with a phone number Telegram rejects (EC-1)."""

    def __str__(self) -> str:
        return "invalid phone number"


@dataclass
class InvalidCode(Exception):
    """`verify_code` was called with a wrong code (EC-2)."""

    def __str__(self) -> str:
        return "invalid code"


@dataclass
class CodeExpired(Exception):
    """The login code expired before `verify_code` was called."""

    def __str__(self) -> str:
        return "code expired"


@dataclass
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

    def __init__(self, settings: Settings, *, events: EventHub | None = None) -> None:
        self._settings = settings
        self._session_path: Path = settings.session_path
        self._client: TelegramClient | None = None
        self._lock = asyncio.Lock()
        # In-memory only: the phone mid-login, and the phone of the account
        # that completed login this process lifetime. Kept across a mid-
        # session `session_expired` episode (only `logout()` clears it) so
        # `status()` can surface it for the S4 Re-login prefill (T27, F5) —
        # a full process restart still loses it, an accepted gap since
        # there's no durable phone storage in ARCH §3's schema.
        self._phone: str | None = None
        # T17 live-forward: set by `set_new_message_handler`, invoked by
        # `_on_new_message` once a client is connected. `None` until
        # `main.py`'s lifespan registers the scheduler's callback.
        self._new_message_handler: NewMessageCallback | None = None
        # T27: optional so every pre-T27 `TelegramService(...)` call site
        # keeps compiling unchanged (same `events: EventHub | None = None`
        # pattern `scheduler/loop.py` already uses) — `None` makes every
        # `_publish` call below a no-op.
        self._events = events
        # T27: absolute unix-seconds timestamp a `FloodWaitError` hit inside
        # `iter_history` is expected to clear, or `None` when not currently
        # waiting — read by `GET /api/scan/status` (ARCH §4) so a freshly
        # (re)connected client can reconstruct the countdown without having
        # caught the transient `flood_wait` WS event (EC-4).
        self._flood_wait_until: int | None = None
        # T27: true once `session_expired` has been published for the
        # CURRENT invalid-session episode — debounces re-publishing it on
        # every subsequent `iter_history` call (e.g. once per enabled
        # channel per scan cycle) until a fresh login resets it.
        self._session_expired_notified = False

    @property
    def flood_wait_until(self) -> int | None:
        """Absolute unix-seconds deadline of an in-progress `iter_history`
        FloodWait sleep, or `None` (T27, ARCH §4 `scan/status.flood_wait_until`).
        """
        return self._flood_wait_until

    def _publish(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Best-effort publish to the event hub (T27), mirroring
        `scheduler/loop.py::Scheduler._publish` — `EventHub.publish` itself
        already never blocks/raises, this is just this module's own safety
        net so a bug in a payload here can never break a Telegram call.
        """
        if self._events is None:
            return
        try:
            self._events.publish(event_type, payload)
        except Exception:
            logger.exception("telegram.publish_failed type=%s", event_type)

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
            # T27: a completed login ends any prior invalid-session episode
            # — the next `iter_history` AuthKeyError (a fresh episode) gets
            # its own `session_expired` publish.
            self._session_expired_notified = False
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
            self._session_expired_notified = False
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
        try:
            client = await self._get_client()
        except TelegramUnreachable:
            # GET /api/auth/status (ARCH §4) has no error case: an unreachable
            # Telegram reads as "not authenticated" so the guard lands on S4
            # (where the login call itself answers `503 telegram_unreachable`
            # with a real message) instead of leaving the app on "Loading…".
            logger.warning("telegram.status_unreachable")
            return False
        try:
            return bool(await client.is_user_authorized())
        except (AuthKeyError, AuthKeyUnregisteredError):
            # GET /api/auth/status (ARCH §4) has no error case — an invalid
            # session reads as "not authenticated", not a thrown error.
            logger.warning("telegram.session_invalid")
            return False

    async def status(self) -> AuthStatus:
        """Backs `GET /api/auth/status` (ARCH §4). `phone` is surfaced even
        while unauthenticated (T27, F5 Re-login prefill): once a login has
        completed this process's lifetime, `self._phone` stays set through
        a mid-session `session_expired` episode (only `logout()` clears
        it), so a fresh, never-logged-in-this-process boot still reports
        no phone (`self._phone` is `None` until a login ever succeeds).
        """
        authenticated = await self.is_authenticated()
        return AuthStatus(authenticated=authenticated, phone=self._phone)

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

    async def iter_history(
        self, channel_id: int, since: int | None, *, oldest_first: bool = False
    ) -> list[str]:
        """Read the NEWEST text messages in `channel_id` that are newer than
        `since` (unix seconds, exclusive; `None` takes the newest page
        regardless of age) — the manual-scan catch-up read (T11
        `scheduler/loop.py`, ARCH §2 "read history since
        `channels.last_scanned`"). Non-text messages (media-only, service
        messages) are skipped: only `Message.message` is returned, so the
        parser (a pure function over text) never has to know about Telethon
        message types.

        Newest-first is the whole point: this used to read `reverse=True`
        with `offset_date=since`, which returns the OLDEST messages in the
        window — verified against a live channel, a Dec-7 marker returned
        messages dated Dec 7-8 while the channel's newest post was Dec 28.
        The scanner then advanced the watermark to `now`, so every cycle
        re-tested month-old, long-dead configs and permanently skipped the
        fresh ones (16.8k dead / 11 working in the pool at the time).
        Reading newest-first (a) tests what the channel is posting NOW and
        (b) makes the caller's `last_scanned = now` stamp honest, because
        "nothing newer than now exists" is true regardless of where the
        page stopped.

        Bounded by `_HISTORY_LIMIT` (one Telethon page, one round-trip —
        see that constant) and, in TIME, by `_HISTORY_TIMEOUT_S`: a stalled
        socket raises `HistoryTimeout` (connection dropped) instead of
        holding the single-scan lock forever.

        `oldest_first=True` flips to the other direction — the 100 messages
        immediately AFTER `since`, oldest first — which is what
        `POST /api/backfill` needs (T26: walk FORWARD from the start of a
        user-chosen window, so the deep history it is meant to surface is
        what comes back, not the newest page a catch-up scan already has).
        Direction is explicit because the two are different questions, not
        two spellings of one: "what is this channel saying right now" vs
        "what did it say from this point forward".

        Serialized under the same lock as every other Telethon call (ARCH
        §1/§2 "Telegram serial").

        T27 (ARCH §7, FR-6/EC-4, EC-5): this is the one Telegram call
        exclusively used from the background scheduler (never awaited from
        a synchronous HTTP handler — see the module docstring), so it is
        the seam that gets FloodWait auto-resume: publish `flood_wait` +
        sleep the given seconds + retry the same read, rather than raising
        and losing the channel this round. An invalid session
        (`AuthKeyError`/`AuthKeyUnregisteredError`) publishes
        `session_expired` once per episode (debounced via
        `_session_expired_notified`, reset on the next successful login)
        and raises `SessionExpired` — the scheduler's existing per-channel
        `except Exception: continue` (ARCH §7) already skips this round
        without changes there.
        """
        async with self._lock:
            while True:
                client = await self._get_client()
                try:
                    return await asyncio.wait_for(
                        self._read_history(client, channel_id, since, oldest_first),
                        timeout=_HISTORY_TIMEOUT_S,
                    )
                except TimeoutError as exc:
                    # Stalled read (see `_HISTORY_TIMEOUT_S`): drop the
                    # connection so the next channel/reconnect starts from a
                    # fresh socket instead of re-hanging on the dead one.
                    logger.warning(
                        "telegram.iter_history_timeout channel=%s after=%ss",
                        channel_id,
                        _HISTORY_TIMEOUT_S,
                    )
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                    raise HistoryTimeout(channel_id=channel_id) from exc
                except FloodWaitError as exc:
                    self._flood_wait_until = int(time.time()) + exc.seconds
                    self._publish("flood_wait", {"retry_after": exc.seconds})
                    logger.warning(
                        "telegram.iter_history_flood_wait channel=%s retry_after=%s",
                        channel_id,
                        exc.seconds,
                    )
                    await asyncio.sleep(exc.seconds)
                    self._flood_wait_until = None
                except (AuthKeyError, AuthKeyUnregisteredError) as exc:
                    if not self._session_expired_notified:
                        self._session_expired_notified = True
                        self._publish("session_expired", {})
                        logger.warning("telegram.session_expired channel=%s", channel_id)
                    raise SessionExpired() from exc

    async def _read_history(
        self, client: TelegramClient, channel_id: int, since: int | None, oldest_first: bool = False
    ) -> list[str]:
        """The bounded-history read itself, split out so `iter_history` can
        wrap ONE attempt in `asyncio.wait_for` (`_HISTORY_TIMEOUT_S`).

        Newest-first (the default) stops at `since`: messages arrive newest
        → oldest, so once one is at or before the watermark the rest of the
        page is older still and there is nothing left to do this round.
        `since is None` (a never-scanned channel) simply takes the whole
        page.

        `oldest_first` is the backfill's forward walk: start right after
        `since` and read towards the present. Both directions stay inside
        one `_HISTORY_LIMIT` page so neither can spiral into the multi-page
        chain that stalls on a lossy tunnel.
        """
        texts: list[str] = []
        if oldest_first:
            offset_date = datetime.fromtimestamp(since, tz=UTC) if since is not None else None
            async for message in client.iter_messages(
                channel_id, offset_date=offset_date, reverse=True, limit=_HISTORY_LIMIT
            ):
                if message.message:
                    texts.append(message.message)
            return texts

        async for message in client.iter_messages(channel_id, limit=_HISTORY_LIMIT):
            if since is not None and message.date.timestamp() <= since:
                break
            if message.message:
                texts.append(message.message)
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
            try:
                await asyncio.wait_for(self._client.connect(), timeout=_CONNECT_TIMEOUT_S)
            except (TimeoutError, OSError, ConnectionError) as exc:
                # Dead proxy / blocked network: Telethon's own retry loop can
                # burn minutes here (5 attempts against a timed-out proxy
                # measured ~150s), which used to hang every caller — most
                # visibly `GET /api/auth/status`, i.e. the frontend's
                # "Loading…" screen. Bound it, log the failure type only (the
                # URL can carry proxy credentials, NFR-2), drop the half-built
                # client so the next call starts from a clean instance, and
                # raise the typed error the API layer maps to
                # `503 telegram_unreachable`.
                logger.warning("telegram.connect_failed error=%s", type(exc).__name__)
                with contextlib.suppress(Exception):
                    await self._client.disconnect()
                self._client = None
                raise TelegramUnreachable() from exc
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
