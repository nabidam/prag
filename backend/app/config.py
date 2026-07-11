"""Environment / deploy-time configuration (ARCHITECTURE.md §8, tier 1).

The second tier — runtime/user-tunable `settings` table — is owned by
`pool/repo.py` (all SQL lives there); this module only owns the env tier.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

# Local-dev convenience: load the repo-root `.env` into the process env if
# present, so `uvicorn` run directly (from any cwd) picks up
# TELEGRAM_API_ID/HASH etc. without exporting them by hand. Path is anchored
# to this file (backend/app/config.py → repo root is parents[2]), not cwd, so
# it works whether you launch from the repo root or from backend/. In Docker
# (ARCH §8) the env is injected by compose and no `.env` file exists in the
# image, so this is a harmless no-op. `override=False`: a real exported env
# var always wins over the file.
_REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_REPO_ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    """Env-tier configuration, loaded once per process (ARCH §8)."""

    bind_host: str
    port: int
    db_path: Path
    session_path: Path
    xray_bin: Path
    geolite_db: Path
    telegram_api_id: str | None
    telegram_api_hash: str | None
    # Optional proxy for the Telethon MTProto connection (ARCH §8). A URL:
    # `socks5://[user:pass@]host:port` (also `socks4://` / `http://`). Empty
    # or unset -> connect to Telegram directly.
    telegram_proxy: str | None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Read env-tier configuration with ARCH §8 defaults.

    `telegram_api_id`/`telegram_api_hash` are read but not validated here —
    they stay optional at this layer so the app still boots (health check,
    tests) without Telegram credentials configured. `telegram/client.py`
    (T3) is the only module that requires them, and only once a login call
    actually needs a connected client (never at construction/startup).
    """
    return Settings(
        bind_host=os.environ.get("BIND_HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
        db_path=Path(os.environ.get("DB_PATH", "./data/app.db")),
        session_path=Path(os.environ.get("SESSION_PATH", "./secrets/session.session")),
        xray_bin=Path(os.environ.get("XRAY_BIN", "./assets/xray-core")),
        geolite_db=Path(os.environ.get("GEOLITE_DB", "./assets/GeoLite2-Country.mmdb")),
        telegram_api_id=os.environ.get("TELEGRAM_API_ID"),
        telegram_api_hash=os.environ.get("TELEGRAM_API_HASH"),
        # `or None`: an empty `TELEGRAM_PROXY=` in `.env` reads as "no proxy",
        # not as a URL to parse.
        telegram_proxy=os.environ.get("TELEGRAM_PROXY") or None,
    )
