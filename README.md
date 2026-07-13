# prag — Proxy Pool Dashboard

Aggregates proxy configs posted in your Telegram channels, tests them, and
serves the working ones as a subscription URL for your proxy client. One
Docker service: FastAPI backend + built React frontend, SQLite storage,
xray-core for testing, GeoLite2 for country flags.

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
   connection proxy, an optional MaxMind key for real country flags).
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

## Real country flags (optional)

Without a `MAXMIND_LICENSE_KEY` the app runs fine but every row shows the
neutral geo-miss flag. To get real flags: create a free MaxMind account,
copy your license key into `.env`'s `MAXMIND_LICENSE_KEY`, then rebuild:
```
docker compose up --build
```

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
binary and a manually downloaded `GeoLite2-Country.mmdb` under `assets/`
are picked up via `XRAY_BIN` / `GEOLITE_DB` in `.env.example`.

## What's git-ignored

`secrets/` (Telethon session, chmod 600 host-side), `*.session`, `data/`
(SQLite db), `.env`, `node_modules/`, `dist/` — see `.gitignore`. Never
commit these.
