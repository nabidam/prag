"""Drives the `/api/channels/*` surface (T6) headlessly.

`app.state.telegram` is swapped for a duck-typed fake right after the
lifespan constructs the real `TelegramService` (same seam as
`test_auth_routes.py`) — `list_dialogs` never touches the network. The DB is
the real T0-initialized sqlite (via `DB_PATH` + the app lifespan, same
pattern as `test_auth_routes.py`), so route + repo + upsert logic are all
exercised against a real temp database, not mocks.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.main import app
from app.pool import repo
from app.telegram.client import AuthStatus, DialogInfo, LoginStep


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService` — only the methods the
    channels routes call (`is_authenticated`, `list_dialogs`).
    """

    def __init__(self) -> None:
        self.authenticated = True
        self.dialogs: list[DialogInfo] = []

    async def status(self) -> AuthStatus:
        return AuthStatus(authenticated=self.authenticated)

    async def is_authenticated(self) -> bool:
        return self.authenticated

    async def list_dialogs(self) -> list[DialogInfo]:
        return self.dialogs

    # Unused by the channels routes but kept so this fake could also stand
    # in for auth-flow calls if a test needs it.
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
    monkeypatch.setenv("DB_PATH", str(tmp_path / "channels.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            test_client.app.state.telegram = fake_telegram  # type: ignore[union-attr]
            yield test_client
    finally:
        get_settings.cache_clear()


def _dialog(
    id_: int,
    title: str,
    *,
    type_: Literal["channel", "group"] = "channel",
    username: str | None = None,
) -> DialogInfo:
    return DialogInfo(
        id=id_,
        username=username,
        title=title,
        type=type_,
        member_count=100,
    )


def test_list_channels_without_session_returns_401_no_session(client: TestClient) -> None:
    client.app.state.telegram.authenticated = False  # type: ignore[union-attr]

    response = client.get("/api/channels")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "no_session"


def test_list_channels_seeds_from_dialogs_on_first_call(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.dialogs = [
        _dialog(101, "News Channel", type_="channel", username="newschan"),
        _dialog(202, "Proxy Group", type_="group"),
    ]

    response = client.get("/api/channels")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    ids = {row["id"] for row in body}
    assert ids == {101, 202}
    # No manual entry needed: every seeded row starts disabled, sourced
    # purely from the fake dialog set.
    assert all(row["enabled"] is False for row in body)
    news = next(row for row in body if row["id"] == 101)
    assert news == {
        "id": 101,
        "username": "newschan",
        "title": "News Channel",
        "type": "channel",
        "member_count": 100,
        "enabled": False,
        "last_scanned": None,
        "configs_found": 0,
    }


def test_list_channels_does_not_reseed_once_populated(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.dialogs = [_dialog(101, "News Channel")]
    first = client.get("/api/channels")
    assert len(first.json()) == 1

    # Even if the fake now claims a different dialog set, a populated table
    # must NOT be re-seeded by a plain GET (only `/refresh` re-seeds).
    fake_telegram.dialogs = [_dialog(101, "News Channel"), _dialog(202, "Other")]
    second = client.get("/api/channels")

    assert len(second.json()) == 1


def test_patch_channel_enabled_persists(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.dialogs = [_dialog(101, "News Channel"), _dialog(202, "Proxy Group")]
    client.get("/api/channels")

    patch_response = client.patch("/api/channels/101", json={"enabled": True})
    assert patch_response.status_code == 200
    assert patch_response.json() == {"id": 101, "enabled": True}

    get_response = client.get("/api/channels")
    rows = {row["id"]: row["enabled"] for row in get_response.json()}
    assert rows == {101: True, 202: False}


def test_patch_unknown_channel_returns_404(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    response = client.patch("/api/channels/9999", json={"enabled": True})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_patch_channels_bulk_enables_all_and_get_reflects(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.dialogs = [_dialog(101, "News Channel"), _dialog(202, "Proxy Group")]
    client.get("/api/channels")

    response = client.patch(
        "/api/channels/bulk", json={"channel_ids": [101, 202], "enabled": False}
    )

    assert response.status_code == 200
    assert response.json() == {"updated": [101, 202]}

    get_response = client.get("/api/channels")
    rows = {row["id"]: row["enabled"] for row in get_response.json()}
    assert rows == {101: False, 202: False}


def test_patch_channels_bulk_with_missing_id_returns_404_and_no_half_update(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.dialogs = [_dialog(101, "News Channel"), _dialog(202, "Proxy Group")]
    client.get("/api/channels")
    # Channel 101 starts disabled; confirm the pre-call state before the
    # rejected batch so we can assert it's untouched afterward.
    before = {row["id"]: row["enabled"] for row in client.get("/api/channels").json()}
    assert before[101] is False

    response = client.patch(
        "/api/channels/bulk", json={"channel_ids": [101, 9999], "enabled": True}
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"

    # All-or-nothing: channel 101 must NOT have been half-updated even
    # though it's a valid id in the same batch as the missing one.
    after = {row["id"]: row["enabled"] for row in client.get("/api/channels").json()}
    assert after == before


def test_patch_channels_bulk_without_session_returns_401_no_session(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.authenticated = False

    response = client.patch("/api/channels/bulk", json={"channel_ids": [1, 2], "enabled": True})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "no_session"


def test_refresh_adds_new_dialog_and_preserves_existing_enabled(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.dialogs = [_dialog(101, "News Channel"), _dialog(202, "Proxy Group")]
    client.get("/api/channels")
    client.patch("/api/channels/101", json={"enabled": True})

    # A third, newly-appeared dialog shows up on the account.
    fake_telegram.dialogs = [
        _dialog(101, "News Channel"),
        _dialog(202, "Proxy Group"),
        _dialog(303, "Fresh Channel"),
    ]
    refresh_response = client.post("/api/channels/refresh")

    assert refresh_response.status_code == 200
    body = refresh_response.json()
    assert body["added"] == 1
    enabled_by_id = {row["id"]: row["enabled"] for row in body["channels"]}
    # The toggle-preservation invariant: 101 was enabled before refresh and
    # must STAY enabled; 202 was never enabled and stays disabled; 303 is
    # new and starts disabled.
    assert enabled_by_id == {101: True, 202: False, 303: False}

    get_response = client.get("/api/channels")
    assert {row["id"]: row["enabled"] for row in get_response.json()} == {
        101: True,
        202: False,
        303: False,
    }


def test_refresh_without_session_returns_401_no_session(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.authenticated = False

    response = client.post("/api/channels/refresh")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "no_session"


# --- repo-level test: the upsert itself preserves `enabled` on conflict ---


def test_upsert_channels_preserves_enabled_on_conflict(db_path: Path) -> None:
    conn = db.open_db(db_path)
    try:
        seed = repo.ChannelSeed(
            id=555, username="chan", title="Original Title", type="channel", member_count=10
        )
        added_first = repo.upsert_channels(conn, [seed])
        assert added_first == 1

        assert repo.set_channel_enabled(conn, 555, True) is True

        # Re-upsert the same id with changed metadata but no `enabled` field
        # in the seed at all — the upsert must update title/member_count
        # while leaving `enabled` alone.
        updated_seed = repo.ChannelSeed(
            id=555, username="chan", title="Renamed Title", type="channel", member_count=20
        )
        added_second = repo.upsert_channels(conn, [updated_seed])
        assert added_second == 0

        rows = repo.list_channels(conn)
        assert len(rows) == 1
        row = rows[0]
        assert row.title == "Renamed Title"
        assert row.member_count == 20
        assert row.enabled is True
    finally:
        conn.close()


def test_set_channels_enabled_updates_only_given_ids(db_path: Path) -> None:
    conn = db.open_db(db_path)
    try:
        seeds = [
            repo.ChannelSeed(id=1, username=None, title="One", type="channel", member_count=1),
            repo.ChannelSeed(id=2, username=None, title="Two", type="channel", member_count=2),
            repo.ChannelSeed(id=3, username=None, title="Three", type="channel", member_count=3),
        ]
        repo.upsert_channels(conn, seeds)

        missing = repo.set_channels_enabled(conn, [1, 2], True)

        assert missing == []
        rows = {row.id: row.enabled for row in repo.list_channels(conn)}
        assert rows == {1: True, 2: True, 3: False}
    finally:
        conn.close()


def test_set_channels_enabled_reports_missing_ids_but_still_updates_real_ones(
    db_path: Path,
) -> None:
    conn = db.open_db(db_path)
    try:
        seeds = [
            repo.ChannelSeed(id=1, username=None, title="One", type="channel", member_count=1),
            repo.ChannelSeed(id=2, username=None, title="Two", type="channel", member_count=2),
            repo.ChannelSeed(id=3, username=None, title="Three", type="channel", member_count=3),
        ]
        repo.upsert_channels(conn, seeds)

        # One bogus id (9999) mixed with 2 real ones (1, 2) — the real ones
        # still get updated in this single call; the bogus id comes back in
        # `missing_ids` for the route to act on (Task 2's contract).
        missing = repo.set_channels_enabled(conn, [1, 9999, 2], True)

        assert missing == [9999]
        rows = {row.id: row.enabled for row in repo.list_channels(conn)}
        assert rows == {1: True, 2: True, 3: False}
    finally:
        conn.close()
