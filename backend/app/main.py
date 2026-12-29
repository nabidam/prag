"""FastAPI application entrypoint.

T0 scope: lifespan-managed idempotent DB init (schema + seed) and a health
check. T1 adds serving the built frontend (ARCHITECTURE.md §9 — one backend
service serves API + static assets, no nginx) with an SPA fallback so
client-side routes (e.g. /channels) resolve on a hard reload. T3 adds the
owned Telegram service, constructed here and held on `app.state` per the
ARCH §2 boundary rule (`api/*` calls it; it never imports Telethon itself).
T4 adds the `/api/auth/*` router plus its typed-exception-to-HTTP handlers
(`api/routes.py` — Starlette only reads exception handlers off this
top-level app, not per-router, hence `register_exception_handlers` is
called here rather than inside `routes.py` alone). T6 adds the
`/api/channels/*` router the same way. T12 adds the owned `Scheduler`
(constructed here, held on `app.state.scheduler`, same pattern as
`app.state.telegram`) plus the `scan_router`/`sub_router` (scan trigger +
status, proxies list, `/sub`, `/api/export`) and an `app.state.
background_tasks` set that `api/routes.py` uses to hold strong references
to fire-and-forget scan tasks kicked by `POST /api/scan`. T15 adds the
in-process `EventHub` (constructed once here, held on `app.state.events`,
same pattern as `app.state.telegram`/`app.state.scheduler`), threads it
into the `Scheduler` so scan progress/results get published, and mounts
the `/ws` broadcast endpoint. T17 adds the two remaining pieces of
unattended operation (an authorized deviation from that task's predicted
file list, see TASKS.md T17): the periodic scan loop is launched here as a
tracked background `asyncio.Task` (strong ref on `app.state`, cancelled
cleanly in this function's `finally`), and the scheduler's live-forward
callback is registered on the telegram service so new Telegram messages
get ingested without a manual scan. T27 threads the same `EventHub` into
`TelegramService` too (another authorized deviation, see TASKS.md T27) —
`events` now has to be constructed before `TelegramService` rather than
before just the `Scheduler`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import db
from app.api.events import EventHub
from app.api.routes import channels_router, register_exception_handlers, scan_router, sub_router
from app.api.routes import router as auth_router
from app.api.ws import router as ws_router
from app.config import get_settings
from app.scheduler.loop import Scheduler
from app.telegram.client import TelegramService

logger = logging.getLogger(__name__)

# repo_root/frontend/dist — built by `npm run build` (FILE_STRUCTURE.md).
FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the DB, construct the Telegram service, and hold both on state.

    Constructing `TelegramService` never touches the network — the Telethon
    client is built and connected lazily on first use (T3), so a missing
    session file or missing TELEGRAM_API_ID/HASH never blocks startup.
    """
    settings = get_settings()
    # App-level logs (scheduler/telegram/engine) were previously invisible:
    # uvicorn configures only its own loggers, and with no root handler
    # `logger.info("scheduler.scan_done ...")` went nowhere. That blind spot
    # is what made a silently stuck scan (see `_HISTORY_TIMEOUT_S` in
    # telegram/client.py) undiagnosable from `docker logs`. INFO, one line
    # per event; a no-op if the host process already configured logging.
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(levelname)s:     %(name)s - %(message)s",
    )
    conn = await asyncio.to_thread(db.open_db, settings.db_path)
    app.state.db = conn
    logger.info("database ready at %s", settings.db_path)
    # One `EventHub` per process (ARCH §2 "own state" for the events row —
    # a single instance, reachable via app state, never a module-level
    # singleton), constructed before `TelegramService`/`Scheduler` so it can
    # be threaded into both below (T27: `TelegramService` now publishes
    # `flood_wait`/`session_expired` itself, ARCH §7).
    events = EventHub()
    app.state.events = events
    telegram_service = TelegramService(settings, events=events)
    app.state.telegram = telegram_service
    # Constructing `Scheduler` never touches the network/DB either (same
    # lazy-construction principle as `TelegramService` above) — it just
    # holds the references it needs until `run_scan()` is actually called.
    # T19: `settings.geolite_db` is always a `Path` (env-tier default, ARCH
    # §8) even before the real mmdb is bundled (T28) — `geo/lookup.py`
    # degrades a missing file to a geo-miss on its own, so this wiring is
    # correct today and needs no change once the real db lands.
    scheduler = Scheduler(
        telegram_service,
        conn,
        xray_bin=settings.xray_bin,
        events=events,
        geolite_db=settings.geolite_db,
    )
    app.state.scheduler = scheduler
    # Strong-reference holder for `POST /api/scan`'s fire-and-forget
    # background task (`api/routes.py::_fire_and_forget`) — otherwise
    # asyncio may garbage-collect an in-flight task with no other referent.
    background_tasks: set[asyncio.Task[Any]] = set()
    app.state.background_tasks = background_tasks
    # T17: start the unattended periodic loop as its own tracked background
    # task (same strong-reference-holder reasoning as `background_tasks`
    # above — held on `app.state` for the lifespan's own lifetime, not
    # discarded into `background_tasks` since it's never meant to finish on
    # its own). Register the scheduler's live-forward callback with the
    # telegram service (ARCH §2: `telegram/client.py` never imports
    # `scheduler`, so this is the one place that wires them together).
    periodic_task = asyncio.create_task(scheduler.run_periodic())
    app.state.periodic_task = periodic_task
    telegram_service.set_new_message_handler(scheduler.handle_new_message)
    try:
        yield
    finally:
        periodic_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await periodic_task
        await telegram_service.close()
        await asyncio.to_thread(conn.close)


app = FastAPI(title="Proxy Pool Dashboard", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(channels_router)
app.include_router(scan_router)
app.include_router(sub_router)
app.include_router(ws_router)
register_exception_handlers(app)


@app.get("/api/health")
async def health() -> dict[str, bool]:
    """Liveness check — always ok once the process is serving requests."""
    return {"ok": True}


# Static assets + SPA fallback are only wired up when a build exists — a
# clean checkout without `npm run build` still runs the API (e.g. backend
# pytest suite) without a StaticFiles directory-not-found error.
if FRONTEND_DIST.is_dir():
    app.mount(
        "/assets",
        StaticFiles(directory=FRONTEND_DIST / "assets"),
        name="frontend-assets",
    )

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        """Serve the SPA shell for any browser route.

        Unknown */api* or */ws* paths stay real 404s (JSON) — those are the
        API's own error surface, never rewritten. Every other unmatched
        path (client-side router state like /channels, /nope) gets
        index.html so React Router can resolve it (ARCH §9 static-serve
        decision).
        """
        if (
            full_path == "api"
            or full_path.startswith("api/")
            or full_path == "ws"
            or full_path.startswith("ws/")
        ):
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(FRONTEND_DIST / "index.html")
else:
    logger.warning(
        "frontend/dist not found at %s — run `npm run build`; API-only mode", FRONTEND_DIST
    )


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.bind_host, port=settings.port)
