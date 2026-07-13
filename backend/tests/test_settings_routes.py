"""Drives `GET`/`PUT /api/settings` (T24, ARCH §4) headlessly.

No session requirement (ARCH §4 lists no auth error for this endpoint), so
unlike `test_channels_routes.py`/`test_scan_routes.py` this fixture never
needs to fake `app.state.telegram` — the real T0-initialized sqlite (via
`DB_PATH` + the app lifespan) is enough.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.pool import repo

_DEFAULT_SETTINGS_BODY = {
    "scan_interval_min": 15,
    "test_workers": 20,
    "connect_timeout_s": 5,
    "probe_timeout_s": 10,
    "probe_url": "https://www.gstatic.com/generate_204",
    "speed_url": "https://speed.cloudflare.com/__down?bytes=10000000",
    "speedtest_top_n": 10,
}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "settings.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        get_settings.cache_clear()


# --- GET /api/settings -------------------------------------------------


def test_get_settings_returns_the_seeded_defaults(client: TestClient) -> None:
    response = client.get("/api/settings")

    assert response.status_code == 200
    assert response.json() == _DEFAULT_SETTINGS_BODY


# --- PUT /api/settings ---------------------------------------------------


def test_put_settings_with_valid_values_persists_and_returns_saved(client: TestClient) -> None:
    body = {**_DEFAULT_SETTINGS_BODY, "test_workers": 42, "scan_interval_min": 5}

    response = client.put("/api/settings", json=body)

    assert response.status_code == 200
    assert response.json() == body
    # Persisted, not just echoed back — a fresh GET reflects it too.
    assert client.get("/api/settings").json() == body


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_code"),
    [
        ("scan_interval_min", 0, "invalid_scan_interval_min"),  # VR-3: >= 1 minute
        ("test_workers", 0, "invalid_test_workers"),  # VR-4: 1-100
        ("test_workers", 101, "invalid_test_workers"),
        ("connect_timeout_s", 0, "invalid_connect_timeout_s"),  # VR-5: >= 1s
        ("probe_timeout_s", 0, "invalid_probe_timeout_s"),  # VR-5: >= 1s
        ("probe_url", "not-a-url", "invalid_probe_url"),  # VR-6
        ("speedtest_top_n", -1, "invalid_speedtest_top_n"),  # VR-7: >= 0
    ],
)
def test_put_settings_out_of_range_field_returns_400_and_leaves_prior_values(
    client: TestClient, field: str, bad_value: object, expected_code: str
) -> None:
    # A prior valid save so "prior values unchanged" (EC-9) has something
    # non-default to verify against.
    prior = {**_DEFAULT_SETTINGS_BODY, "test_workers": 7}
    assert client.put("/api/settings", json=prior).status_code == 200

    bad_body = {**prior, field: bad_value}
    response = client.put("/api/settings", json=bad_body)

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == expected_code
    assert field in error["message"]
    # EC-9: transactional — the invalid PUT touched nothing, prior values
    # (including sibling fields on the SAME rejected request) stay in
    # effect.
    assert client.get("/api/settings").json() == prior


def test_put_settings_speedtest_top_n_zero_is_valid(client: TestClient) -> None:
    body = {**_DEFAULT_SETTINGS_BODY, "speedtest_top_n": 0}

    response = client.put("/api/settings", json=body)

    assert response.status_code == 200
    assert response.json()["speedtest_top_n"] == 0


# --- repo.set_settings is atomic (EC-9 at the repo layer) -------------


def test_set_settings_writes_all_given_keys_in_one_call(client: TestClient) -> None:
    conn = client.app.state.db  # type: ignore[union-attr]
    repo.set_settings(conn, {"test_workers": "33", "probe_url": "http://x.invalid/"})

    values = repo.get_all_settings(conn)
    assert values["test_workers"] == "33"
    assert values["probe_url"] == "http://x.invalid/"
    # Untouched keys keep their seeded defaults.
    assert values["scan_interval_min"] == "15"
