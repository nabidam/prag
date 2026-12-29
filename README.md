# prag — self-hosted proxy pool dashboard

[![CI](https://github.com/nabidam/prag/actions/workflows/ci.yml/badge.svg)](https://github.com/nabidam/prag/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Aggregates proxy configs posted in your Telegram channels, tests them, and
serves the working ones as a subscription URL for your proxy client. One
Docker service: FastAPI backend + built React frontend, SQLite storage,
xray-core for testing, an offline DB-IP Lite geo db for country flags.

> This project runs your own Telegram session and may expose an unauthenticated
> subscription endpoint. Keep its data directory and session private, and only
> expose it on a network you trust.

## Run it

1. **Get Telegram API credentials.** Log in at
   [my.telegram.org](https://my.telegram.org) → *API development tools* →
   create an app → copy the `api_id` and `api_hash`.
2. **Configure.**
   ```
   cp .env.example .env
   ```
   Edit `.env` and fill in `TELEGRAM_API_ID` / `TELEGRAM_API_HASH`.
   Everything else has a working default — see the comments in
   `.env.example` (LAN access, session/db paths, an optional Telegram
   connection proxy).
3. **Run.**
   ```
   docker compose up --build
   ```
   Open `http://127.0.0.1:8000`, log in with your phone number, enable a
   few channels, and let it scan. `docker restart` (or a host reboot)
   keeps your session and proxy pool — both live in host-mounted volumes.

## LAN access (optional)

To reach the `/sub` subscription URL from your phone, set a LAN-facing
`BIND_HOST` in `.env` (e.g. your machine's LAN IP, or `0.0.0.0` to bind
every interface) before `docker compose up`, then point your proxy client
(e.g. v2rayNG) at `http://<that-ip>:8000/sub`. Only do this on a network
you trust — there's no auth or TLS on `/sub` (NFR-3, NFR-8).

## Local dev (without Docker)

Backend:
```
cd backend && pip install -e ".[dev]"
uvicorn app.main:app --reload
```
Frontend:
```
cd frontend && npm install && npm run dev
```
`config.py` autoloads the repo-root `.env`; a locally installed `xray`
binary and a manually downloaded geo mmdb (free, no signup:
https://db-ip.com/db/download/ip-to-country-lite) under `assets/` are
picked up via `XRAY_BIN` / `GEOLITE_DB` in `.env.example`.

## What's git-ignored

`secrets/` (Telethon session, chmod 600 host-side), `*.session`, `data/`
(SQLite db), `.env`, `node_modules/`, `dist/` — see `.gitignore`. Never
commit these.

## Development and quality checks

```sh
cd backend && pip install -e ".[dev]" && ruff check . && mypy app && pytest
cd ../frontend && npm ci && npm run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for pull-request guidance and
[SECURITY.md](SECURITY.md) for responsible disclosure.

## Releases

Version tags (`v*`) create GitHub Releases automatically after the release
checks pass. See [RELEASE.md](RELEASE.md) for the maintainer checklist.

## License

MIT — see [LICENSE](LICENSE).
