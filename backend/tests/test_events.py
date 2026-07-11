"""Drives `app.api.events.EventHub` directly (T15): fan-out to every
current subscriber, and the best-effort tolerance guarantees the WS
endpoint depends on (never blocks/raises on zero subscribers or a
full/removed queue).
"""

from __future__ import annotations

import asyncio

from app.api.events import EventHub


async def test_publish_reaches_all_current_subscribers() -> None:
    hub = EventHub()
    async with hub.subscribe() as queue_a, hub.subscribe() as queue_b:
        hub.publish("status", {"state": "scanning", "tested": 0, "total": 0})

        event_a = await asyncio.wait_for(queue_a.get(), timeout=1)
        event_b = await asyncio.wait_for(queue_b.get(), timeout=1)

    assert event_a == {"type": "status", "payload": {"state": "scanning", "tested": 0, "total": 0}}
    assert event_b == event_a


async def test_publish_with_zero_subscribers_does_not_raise() -> None:
    hub = EventHub()

    # No subscriber registered at all — a scan with zero connected clients
    # must still complete (T15 AC-2). Nothing to assert beyond "did not
    # raise".
    hub.publish("status", {"state": "idle", "tested": 0, "total": 0})


async def test_publish_after_subscriber_unsubscribes_does_not_raise_or_deliver() -> None:
    hub = EventHub()
    async with hub.subscribe() as queue:
        pass  # unsubscribed on context-manager exit

    hub.publish("status", {"state": "idle", "tested": 0, "total": 0})

    assert queue.empty()


async def test_publish_on_full_queue_drops_event_without_raising() -> None:
    hub = EventHub()
    async with hub.subscribe() as queue:
        # Fill the bounded per-subscriber queue well past capacity —
        # publish must drop the newest event for this subscriber rather
        # than block or raise (ARCH §9 best-effort broadcast).
        for i in range(200):
            hub.publish("status", {"tested": i, "total": 200})

        # Draining proves earlier events were delivered (not a silent
        # total failure) even though the queue capped out and later ones
        # were dropped.
        drained = 0
        while not queue.empty():
            queue.get_nowait()
            drained += 1
        assert 0 < drained < 200


async def test_one_full_subscriber_does_not_block_delivery_to_others() -> None:
    hub = EventHub()
    async with hub.subscribe() as slow_queue, hub.subscribe() as fast_queue:
        # Saturate the slow subscriber's queue (never drained) while the
        # fast one is drained as it goes — the slow subscriber filling up
        # must not stall publishes to the fast one.
        for i in range(200):
            hub.publish("status", {"tested": i, "total": 200})
            fast_queue.get_nowait()

        assert slow_queue.full()


async def test_subscribe_unregisters_queue_on_exit() -> None:
    hub = EventHub()

    async with hub.subscribe() as queue:
        hub.publish("status", {"tested": 0, "total": 0})
        assert not queue.empty()

    # After the `async with` block exits, the queue is unregistered — a
    # publish now must not reach it (and, per the zero-subscriber test
    # above, must still not raise).
    hub.publish("status", {"tested": 1, "total": 1})
    assert queue.qsize() == 1  # only the one event published while subscribed
