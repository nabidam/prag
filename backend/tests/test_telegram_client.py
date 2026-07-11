"""CONVENTIONS: the Telegram client has no test file at v1 — real login is
covered by DEMO GATE 1, not automated tests. The one documented exception is
the pure FloodWait -> typed-error mapping, faked at the Telethon call seam
(no network): that's cheap, deterministic, and worth locking down here.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from telethon.errors import FloodWaitError

from app.config import Settings
from app.telegram.client import FloodWait, TelegramService


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        bind_host="127.0.0.1",
        port=8000,
        db_path=tmp_path / "app.db",
        session_path=tmp_path / "secrets" / "session.session",
        xray_bin=tmp_path / "xray-core",
        geolite_db=tmp_path / "geo.mmdb",
        telegram_api_id="123456",
        telegram_api_hash="deadbeef",
        telegram_proxy=None,
    )


class _FakeClientFloodWait:
    """Stands in for the Telethon client at the `_get_client()` seam."""

    async def send_code_request(self, phone: str) -> None:
        raise FloodWaitError(request=None, capture=5)


async def test_send_code_maps_flood_wait_to_typed_error(tmp_path: Path) -> None:
    service = TelegramService(_settings(tmp_path))

    async def _fake_get_client() -> _FakeClientFloodWait:
        return _FakeClientFloodWait()

    service._get_client = _fake_get_client  # type: ignore[method-assign]

    with pytest.raises(FloodWait) as exc_info:
        await service.send_code("+15551234567")

    assert exc_info.value.retry_after == 5
