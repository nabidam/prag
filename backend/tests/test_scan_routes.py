"""Drives the T12 REST surface headlessly: `POST /api/scan`,
`GET /api/scan/status`, `GET /api/proxies`, `GET /sub`, `GET /api/export`.

Two seams are faked, mirroring `test_scheduler.py` (T11) and
`test_channels_routes.py` (T6):
- `app.state.telegram` is swapped for a duck-typed fake right after the
  lifespan constructs the real `TelegramService` — `iter_history` never
  touches the network.
- `app.state.scheduler` is REBUILT (after the swap) around that fake
  telegram service + the real lifespan-opened sqlite connection, so the
  scan-trigger/status endpoints exercise the real `Scheduler` (real lock,
  real dedup-upsert, real DB) without ever spawning xray or Telethon.

Because `POST /api/scan` fires the scan as a background `asyncio.Task`
(ARCH §4: the POST must return promptly) and this test drives the app
through the synchronous `TestClient`, two tests need to observe the scan
"mid-flight" from the sync test thread while the async scan is blocked
inside a fake. `threading.Event` (not `asyncio.Event`) is the bridge: the
fake awaits the event via `asyncio.to_thread(event.wait)`, so it doesn't
block the event loop, and the sync test thread can `.wait()`/`.set()` it
directly without needing its own event loop.
"""

from __future__ import annotations

