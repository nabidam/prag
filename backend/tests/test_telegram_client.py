"""CONVENTIONS: the Telegram client has no test file at v1 — real login is
covered by DEMO GATE 1, not automated tests. The documented exceptions are
the pure FloodWait -> typed-error mapping (login flow) and, as of T27, the
`iter_history` resilience behavior (ARCH §7): both are faked at the
Telethon call seam (no network), cheap and deterministic to lock down here.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from telethon.errors import AuthKeyError, AuthKeyUnregisteredError, FloodWaitError

import app.telegram.client as client_module
from app.config import Settings
from app.telegram.client import (
    FloodWait,
    HistoryTimeout,
    SessionExpired,
    TelegramService,
    TelegramUnreachable,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        bind_host="127.0.0.1",
        port=8000,
        db_path=tmp_path / "app.db",
        session_path=tmp_path / "secrets" / "session.session",
        xray_bin=tmp_path / "xray-core",
        geolite_db=tmp_path / "geo.mmdb",
        telegram_api_id="123456",
        telegram_api_hash="deadbeef",
        telegram_proxy=None,
    )


class _FakeClientFloodWait:
    """Stands in for the Telethon client at the `_get_client()` seam."""

    async def send_code_request(self, phone: str) -> None:
        raise FloodWaitError(request=None, capture=5)


async def test_send_code_maps_flood_wait_to_typed_error(tmp_path: Path) -> None:
    service = TelegramService(_settings(tmp_path))

    async def _fake_get_client() -> _FakeClientFloodWait:
        return _FakeClientFloodWait()

    service._get_client = _fake_get_client  # type: ignore[method-assign]

    with pytest.raises(FloodWait) as exc_info:
        await service.send_code("+15551234567")

    assert exc_info.value.retry_after == 5


# --- T27: iter_history resilience (ARCH §7, FR-6/EC-4, EC-5) ----------------


class _FakeEvents:
    """Duck-typed stand-in for `EventHub` — just records `publish()` calls."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        self.published.append((event_type, dict(payload)))


class _FakeMessage:
    def __init__(self, text: str, date: datetime | None = None) -> None:
        self.message = text
        # Newest-first reads stop at the `since` watermark by comparing
        # dates, so every fake message needs one. Default is "now", which
        # passes any past watermark the tests use.
        self.date = date or datetime.now(tz=UTC)


class _FakeMessageIter:
    """One `client.iter_messages(...)` call's worth of results — either an
    exception raised on the first `__anext__` (mirrors Telethon raising
    mid-iteration) or a fixed list of message texts yielded then StopAsyncIteration.
    """

    def __init__(self, outcome: Exception | list[str]) -> None:
        self._outcome = outcome
        self._index = 0

    def __aiter__(self) -> _FakeMessageIter:
        return self

    async def __anext__(self) -> _FakeMessage:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        if self._index >= len(self._outcome):
            raise StopAsyncIteration
        text = self._outcome[self._index]
        self._index += 1
        return _FakeMessage(text)


class _FakeHistoryClient:
    """Stands in for the Telethon client at the `_get_client()` seam —
    `iter_messages` returns one queued outcome per call, in order.
    """

    def __init__(self, outcomes: list[Exception | list[str]]) -> None:
        self._outcomes = outcomes
        self.call_count = 0

    def iter_messages(
        self,
        channel_id: int,
        *,
        offset_date: object = None,
        reverse: bool = False,
        limit: int,
    ) -> _FakeMessageIter:
        outcome = self._outcomes[self.call_count]
        self.call_count += 1
        return _FakeMessageIter(outcome)


def _service_with_history(
    tmp_path: Path, outcomes: list[Exception | list[str]], events: _FakeEvents | None = None
) -> tuple[TelegramService, _FakeHistoryClient]:
    service = TelegramService(_settings(tmp_path), events=events)
    fake_client = _FakeHistoryClient(outcomes)

    async def _fake_get_client() -> _FakeHistoryClient:
        return fake_client

    service._get_client = _fake_get_client  # type: ignore[method-assign]
    return service, fake_client


async def test_iter_history_flood_wait_publishes_event_sleeps_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _FakeEvents()
    service, _ = _service_with_history(
        tmp_path, [FloodWaitError(request=None, capture=5), ["hello world"]], events=events
    )

    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("app.telegram.client.asyncio.sleep", _fake_sleep)

    result = await service.iter_history(1001, since=None)

    assert result == ["hello world"]
    assert sleeps == [5]
    assert events.published == [("flood_wait", {"retry_after": 5})]
    # Cleared once the sleep/retry completes — not left stuck "waiting"
    # (ARCH §4 `scan/status.flood_wait_until`).
    assert service.flood_wait_until is None


