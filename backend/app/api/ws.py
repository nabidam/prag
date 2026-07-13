"""The single WebSocket endpoint (ARCHITECTURE.md §4 "WebSocket" table,
§2 `api/ws.py` row: "Single WebSocket endpoint; broadcast hub for status +
pool-delta events").

`ws://.../ws` — server -> client push only (ARCH §9 "one WS, server-push
only. No client->server WS messages; all commands go over REST"). On
accept, this subscribes to the `EventHub` held on `app.state.events` (ARCH
§6 "api/ws.py -> api/events.py (subscribe)") and forwards every event it
receives as `{type, payload}` JSON, until the client disconnects or a send
fails. T15 does not read any client->server messages (not doing per the
task spec) — the loop only ever awaits the subscriber queue, never
`websocket.receive_*`.

This endpoint is deliberately type-agnostic: it forwards whatever
`{type, payload}` dict a publisher puts on the queue, so T27's two new
event types (`session_expired`, `flood_wait` — now published from
`telegram/client.py`, ARCH §7) need no change here at all.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.events import EventHub

logger = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Accept the connection, subscribe to the hub, and stream events.

    The hub is fetched off `websocket.app.state.events` (not a module-level
    singleton — `main.py` constructs the one `EventHub` per process in the
    lifespan) so tests can substitute their own hub the same way the other
    routers substitute `app.state.telegram`/`app.state.scheduler`.

    A disconnect (`WebSocketDisconnect`, raised by `send_json`/`receive`
    once the client goes away) or any other send failure is caught here so
    it can never propagate to the server or affect other connected
    clients (T15 AC-2) — the `async with hub.subscribe()` context manager
    guarantees this connection's queue is always unregistered on the way
    out, success or failure.
    """
    hub: EventHub = websocket.app.state.events
    await websocket.accept()
    async with hub.subscribe() as queue:
        try:
            while True:
                event = await queue.get()
                await websocket.send_json(event)
        except WebSocketDisconnect:
            logger.info("ws.client_disconnected")
        except Exception:
            # Any other failure mid-send (e.g. a connection reset that
            # doesn't surface as WebSocketDisconnect) is logged and this
            # connection's loop ends cleanly — never re-raised past this
            # handler (ARCH §7 "never swallow silently": logged here, at
            # the boundary, then contained).
            logger.exception("ws.send_failed")
