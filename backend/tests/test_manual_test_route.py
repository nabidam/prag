"""Drives `POST /api/proxies/test` (003-manual-proxy-test Task 3) headlessly.

`app.state.scheduler` is swapped for a duck-typed spy/fake right after the
lifespan constructs the real `Scheduler` — same "rebuild the owned service
off app state" pattern `test_scan_routes.py` uses for `app.state.telegram`,
except here the fake stands in for `Scheduler` itself so the route's
`is_scanning` snapshot and `run_manual_test(proxy_ids, mode)` invocation can
be asserted directly, without spinning up the real engine/xray.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Literal

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.pool import repo


class FakeScheduler:
    """Spy standing in for `Scheduler` on app state: records every
    `run_manual_test` call (ids + mode) and lets a test toggle `is_scanning`
    to drive the started-vs-queued branch, without touching the real lock,
    engine, or DB write path.
    """

    def __init__(self) -> None:
        self.is_scanning = False
        self.calls: list[tuple[list[int], str]] = []

    async def run_manual_test(
        self, proxy_ids: Sequence[int], mode: Literal["latency", "speed"]
    ) -> None:
        self.calls.append((list(proxy_ids), mode))


@pytest.fixture
def fake_scheduler() -> FakeScheduler:
    return FakeScheduler()


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_scheduler: FakeScheduler
) -> Iterator[TestClient]:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "manual_test.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            state = test_client.app.state  # type: ignore[union-attr]
            state.scheduler = fake_scheduler
            yield test_client
    finally:
        get_settings.cache_clear()


def _seed_proxy(
    client: TestClient,
    *,
    identity: str,
    raw_uri: str = "vless://a#A",
    latency_ms: int = 10,
) -> int:
    conn = client.app.state.db  # type: ignore[union-attr]
    now = int(time.time())
    repo.upsert_working_proxies(
        conn,
        [
            repo.ProxyUpsert(
                identity=identity,
                raw_uri=raw_uri,
                protocol="vless",
                address="host.example.com",
                port=443,
                remark="A Node",
                transport="ws",
                security="tls",
                latency_ms=latency_ms,
                first_channel=None,
                first_seen=now,
                last_tested=now,
                country_code=None,
            )
        ],
    )
    row = conn.execute("SELECT id FROM proxies WHERE identity = ?", (identity,)).fetchone()
    return int(row["id"])


# --- POST /api/proxies/test --------------------------------------------------


def test_post_proxies_test_returns_202_started_and_invokes_run_manual_test(
    client: TestClient, fake_scheduler: FakeScheduler
) -> None:
    id1 = _seed_proxy(client, identity="id-1")
    id2 = _seed_proxy(client, identity="id-2")

    response = client.post("/api/proxies/test", json={"proxy_ids": [id1, id2], "mode": "latency"})

    assert response.status_code == 202
    assert response.json() == {"status": "started"}

    # run_manual_test is scheduled as a fire-and-forget background task —
    # give the event loop a beat to run it before asserting the spy saw it.
    for _ in range(200):
        if fake_scheduler.calls:
            break
        time.sleep(0.01)
    assert fake_scheduler.calls == [([id1, id2], "latency")]


def test_post_proxies_test_unknown_id_returns_404_and_never_invokes_run_manual_test(
    client: TestClient, fake_scheduler: FakeScheduler
) -> None:
    id1 = _seed_proxy(client, identity="id-1")

    response = client.post(
        "/api/proxies/test", json={"proxy_ids": [id1, 999999], "mode": "latency"}
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"

    # No partial test — give the loop a beat to prove nothing was fired.
    time.sleep(0.05)
    assert fake_scheduler.calls == []


def test_post_proxies_test_invalid_mode_returns_400(
    client: TestClient, fake_scheduler: FakeScheduler
) -> None:
    id1 = _seed_proxy(client, identity="id-1")

    response = client.post("/api/proxies/test", json={"proxy_ids": [id1], "mode": "sideways"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_mode"
    assert fake_scheduler.calls == []


def test_post_proxies_test_while_scanning_returns_202_queued(
    client: TestClient, fake_scheduler: FakeScheduler
) -> None:
    id1 = _seed_proxy(client, identity="id-1")
    fake_scheduler.is_scanning = True

    response = client.post("/api/proxies/test", json={"proxy_ids": [id1], "mode": "speed"})

    assert response.status_code == 202
    assert response.json() == {"status": "queued"}

    for _ in range(200):
        if fake_scheduler.calls:
            break
        time.sleep(0.01)
    assert fake_scheduler.calls == [([id1], "speed")]