async def test_iter_history_flood_wait_sets_flood_wait_until_during_the_sleep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _FakeEvents()
    service, _ = _service_with_history(
        tmp_path, [FloodWaitError(request=None, capture=5), []], events=events
    )

    seen_during_sleep: list[int | None] = []

    async def _fake_sleep(seconds: float) -> None:
        seen_during_sleep.append(service.flood_wait_until)

    monkeypatch.setattr("app.telegram.client.asyncio.sleep", _fake_sleep)

    now = int(time.time())
    await service.iter_history(1001, since=None)

    assert len(seen_during_sleep) == 1
    assert seen_during_sleep[0] is not None
    assert now + 5 <= seen_during_sleep[0] <= now + 6
    assert service.flood_wait_until is None


async def test_iter_history_auth_key_error_publishes_session_expired_once(
    tmp_path: Path,
) -> None:
    events = _FakeEvents()
    outcomes: list[Exception | list[str]] = [
        AuthKeyError(request=None, message="AUTH_KEY_INVALID"),
        AuthKeyUnregisteredError(request=None),
    ]
    service, _ = _service_with_history(tmp_path, outcomes, events=events)

    with pytest.raises(SessionExpired):
        await service.iter_history(1001, since=None)
    with pytest.raises(SessionExpired):
        await service.iter_history(1002, since=None)

    # Debounced: only the FIRST invalid-session episode publishes — a
    # second channel hitting the same broken session in the same episode
    # must not spam a second `session_expired` frame.
    assert events.published == [("session_expired", {})]


async def test_iter_history_session_expired_republishes_after_a_fresh_login(
    tmp_path: Path,
) -> None:
    events = _FakeEvents()
    service, _ = _service_with_history(
        tmp_path,
        [AuthKeyError(request=None, message="AUTH_KEY_INVALID")],
        events=events,
    )

    with pytest.raises(SessionExpired):
        await service.iter_history(1001, since=None)
    assert events.published == [("session_expired", {})]

    # A completed login resets the debounce flag (T27) — simulate that
    # directly rather than driving the full send_code/verify_code flow,
    # which needs its own Telethon-shaped fake unrelated to this seam.
    service._session_expired_notified = False

    fake_client = _FakeHistoryClient([AuthKeyError(request=None, message="AUTH_KEY_INVALID")])

    async def _fake_get_client_2() -> _FakeHistoryClient:
        return fake_client

    service._get_client = _fake_get_client_2  # type: ignore[method-assign]

    with pytest.raises(SessionExpired):
        await service.iter_history(1002, since=None)

    assert events.published == [("session_expired", {}), ("session_expired", {})]


# --- bounded connect (ARCH §7: a dead proxy must never hang a request) ------


class _FakeClientHangingConnect:
    """A client whose `connect()` never finishes — the dead-proxy shape.

    Reproduces what actually happened in production: Telethon's own retry
    loop walked 5 attempts against a timed-out SOCKS proxy (~150s) while
    `GET /api/auth/status` held the SPA on "Loading…".
    """

    def __init__(self) -> None:
        self.disconnected = False

    def is_connected(self) -> bool:
        return False

    async def connect(self) -> None:
        await asyncio.sleep(3600)

    async def disconnect(self) -> None:
        self.disconnected = True


async def test_get_client_bounds_a_hanging_connect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = TelegramService(_settings(tmp_path))
    service._session_path.parent.mkdir(parents=True, exist_ok=True)
    # Shrink the bound so the test stays instant; the real value is 15s.
    monkeypatch.setattr(client_module, "_CONNECT_TIMEOUT_S", 0.05)
    fake = _FakeClientHangingConnect()
    service._client = fake  # type: ignore[assignment]

    with pytest.raises(TelegramUnreachable):
        await service._get_client()

    # The half-built client is dropped (a fresh instance next call) and
    # disconnected rather than left with a live background reconnect task.
    assert fake.disconnected is True
    assert service._client is None


async def test_is_authenticated_returns_false_when_telegram_unreachable(
    tmp_path: Path,
) -> None:
    service = TelegramService(_settings(tmp_path))
    service._session_path.parent.mkdir(parents=True, exist_ok=True)
    service._session_path.write_bytes(b"")  # a session file exists on disk

    async def _fake_get_client() -> Any:
        raise TelegramUnreachable()

    service._get_client = _fake_get_client  # type: ignore[method-assign]

    # `GET /api/auth/status` has no error case (ARCH §4): an unreachable
    # Telegram reads as "not authenticated" so the guard renders S4.
    assert await service.is_authenticated() is False


# --- bounded history read (a stalled scan must not wedge the scan lock) ------


