"""Drives the `/api/auth/*` surface (T4) headlessly.

`app.state.telegram` is swapped for a duck-typed fake right after the
lifespan constructs the real `TelegramService` — no Telethon/network call
ever happens (CONVENTIONS.md: the telegram client itself has no test file at
v1; this is the headless-testable seam T4 explicitly requires instead).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.telegram.client import (
    AuthStatus,
    CodeExpired,
    FloodWait,
    InvalidCode,
    InvalidPhone,
    LoginStep,
    WrongPassword,
)


class FakeTelegramService:
    """Duck-typed stand-in for `TelegramService` (ARCH §2 — `api/*` only
    calls the service by its method names/shapes, never Telethon itself).
    """

    def __init__(self) -> None:
        self.authenticated = False
        self.phone: str | None = None
        self.next_send_code_exception: Exception | None = None
        self.next_verify_code_exception: Exception | None = None

    async def status(self) -> AuthStatus:
        return AuthStatus(authenticated=self.authenticated, phone=self.phone)

    async def send_code(self, phone: str) -> LoginStep:
        if self.next_send_code_exception is not None:
            raise self.next_send_code_exception
        self.phone = phone
        return "code"

    async def verify_code(self, code: str) -> LoginStep:
        if self.next_verify_code_exception is not None:
            raise self.next_verify_code_exception
        if code != "123456":
            raise InvalidCode()
        self.authenticated = True
        return "done"

    async def verify_password(self, password: str) -> LoginStep:
        if password != "correct-horse":
            raise WrongPassword()
        self.authenticated = True
        return "done"

    async def logout(self) -> None:
        self.authenticated = False
        self.phone = None

    async def is_authenticated(self) -> bool:
        return self.authenticated


@pytest.fixture
def fake_telegram() -> FakeTelegramService:
    return FakeTelegramService()


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_telegram: FakeTelegramService
) -> Iterator[TestClient]:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "auth.db"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            test_client.app.state.telegram = fake_telegram  # type: ignore[union-attr]
            yield test_client
    finally:
        get_settings.cache_clear()


def test_status_returns_false_with_no_session(client: TestClient) -> None:
    response = client.get("/api/auth/status")
    assert response.status_code == 200
    assert response.json() == {"authenticated": False}


def test_status_returns_true_with_phone_after_login(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.authenticated = True
    fake_telegram.phone = "+15551234567"

    response = client.get("/api/auth/status")

    assert response.status_code == 200
    assert response.json() == {"authenticated": True, "phone": "+15551234567"}


def test_status_returns_phone_when_unauthenticated_after_a_prior_login(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    """T27, F5: a mid-session `session_expired` flips `authenticated` back
    to `False` without clearing the remembered phone (only `logout()`
    does) — `status()` still surfaces it so S4's Re-login step can
    prefill the phone field.
    """
    fake_telegram.phone = "+15551234567"

    response = client.get("/api/auth/status")

    assert response.status_code == 200
    assert response.json() == {"authenticated": False, "phone": "+15551234567"}


def test_send_code_returns_200_step_code(client: TestClient) -> None:
    response = client.post("/api/auth/send-code", json={"phone": "+15551234567"})
    assert response.status_code == 200
    assert response.json() == {"step": "code"}


def test_send_code_malformed_phone_returns_400_invalid_phone(client: TestClient) -> None:
    response = client.post("/api/auth/send-code", json={"phone": "not-a-phone"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_phone"


def test_send_code_telegram_rejected_phone_returns_400_invalid_phone(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.next_send_code_exception = InvalidPhone()

    response = client.post("/api/auth/send-code", json={"phone": "+15551234567"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_phone"


def test_send_code_flood_wait_returns_429_with_retry_after(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.next_send_code_exception = FloodWait(retry_after=30)

    response = client.post("/api/auth/send-code", json={"phone": "+15551234567"})

    assert response.status_code == 429
    body = response.json()
    assert body["error"]["code"] == "flood_wait"
    assert body["error"]["retry_after"] == 30


def test_verify_code_wrong_code_returns_400_invalid_code(client: TestClient) -> None:
    response = client.post("/api/auth/verify-code", json={"code": "000000"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_code"


def test_verify_code_non_numeric_returns_400_invalid_code(client: TestClient) -> None:
    response = client.post("/api/auth/verify-code", json={"code": "abcdef"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_code"


def test_verify_code_expired_returns_401_code_expired(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.next_verify_code_exception = CodeExpired()

    response = client.post("/api/auth/verify-code", json={"code": "123456"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "code_expired"


def test_verify_code_correct_returns_200_step_done(client: TestClient) -> None:
    response = client.post("/api/auth/verify-code", json={"code": "123456"})
    assert response.status_code == 200
    assert response.json() == {"step": "done"}


def test_verify_password_wrong_returns_400_wrong_password(client: TestClient) -> None:
    response = client.post("/api/auth/verify-password", json={"password": "nope"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "wrong_password"


def test_verify_password_correct_returns_200_step_done(client: TestClient) -> None:
    response = client.post("/api/auth/verify-password", json={"password": "correct-horse"})
    assert response.status_code == 200
    assert response.json() == {"step": "done"}


def test_logout_returns_204_then_status_flips_false(
    client: TestClient, fake_telegram: FakeTelegramService
) -> None:
    fake_telegram.authenticated = True
    fake_telegram.phone = "+15551234567"

    logout_response = client.post("/api/auth/logout")
    assert logout_response.status_code == 204
    assert logout_response.content == b""

    status_response = client.get("/api/auth/status")
    assert status_response.status_code == 200
    assert status_response.json() == {"authenticated": False}
