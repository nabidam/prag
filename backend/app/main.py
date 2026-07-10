"""FastAPI application entrypoint.

T0 scope only: lifespan-managed idempotent DB init (schema + seed) and a
health check. No routes, Telegram, or static mount beyond that.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import db
from app.config import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the DB and run idempotent schema/seed init before serving."""
    settings = get_settings()
    conn = await asyncio.to_thread(db.open_db, settings.db_path)
    app.state.db = conn
    logger.info("database ready at %s", settings.db_path)
    try:
        yield
    finally:
        await asyncio.to_thread(conn.close)


app = FastAPI(title="Proxy Pool Dashboard", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, bool]:
    """Liveness check — always ok once the process is serving requests."""
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.bind_host, port=settings.port)