class _FakeClientStalledHistory:
    """A client whose `iter_messages` never yields — the stalled-socket shape.

    Without `_HISTORY_TIMEOUT_S` this held the scheduler's single-scan lock
    indefinitely, so every later `POST /api/scan` answered `202 queued` and
    the UI showed a scan that never finished.
    """

    def __init__(self) -> None:
        self.disconnected = False

    def is_connected(self) -> bool:
        return True

    def iter_messages(self, *args: Any, **kwargs: Any) -> Any:
        class _StalledIter:
            def __aiter__(self) -> _StalledIter:
                return self

            async def __anext__(self) -> Any:
                await asyncio.sleep(3600)

        return _StalledIter()

    async def disconnect(self) -> None:
        self.disconnected = True


async def test_iter_history_times_out_and_drops_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = TelegramService(_settings(tmp_path))
    fake = _FakeClientStalledHistory()

    async def _fake_get_client() -> _FakeClientStalledHistory:
        return fake

    service._get_client = _fake_get_client  # type: ignore[method-assign]
    monkeypatch.setattr(client_module, "_HISTORY_TIMEOUT_S", 0.05)

    with pytest.raises(HistoryTimeout) as exc_info:
        await service.iter_history(1234, None)

    assert exc_info.value.channel_id == 1234
    # The stalled socket is dropped so the next read reconnects fresh.
    assert fake.disconnected is True
    # And the single-scan lock is released, not held forever.
    assert service._lock.locked() is False


# --- read direction: newest-first for catch-up, forward for backfill --------


class _DatedHistoryClient:
    """`iter_messages` that yields (text, unix-ts) pairs in the order given
    and records the kwargs it was called with, so the read DIRECTION can be
    asserted — the bug this locks down was a direction mix-up, not a count.
    """

    def __init__(self, messages: list[tuple[str, int]]) -> None:
        self._messages = messages
        self._index = 0
        self.kwargs: dict[str, Any] = {}

    def iter_messages(self, channel_id: int, **kwargs: Any) -> _DatedHistoryClient:
        self.kwargs = kwargs
        self._index = 0
        return self

    def __aiter__(self) -> _DatedHistoryClient:
        return self

    async def __anext__(self) -> _FakeMessage:
        if self._index >= len(self._messages):
            raise StopAsyncIteration
        text, ts = self._messages[self._index]
        self._index += 1
        return _FakeMessage(text, datetime.fromtimestamp(ts, tz=UTC))


def _service_with_dated_history(
    tmp_path: Path, messages: list[tuple[str, int]]
) -> tuple[TelegramService, _DatedHistoryClient]:
    service = TelegramService(_settings(tmp_path))
    fake_client = _DatedHistoryClient(messages)

    async def _fake_get_client() -> _DatedHistoryClient:
        return fake_client

    service._get_client = _fake_get_client  # type: ignore[method-assign]
    return service, fake_client


async def test_iter_history_reads_newest_first_and_stops_at_the_watermark(
    tmp_path: Path,
) -> None:
    # Newest → oldest, as Telethon returns them. Everything at or below the
    # watermark is already read, so the walk stops there instead of paging
    # further back in time.
    since = 2_000
    service, fake = _service_with_dated_history(
        tmp_path,
        [
            ("newest config", 3_000),
            ("also new", 2_500),
            ("at the watermark", 2_000),
            ("already read", 1_000),
        ],
    )

    texts = await service.iter_history(1001, since)

    assert texts == ["newest config", "also new"]
    # One page, newest-first: no `offset_date`/`reverse`, and the limit
    # stays inside a single Telethon page so a lossy tunnel cannot stall a
    # multi-request chain (see `_HISTORY_LIMIT`).
    assert fake.kwargs.get("reverse") is None
    assert fake.kwargs.get("offset_date") is None
    assert fake.kwargs["limit"] == client_module._HISTORY_LIMIT
    assert client_module._HISTORY_LIMIT <= 100


async def test_iter_history_without_a_watermark_takes_the_whole_page(
    tmp_path: Path,
) -> None:
    service, _fake = _service_with_dated_history(
        tmp_path, [("a", 3_000), ("b", 2_500), ("c", 1_000)]
    )

    texts = await service.iter_history(1001, None)

    assert texts == ["a", "b", "c"]


async def test_iter_history_oldest_first_walks_forward_from_the_window_start(
    tmp_path: Path,
) -> None:
    # The backfill direction (`POST /api/backfill`): start right after the
    # window start and read towards the present, which is the deep history
    # a catch-up scan deliberately never reaches.
    since = 1_500
    service, fake = _service_with_dated_history(tmp_path, [("deep old config", 1_600)])

    texts = await service.iter_history(1001, since, oldest_first=True)

    assert texts == ["deep old config"]
    assert fake.kwargs["reverse"] is True
    assert fake.kwargs["offset_date"] == datetime.fromtimestamp(since, tz=UTC)