import asyncio
import base64
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.pool import repo
from app.scheduler import loop as scheduler_loop
from app.scheduler.loop import Scheduler
from app.telegram.client import AuthStatus, DialogInfo, LoginStep
from app.testing.engine import TestResult as EngineTestResult


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService` — `is_authenticated` (the
    scan routes' session gate) and `iter_history` (what `Scheduler.
    run_scan()` calls), plus an optional threading-event block so a test
    can hold a scan "in flight" from the synchronous `TestClient` thread.
    """

    def __init__(self) -> None:
        self.authenticated = True
        self.history: dict[int, list[str]] = {}
        self.entered_history = threading.Event()
        self._release: threading.Event | None = None
        # T26: every iter_history call, in order — lets backfill-queued-
        # behind-a-scan tests prove the queued call actually landed (not
        # just that the route returned "queued") without needing a second
        # threading.Event per call.
        self.calls: list[int] = []
        # T27: `GET /api/scan/status` now reads this straight off the
        # telegram service (see `api/routes.py::scan_status`).
        self.flood_wait_until: int | None = None

    def block_history_on(self, release: threading.Event) -> None:
        self._release = release

    async def status(self) -> AuthStatus:
        return AuthStatus(authenticated=self.authenticated)

    async def is_authenticated(self) -> bool:
        return self.authenticated

    async def iter_history(
        self, channel_id: int, since: int | None, *, oldest_first: bool = False
    ) -> list[str]:
        self.calls.append(channel_id)
        self.entered_history.set()
        if self._release is not None:
            await asyncio.to_thread(self._release.wait)
        return self.history.get(channel_id, [])

    # Unused by the scan routes but kept so this fake can stand in for the
    # full TelegramService surface if a test needs it.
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
    monkeypatch.setenv("DB_PATH", str(tmp_path / "scan.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            state = test_client.app.state  # type: ignore[union-attr]
            state.telegram = fake_telegram
            # Rebuild the scheduler around the fake telegram service + the
            # real lifespan-opened connection (ARCH §2: api/* never runs a
            # scan inline — it always goes through this one service object;
            # here we just point that object at a network-free double).
            state.scheduler = Scheduler(fake_telegram, state.db, xray_bin=Path("/fake/xray"))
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


# --- POST /api/scan --------------------------------------------------------


def test_post_scan_without_session_returns_401_no_session(client: TestClient) -> None:
    client.app.state.telegram.authenticated = False  # type: ignore[union-attr]

    response = client.post("/api/scan")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "no_session"


def test_post_scan_returns_202_started_when_idle(
    client: TestClient, fake_telegram: FakeTelegramService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _all_working_fake_test_configs(monkeypatch)

    response = client.post("/api/scan")

    assert response.status_code == 202
    assert response.json() == {"status": "started"}

    # Let the (channel-less, so effectively instant) background scan settle
    # before the test tears the app down, keeping this test's own footprint
    # clean.
    for _ in range(200):
        if client.get("/api/scan/status").json()["state"] == "idle":
            break
        time.sleep(0.01)


def test_second_post_scan_while_running_returns_202_queued(
    client: TestClient, fake_telegram: FakeTelegramService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(client, 1001, "Channel A")
    fake_telegram.history = {1001: ["no configs here"]}
    release = threading.Event()
    fake_telegram.block_history_on(release)
    _all_working_fake_test_configs(monkeypatch)

    first = client.post("/api/scan")
    assert first.status_code == 202
    assert first.json() == {"status": "started"}

    # Deterministically wait until the first scan is actually inside the
    # blocked `iter_history` call (holding the single-scan lock) before
    # firing the second POST — otherwise this is racing the background
    # task's own startup.
    assert fake_telegram.entered_history.wait(timeout=2), "first scan never reached iter_history"

    second = client.post("/api/scan")
    assert second.status_code == 202
    assert second.json() == {"status": "queued"}

    release.set()
    for _ in range(200):
        if client.get("/api/scan/status").json()["state"] == "idle":
            break
        time.sleep(0.01)
    else:
        pytest.fail("scan never completed")


# --- POST /api/backfill (T26) -----------------------------------------------


def test_post_backfill_without_session_returns_401_no_session(client: TestClient) -> None:
    client.app.state.telegram.authenticated = False  # type: ignore[union-attr]

    response = client.post("/api/backfill", json={"minutes": 60})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "no_session"


@pytest.mark.parametrize("minutes", [0, -1, 10081])
def test_post_backfill_invalid_minutes_returns_400(client: TestClient, minutes: int) -> None:
    response = client.post("/api/backfill", json={"minutes": minutes})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_minutes"


def test_post_backfill_returns_202_started_when_idle(
    client: TestClient, fake_telegram: FakeTelegramService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _all_working_fake_test_configs(monkeypatch)

    response = client.post("/api/backfill", json={"minutes": 60})

    assert response.status_code == 202
    assert response.json() == {"status": "started"}

    for _ in range(200):
        if client.get("/api/scan/status").json()["state"] == "idle":
            break
        time.sleep(0.01)


def test_second_post_backfill_while_scan_running_returns_202_queued_and_runs_after(
    client: TestClient, fake_telegram: FakeTelegramService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_channel(client, 1001, "Channel A")
    fake_telegram.history = {1001: ["no configs here"]}
    release = threading.Event()
    fake_telegram.block_history_on(release)
    _all_working_fake_test_configs(monkeypatch)

    scan_response = client.post("/api/scan")
    assert scan_response.status_code == 202
    assert scan_response.json() == {"status": "started"}

    assert fake_telegram.entered_history.wait(timeout=2), "scan never reached iter_history"

    # Unlike a second POST /api/scan (dropped, see the test above), a
    # backfill requested while the scan is running genuinely queues and
    # runs once that scan finishes (UX.md M2 "Queue backfill").
    backfill_response = client.post("/api/backfill", json={"minutes": 60})
    assert backfill_response.status_code == 202
    assert backfill_response.json() == {"status": "queued"}

    release.set()
    for _ in range(200):
        if client.get("/api/scan/status").json()["state"] == "idle":
            break
        time.sleep(0.01)
    else:
        pytest.fail("scan/backfill never completed")

    # Both the scan's and the backfill's own iter_history calls landed
    # (channel 1001 read twice: once per run) — proof the queued backfill
    # actually ran rather than being silently dropped.
    assert fake_telegram.calls == [1001, 1001]


# --- GET /api/scan/status ---------------------------------------------------


def test_scan_status_is_idle_before_any_scan(client: TestClient) -> None:
    response = client.get("/api/scan/status")

    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "idle"
    assert body["tested"] == 0
    assert body["total"] == 0
    assert body["channel"] is None
    # T17: next_scan_at is now a real future timestamp on a freshly-started
    # app — seeded from scan_interval_min (default 15min) the instant the
    # Scheduler is constructed (see Scheduler.__init__), not left null
    # (that was the T12 contract this test originally pinned down).
    now = int(time.time())
    assert body["next_scan_at"] is not None
    assert now < body["next_scan_at"] <= now + 15 * 60
    assert body["flood_wait_until"] is None


def test_scan_status_advances_tested_total_across_a_scan(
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

    response = client.post("/api/scan")
    assert response.status_code == 202
    assert response.json() == {"status": "started"}

    assert entered_test_phase.wait(timeout=2), "scan never reached the testing phase"

    mid = client.get("/api/scan/status").json()
    assert mid["state"] == "testing"
    assert mid["total"] == 1
    assert mid["tested"] == 0

    release_test_phase.set()

    final: dict[str, object] = {}
    for _ in range(200):
        final = client.get("/api/scan/status").json()
        if final["state"] == "idle" and final["tested"] == 1:
            break
        time.sleep(0.01)
    else:
        pytest.fail("scan status never advanced to tested=1/idle")

    assert final["tested"] == 1
    assert final["total"] == 1


# --- GET /api/proxies -------------------------------------------------------


def _seed_working_proxy(
    client: TestClient,
    *,
    identity: str,
    raw_uri: str,
    latency_ms: int,
    first_channel: int | None = None,
    protocol: Literal["vmess", "vless", "trojan", "ss"] = "vless",
    address: str = "host.example.com",
    remark: str | None = "A Node",
    country_code: str | None = None,
) -> None:
    conn = client.app.state.db  # type: ignore[union-attr]
    now = int(time.time())
    repo.upsert_working_proxies(
        conn,
        [
            repo.ProxyUpsert(
                identity=identity,
                raw_uri=raw_uri,
                protocol=protocol,
                address=address,
                port=443,
                remark=remark,
                transport="ws",
                security="tls",
                latency_ms=latency_ms,
                first_channel=first_channel,
                first_seen=now,
                last_tested=now,
                country_code=country_code,
            )
        ],
    )


def _seed_dead_proxy(client: TestClient, *, identity: str, raw_uri: str) -> None:
    conn = client.app.state.db  # type: ignore[union-attr]
    now = int(time.time())
    conn.execute(
        "INSERT INTO proxies (identity, raw_uri, protocol, address, port, status, first_seen) "
        "VALUES (?, ?, 'vless', 'dead.example.com', 443, 'dead', ?)",
        (identity, raw_uri, now),
    )
    conn.commit()


def test_get_proxies_defaults_to_working_and_includes_raw_uri(client: TestClient) -> None:
    _seed_channel(client, 1001, "Source Channel")
    _seed_working_proxy(
        client,
        identity="id-working",
        raw_uri="vless://uuid@host.example.com:443?type=ws&security=tls#A-Node",
        latency_ms=50,
        first_channel=1001,
    )
    _seed_dead_proxy(client, identity="id-dead", raw_uri="vless://uuid@dead.example.com:443#Dead")

    response = client.get("/api/proxies")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    row = body[0]
    assert row["status"] == "working"
    assert row["raw_uri"] == "vless://uuid@host.example.com:443?type=ws&security=tls#A-Node"
    assert row["first_channel_title"] == "Source Channel"
    assert row["latency_ms"] == 50
    assert row["pinned"] is False


# --- GET /api/proxies query params (T20) ------------------------------------


def test_get_proxies_filters_by_protocol(client: TestClient) -> None:
    _seed_working_proxy(
        client, identity="id-vless", raw_uri="vless://a#A", latency_ms=10, protocol="vless"
    )
    _seed_working_proxy(
        client, identity="id-trojan", raw_uri="trojan://b#B", latency_ms=20, protocol="trojan"
    )

    response = client.get("/api/proxies", params={"protocol": "vless"})

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] and body[0]["protocol"] == "vless"


def test_get_proxies_filters_by_country(client: TestClient) -> None:
    _seed_working_proxy(
        client, identity="id-de", raw_uri="vless://a#A", latency_ms=10, country_code="DE"
    )
    _seed_working_proxy(
        client, identity="id-fr", raw_uri="vless://b#B", latency_ms=20, country_code="FR"
    )

    response = client.get("/api/proxies", params={"country": "DE"})

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["country_code"] == "DE"


def test_get_proxies_search_matches_remark_address_and_channel(client: TestClient) -> None:
    _seed_channel(client, 2001, "Foo Channel")
    _seed_working_proxy(
        client,
        identity="id-remark",
        raw_uri="vless://a#A",
        latency_ms=10,
        remark="foo remark",
        address="unrelated.example.com",
    )
    _seed_working_proxy(
        client,
        identity="id-address",
        raw_uri="vless://b#B",
        latency_ms=20,
        remark=None,
        address="foo.example.com",
    )
    _seed_working_proxy(
        client,
        identity="id-channel",
        raw_uri="vless://c#C",
        latency_ms=30,
        remark=None,
        address="unrelated2.example.com",
        first_channel=2001,
    )
    _seed_working_proxy(
        client,
        identity="id-nomatch",
        raw_uri="vless://d#D",
        latency_ms=40,
        remark="bar",
        address="unrelated3.example.com",
    )

    response = client.get("/api/proxies", params={"search": "foo"})

    assert response.status_code == 200
    ids = {row["id"] for row in response.json()}
    matched_identities = {"id-remark", "id-address", "id-channel"}
    assert len(ids) == len(matched_identities)


def test_get_proxies_sort_and_dir_order_with_pinned_floated_to_top(client: TestClient) -> None:
    _seed_working_proxy(client, identity="id-fast", raw_uri="vless://a#A", latency_ms=10)
    _seed_working_proxy(client, identity="id-slow", raw_uri="vless://b#B", latency_ms=50)
    _seed_working_proxy(client, identity="id-mid", raw_uri="vless://c#C", latency_ms=30)
    conn = client.app.state.db  # type: ignore[union-attr]
    slow_id = conn.execute("SELECT id FROM proxies WHERE identity = 'id-slow'").fetchone()["id"]
    assert repo.patch_proxy(conn, slow_id, pinned=True) == (True, "working")

    asc = client.get("/api/proxies", params={"sort": "latency_ms", "dir": "asc"}).json()
    # Pinned (id-slow, 50ms) floats to top despite asc sort putting it last
    # among the un-pinned ordering (T20 AC).
    assert asc[0]["id"] == slow_id
    assert [row["latency_ms"] for row in asc[1:]] == [10, 30]

    desc = client.get("/api/proxies", params={"sort": "latency_ms", "dir": "desc"}).json()
    assert desc[0]["id"] == slow_id
    assert [row["latency_ms"] for row in desc[1:]] == [30, 10]


# --- PATCH /api/proxies/{id} (T20) ------------------------------------------


def test_patch_proxy_pinned_persists_and_floats_to_top_on_default_query(
    client: TestClient,
) -> None:
    _seed_working_proxy(client, identity="id-fast", raw_uri="vless://a#A", latency_ms=10)
    _seed_working_proxy(client, identity="id-slow", raw_uri="vless://b#B", latency_ms=50)
    conn = client.app.state.db  # type: ignore[union-attr]
    slow_id = conn.execute("SELECT id FROM proxies WHERE identity = 'id-slow'").fetchone()["id"]

    response = client.patch(f"/api/proxies/{slow_id}", json={"pinned": True})

    assert response.status_code == 200
    assert response.json() == {"id": slow_id, "pinned": True, "status": "working"}

    default = client.get("/api/proxies").json()
    assert default[0]["id"] == slow_id
    assert default[0]["pinned"] is True


def test_patch_proxy_unknown_id_returns_404(client: TestClient) -> None:
    response = client.patch("/api/proxies/999999", json={"pinned": True})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# --- PATCH /api/proxies/{id} status (T23, FR-27/28, AC-V4 remainder) --------


def test_patch_proxy_status_blacklisted_removes_row_from_default_working_view(
    client: TestClient,
) -> None:
    _seed_working_proxy(client, identity="id-flaky", raw_uri="vless://a#A", latency_ms=10)
    conn = client.app.state.db  # type: ignore[union-attr]
    proxy_id = conn.execute("SELECT id FROM proxies WHERE identity = 'id-flaky'").fetchone()["id"]

    response = client.patch(f"/api/proxies/{proxy_id}", json={"status": "blacklisted"})

    assert response.status_code == 200
    assert response.json() == {"id": proxy_id, "pinned": False, "status": "blacklisted"}
    assert client.get("/api/proxies").json() == []


def test_patch_proxy_status_untested_from_blacklisted_filter_returns_to_rotation(
    client: TestClient,
) -> None:
    _seed_working_proxy(client, identity="id-flaky", raw_uri="vless://a#A", latency_ms=10)
    conn = client.app.state.db  # type: ignore[union-attr]
    proxy_id = conn.execute("SELECT id FROM proxies WHERE identity = 'id-flaky'").fetchone()["id"]
    client.patch(f"/api/proxies/{proxy_id}", json={"status": "blacklisted"})

    blacklisted = client.get("/api/proxies", params={"status": "blacklisted"}).json()
    assert [row["id"] for row in blacklisted] == [proxy_id]

    response = client.patch(f"/api/proxies/{proxy_id}", json={"status": "untested"})

    assert response.status_code == 200
    assert response.json() == {"id": proxy_id, "pinned": False, "status": "untested"}
    assert client.get("/api/proxies", params={"status": "blacklisted"}).json() == []
    assert client.get("/api/proxies", params={"status": "untested"}).json()[0]["id"] == proxy_id


@pytest.mark.parametrize("bad_status", ["working", "dead", "not-a-status"])
def test_patch_proxy_status_other_than_blacklisted_or_untested_returns_400(
    client: TestClient, bad_status: str
) -> None:
    _seed_working_proxy(client, identity="id-flaky", raw_uri="vless://a#A", latency_ms=10)
    conn = client.app.state.db  # type: ignore[union-attr]
    proxy_id = conn.execute("SELECT id FROM proxies WHERE identity = 'id-flaky'").fetchone()["id"]

    response = client.patch(f"/api/proxies/{proxy_id}", json={"status": bad_status})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_status"


# --- GET /sub ----------------------------------------------------------------


def test_get_sub_is_base64_of_newline_joined_working_raw_uris_verbatim(client: TestClient) -> None:
    uri_a = "vless://uuid-a@host-a.example.com:443?type=ws&security=tls#Node-A"
    uri_b = "trojan://pass@host-b.example.com:443?security=tls#Node-B"
    _seed_working_proxy(client, identity="id-a", raw_uri=uri_a, latency_ms=10)
    _seed_working_proxy(client, identity="id-b", raw_uri=uri_b, latency_ms=20)
    _seed_dead_proxy(client, identity="id-dead", raw_uri="ss://x@dead.example.com:443#Dead")

    response = client.get("/sub")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    decoded = base64.b64decode(response.text).decode("utf-8")
    # Ordered by latency_ms ASC (repo.list_proxies default order) — id-a
    # (10ms) before id-b (20ms). The dead proxy must be absent.
    assert decoded == f"{uri_a}\n{uri_b}"
    # The core §9 guarantee: decode-equals-verbatim, not a rewritten form.
    assert uri_a in decoded.split("\n")
    assert uri_b in decoded.split("\n")
    assert "dead.example.com" not in decoded


def test_get_sub_with_no_working_proxies_is_base64_of_empty_body(client: TestClient) -> None:
    response = client.get("/sub")

    assert response.status_code == 200
    assert base64.b64decode(response.text) == b""


# --- GET /api/export ---------------------------------------------------------


def test_export_txt_returns_plain_newline_joined_uris_not_base64(client: TestClient) -> None:
    uri_a = "vless://uuid-a@host-a.example.com:443?type=ws&security=tls#Node-A"
    uri_b = "trojan://pass@host-b.example.com:443?security=tls#Node-B"
    _seed_working_proxy(client, identity="id-a", raw_uri=uri_a, latency_ms=10)
    _seed_working_proxy(client, identity="id-b", raw_uri=uri_b, latency_ms=20)

    response = client.get("/api/export", params={"format": "txt"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == f"{uri_a}\n{uri_b}"


def test_export_with_invalid_format_returns_400(client: TestClient) -> None:
    response = client.get("/api/export", params={"format": "json"})

    assert response.status_code == 400
