"""Drives `/ws` headlessly (T15): a client connected during a scan receives
`status` + `proxy_upsert` frames with the GET-item shape (AC-1);
disconnecting mid-scan doesn't error the server and other clients keep
receiving; a scan with zero connected clients still completes (AC-2).

Mirrors `test_scan_routes.py`'s fake-telegram + rebuilt-scheduler pattern
(same seams faked: `iter_history` and `scheduler_loop.test_configs`, never
touching the network or spawning xray), except the rebuilt `Scheduler` here
is threaded with the SAME `EventHub` the lifespan already put on
`app.state.events` — `/ws` and the scheduler must share one hub, exactly as
`main.py` wires them for real; a test that built a second, disconnected
hub would prove nothing about the actual wiring.

Both HTTP calls and `client.websocket_connect(...)` run through the SAME
shared `anyio` portal/event-loop thread once `TestClient` is used as a
context manager (`with TestClient(app) as test_client`), so interleaving a
synchronous `client.post(...)` with synchronous `ws.receive_json()` calls
is deterministic under asyncio's single-threaded cooperative scheduling —
the same reasoning `test_scan_routes.py` relies on for its own
threading.Event-blocked mid-scan assertions.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.pool import repo
from app.scheduler import loop as scheduler_loop
from app.scheduler.loop import Scheduler
from app.telegram.client import AuthStatus, DialogInfo, LoginStep
from app.testing.engine import TestResult as EngineTestResult

# GET /api/proxies item shape (ARCH §4) — the WS `proxy_upsert` payload
# must match it field-for-field (T15 contract).
_PROXY_ITEM_FIELDS = {
    "id",
    "protocol",
    "address",
    "port",
    "remark",
    "transport",
    "security",
    "status",
    "latency_ms",
    "speed_kbps",
    "country_code",
    "pinned",
    "first_channel_title",
    "last_tested",
    "raw_uri",
}


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService`, same shape as the one in
    `test_scan_routes.py` — only what the scan routes / scheduler touch.
    """

    def __init__(self) -> None:
        self.authenticated = True
        self.history: dict[int, list[str]] = {}
        # T27: `GET /api/scan/status` now reads this straight off the
        # telegram service (see `api/routes.py::scan_status`).
        self.flood_wait_until: int | None = None

    async def status(self) -> AuthStatus:
        return AuthStatus(authenticated=self.authenticated)

    async def is_authenticated(self) -> bool:
        return self.authenticated

    async def iter_history(
        self, channel_id: int, since: int | None, *, oldest_first: bool = False
    ) -> list[str]:
        return self.history.get(channel_id, [])

    async def list_dialogs(self) -> list[DialogInfo]:  # pragma: no cover
        return []

    async def send_code(self, phone: str) -> LoginStep:  # pragma: no cover
        raise NotImplementedError

    async def verify_code(self, code: str) -> LoginStep:  # pragma: no cover
        raise NotImplementedError

    async def verify_password(self, password: str) -> LoginStep:  # pragma: no cover
        raise NotImplementedError

    async def logout(self) -> None:  # pragma: no cover
        self.authenticated = False


@pytest.fixture
def fake_telegram() -> FakeTelegramService:
    return FakeTelegramService()


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_telegram: FakeTelegramService
) -> Iterator[TestClient]:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "ws.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            state = test_client.app.state  # type: ignore[union-attr]
            state.telegram = fake_telegram
            # Rebuild the scheduler around the fake telegram service, but
            # keep it wired to the SAME EventHub the lifespan already
            # constructed and handed to `/ws` (app.state.events) — this is
            # exactly how main.py wires the real Scheduler (ARCH §2).
            state.scheduler = Scheduler(
                fake_telegram, state.db, xray_bin=Path("/fake/xray"), events=state.events
            )
            yield test_client
    finally:
        get_settings.cache_clear()


def _seed_channel(client: TestClient, channel_id: int, title: str) -> None:
    conn = client.app.state.db  # type: ignore[union-attr]
    seed = repo.ChannelSeed(
        id=channel_id, username=None, title=title, type="channel", member_count=1
    )
    repo.upsert_channels(conn, [seed])
    repo.set_channel_enabled(conn, channel_id, True)


def _all_working_fake_test_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_test_configs(
        configs: object,
        *,
        xray_bin: Path,
        test_workers: int,
        connect_timeout_s: float,
        probe_timeout_s: float,
        probe_url: str,
    ) -> list[EngineTestResult]:
        return [
            EngineTestResult(
                identity=cfg.identity, status="working", latency_ms=7, resolved_ip=None
            )
            for cfg in configs  # type: ignore[attr-defined]
        ]

    monkeypatch.setattr(scheduler_loop, "test_configs", fake_test_configs)


def _wait_for_idle(client: TestClient) -> None:
    for _ in range(300):
        if client.get("/api/scan/status").json()["state"] == "idle":
            return
        time.sleep(0.01)
    pytest.fail("scan never returned to idle")


# --- AC-1: status + proxy_upsert frames, GET-item shape ---------------------


