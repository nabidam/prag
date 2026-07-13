"""In-process pub/sub hub (ARCHITECTURE.md §2 `api/events.py` row: "asyncio.
Queue fan-out that scheduler/engine publish to and ws.py subscribes to";
§6 "events.py decouples producers (scheduler/engine) from the WS consumer").

T15 scope: a single `EventHub` class. Producers (the scheduler, later the
engine) call `publish()`; `api/ws.py` calls `subscribe()` once per WS
connection. There is exactly one `EventHub` instance per process, built in
`main.py`'s lifespan and held on `app.state.events` (never a module-level
singleton — ARCH §2 "own state" for this row means one instance, reachable
via app state, not a global).

Broadcast is best-effort (ARCH §9 "one WS, server-push only" implies no
delivery guarantee beyond best-effort fan-out): `publish()` never blocks
and never raises, whether there are zero subscribers, a full subscriber
queue, or a subscriber that's about to disconnect. A slow/stalled
subscriber only ever loses its own events (dropped, logged) — it can never
stall a publisher (the scheduler's scan loop) or affect other subscribers.

T27 adds a second publisher — `telegram/client.py` — for the
`session_expired`/`flood_wait` event types (ARCH §7). `event_type` is a
plain `str` here, not a `Literal`, so this hub needed no change to accept
them: any producer can publish any type, and `api/ws.py` forwards it
type-agnostically either way.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)

# Bounded so a stalled subscriber's queue can't grow without limit (memory
# safety) — full queues drop the newest event for that subscriber rather
# than block the publisher (best-effort delivery, not at-least-once).
_SUBSCRIBER_QUEUE_MAXSIZE = 64


class EventHub:
    """Fan-out hub: one `asyncio.Queue` per subscriber, `publish()` copies
    each event onto every currently-registered queue.
    """

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """Register a fresh per-subscriber queue for the lifetime of the
        `async with` block; always unregistered on exit (normal return,
        exception, or cancellation — the `finally` covers all three), so a
        disconnected/crashed WS client can never leak a queue registration
        that would otherwise keep receiving (and dropping) events forever.
        """
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_MAXSIZE)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    def publish(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Broadcast `{type: event_type, payload}` to every current
        subscriber, best-effort. Fire-and-forget: synchronous, never
        awaits, never raises. Zero subscribers is a normal, silent no-op
        (a scan with no connected WS clients must still complete — T15
        AC-2). A full subscriber queue drops this event for that one
        subscriber only (logged at warning, not an error — the other
        subscribers and the publisher are unaffected).
        """
        if not self._subscribers:
            return
        event: dict[str, Any] = {"type": event_type, "payload": dict(payload)}
        # Snapshot with list(): subscribe()/unsubscribe() mutate
        # `self._subscribers` from other coroutines (e.g. a client
        # disconnecting concurrently) — iterating a live set while it's
        # mutated would raise `RuntimeError: Set changed size during
        # iteration`.
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning("events.subscriber_queue_full dropping event type=%s", event_type)