def test_ws_client_receives_status_and_proxy_upsert_during_scan(
    client: TestClient,
    fake_telegram: FakeTelegramService,
    monkeypatch: pytest.MonkeyPatch,
    vmess_uri: str,
) -> None:
    _seed_channel(client, 1001, "Channel A")
    fake_telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    with client.websocket_connect("/ws") as ws:
        response = client.post("/api/scan")
        assert response.status_code == 202

        seen_types: list[str] = []
        statuses: list[dict[str, object]] = []
        upsert_payload: dict[str, object] | None = None
        # The scan is tiny (one channel, one config) — a handful of frames
        # is enough to see both a status frame and the proxy_upsert.
        for _ in range(50):
            event = ws.receive_json()
            seen_types.append(event["type"])
            if event["type"] == "status":
                statuses.append(event["payload"])
            elif event["type"] == "proxy_upsert":
                upsert_payload = event["payload"]
                break
        else:
            pytest.fail(f"never saw a proxy_upsert frame; got types: {seen_types}")

    assert "status" in seen_types
    assert statuses, "expected at least one status frame before proxy_upsert"
    for payload in statuses:
        assert set(payload.keys()) == {"state", "channel", "tested", "total", "next_scan_at"}
        assert payload["state"] in {"idle", "scanning", "testing", "revalidating", "backfilling"}
        # T17: next_scan_at is now a real (never-null) future timestamp,
        # seeded the instant the Scheduler is constructed (this fixture's
        # rebuilt Scheduler never has run_periodic() invoked on it, so the
        # value stays fixed at its construction-time estimate throughout
        # this manual scan — still non-null, per the T17 contract).
        assert isinstance(payload["next_scan_at"], int)

    assert upsert_payload is not None
    # GET-item shape, field-for-field (ARCH §4 WS table / T15 contract).
    assert set(upsert_payload.keys()) == _PROXY_ITEM_FIELDS
    assert upsert_payload["status"] == "working"
    assert upsert_payload["protocol"] == "vmess"
    assert upsert_payload["latency_ms"] == 7

    _wait_for_idle(client)

    # The upserted proxy really was persisted (the WS frame isn't a fake
    # side-channel — it reflects what actually landed in the DB).
    rows = client.get("/api/proxies").json()
    assert len(rows) == 1
    assert rows[0]["id"] == upsert_payload["id"]


# --- AC-2: zero clients / mid-scan disconnect --------------------------------


def test_scan_with_zero_connected_clients_still_completes(
    client: TestClient,
    fake_telegram: FakeTelegramService,
    monkeypatch: pytest.MonkeyPatch,
    vmess_uri: str,
) -> None:
    _seed_channel(client, 1001, "Channel A")
    fake_telegram.history = {1001: [vmess_uri]}
    _all_working_fake_test_configs(monkeypatch)

    # No websocket connection at all — publish() must be a silent no-op
    # against zero subscribers, and the scan must still run to completion.
    response = client.post("/api/scan")
    assert response.status_code == 202

    _wait_for_idle(client)

    rows = client.get("/api/proxies").json()
    assert len(rows) == 1
    assert rows[0]["status"] == "working"


def test_mid_scan_disconnect_does_not_error_server_other_clients_keep_receiving(
    client: TestClient,
    fake_telegram: FakeTelegramService,
    monkeypatch: pytest.MonkeyPatch,
    vmess_uri: str,
) -> None:
    _seed_channel(client, 1001, "Channel A")
    fake_telegram.history = {1001: [vmess_uri]}

    entered_test_phase = threading.Event()
    release_test_phase = threading.Event()

    async def blocking_test_configs(
        configs: object,
        *,
        xray_bin: Path,
        test_workers: int,
        connect_timeout_s: float,
        probe_timeout_s: float,
        probe_url: str,
    ) -> list[EngineTestResult]:
        entered_test_phase.set()
        await asyncio.to_thread(release_test_phase.wait)
        return [
            EngineTestResult(
                identity=cfg.identity, status="working", latency_ms=7, resolved_ip=None
            )
            for cfg in configs  # type: ignore[attr-defined]
        ]

    monkeypatch.setattr(scheduler_loop, "test_configs", blocking_test_configs)

    with client.websocket_connect("/ws") as ws_a, client.websocket_connect("/ws") as ws_b:
        response = client.post("/api/scan")
        assert response.status_code == 202

        # Drain the "entering scanning" status frame on both connections
        # before disconnecting client A mid-scan.
        first_a = ws_a.receive_json()
        first_b = ws_b.receive_json()
        assert first_a["type"] == "status"
        assert first_b["type"] == "status"

        # Client A disconnects mid-scan.
        ws_a.close()

        assert entered_test_phase.wait(timeout=2), "scan never reached the testing phase"
        release_test_phase.set()

        # Client B — still connected — keeps receiving subsequent frames,
        # including the eventual proxy_upsert, without the server erroring
        # out from client A's disconnect.
        got_upsert = False
        for _ in range(50):
            event = ws_b.receive_json()
            if event["type"] == "proxy_upsert":
                got_upsert = True
                break
        assert got_upsert, "client B stopped receiving frames after client A disconnected"

    _wait_for_idle(client)

    # The server itself is still healthy — an ordinary request after the
    # mid-scan disconnect succeeds normally.
    assert client.get("/api/health").json() == {"ok": True}
    assert client.get("/api/scan/status").status_code == 200
    rows = client.get("/api/proxies").json()
    assert len(rows) == 1
