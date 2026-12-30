# ARCHITECTURE — Proxy Pool Dashboard (v1)

Living document — the single current truth for impact analysis. Derived from PRD.md + UX.md. One committed stack, one design per decision. Screen ids (S1–S4, M1–M2) and flow ids (F1–F5) reference UX.md; FR/AC ids reference PRD.md.

---

## 1. System overview

Single-user, self-hosted, localhost-bound by default (LAN bind opt-in via `BIND_HOST`, §8). One long-lived backend process plus an on-demand subprocess family; the frontend is built static assets served by that same backend (§9):

```
┌───────────────────────────────────────────────────────────────┐
│ Docker Compose (one host, localhost by default)               │
│                                                               │
│  ┌─────────────┐   HTTP/REST + WS      ┌────────────────────┐ │
│  │  frontend   │◄─────────────────────►│  backend (FastAPI) │ │
│  │  React+Vite │   127.0.0.1:8000      │  asyncio, uvicorn  │ │
│  │  (served    │                       │                    │ │
│  │  static)    │                       │  ┌──────────────┐  │ │
│  └─────────────┘                       │  │ Telegram svc │──┼─┼─► MTProto (Telethon)
│                                        │  │ Parser       │  │ │
│  V2ray client ──GET /sub──────────────►│  │ Test engine  │──┼─┼─► xray-core subprocesses
│                                        │  │ Scheduler    │  │ │   (spawned per test)
│                                        │  │ Geo lookup   │──┼─┼─► GeoLite2 .mmdb (file)
│                                        │  └──────┬───────┘  │ │
│                                        │         ▼          │ │
│                                        │     SQLite (WAL)   │ │
│                                        └────────────────────┘ │
└───────────────────────────────────────────────────────────────┘
Volumes: ./data/app.db (SQLite), ./secrets/session.session (Telethon, chmod 600),
         bundled xray-core binary, bundled GeoLite2-Country.mmdb.
```

- **Backend**: Python 3.12, FastAPI + uvicorn, single asyncio event loop. All long-running work (Telegram client, scheduler, test workers) runs as asyncio tasks inside this one process. Test subprocesses are the only OS-level parallelism.
- **Frontend**: React 18 + TypeScript + Vite + shadcn/ui (Tailwind). Built to static assets, served by the backend (or an nginx sidecar — see §9, committed: served by FastAPI StaticFiles to keep to one service). State via TanStack Query (REST) + a single WebSocket for live push.
- **Persistence**: SQLite in WAL mode, one file. No ORM migrations engine needed at v1 scale — schema created idempotently at startup (`CREATE TABLE IF NOT EXISTS`).
- **Concurrency model** (SPEC §5, FR-16/FR-20): Telegram serial (one Telethon client, one lock). Test engine = `asyncio.Semaphore(N)`-bounded worker pool. One global `asyncio.Lock` = single-scan lock; scheduler and manual/backfill scans acquire it, second waiter no-ops if a flag says a scan is queued.

---

## 2. Module responsibilities & boundaries

All backend modules live under `backend/app/`. Each owns a clear slice; cross-module calls go through the named service objects held on app state, never by reaching into another module's internals.

| Module | Responsibility | Does NOT do |
|--------|----------------|-------------|
| `telegram/client.py` | Own the single Telethon client; login flow (phone/code/2fa); list dialogs; live-forward event handler; backfill history read; FloodWait backoff. | Parse configs; test; touch the pool. |
| `parser/extract.py` | Pure functions: text/base64 → list of raw config URIs → normalized `ParsedConfig`. Dedup identity computation. | Network; DB; subprocess. |
| `testing/engine.py` | Bounded worker pool; per-config: spawn xray-core, stage-a latency (records the resolved server IP for geo — no separate DNS for lookup, NFR-9), stage-b HTTP probe, optional stage-c speed; timeout+kill; returns `TestResult`. | Decide *what* to test (scheduler does); persist. |
| `testing/xray.py` | Render an xray-core JSON config for a `ParsedConfig` bound to a free local port; spawn/kill subprocess; allocate/free ports. | Business logic. |
| `scheduler/loop.py` | Own the single-scan lock; periodic scan (interval from settings) = per enabled channel read history since `channels.last_scanned` (catch-up), then revalidate working set; drive live-forward → parse → test → pool; enforce no-overlap. Also the manual-test path (`POST /api/proxies/test`): reparse→test→persist a user-selected proxy-id set, queued on the same lock. Catch-up and backfill read channels in yield-first order (see §7). | HTTP; direct Telethon calls (goes via telegram svc). |
| `pool/repo.py` | The DB access layer (proxies, channels, settings, sources). All SQL lives here. Dedup upsert. Working-set queries, blacklist/pin mutations. | Business decisions beyond persistence. |
| `geo/lookup.py` | `ip → country_code` via GeoLite2 mmdb, cached (flag glyph derived in frontend `lib/format.ts`). | Network. |
| `api/routes.py` | FastAPI REST endpoints + `/sub`. Thin: validate, call services, shape responses. | Business logic. |
| `api/ws.py` | Single WebSocket endpoint; broadcast hub for status + pool-delta events. | Own state. |
| `api/events.py` | In-process pub/sub (`asyncio.Queue` fan-out) that scheduler/engine publish to and `ws.py` subscribes to. | — |
| `config.py` | Load env + persisted settings; defaults; validation. | — |

**Boundary rule (load-bearing for impact analysis):** the API layer never imports Telethon or subprocess code directly; it calls `scheduler`, `telegram`, `pool` service objects. The scheduler is the only thing that orchestrates parse→test→persist. This keeps a change to (say) the test engine from rippling into the API.

Frontend modules under `frontend/src/`:

| Module | Responsibility | Screen |
|--------|----------------|--------|
| `pages/Proxies.tsx` | Table, subscription bar, filters, row actions; row selection + inline bulk test bar (Test latency / Speed test). | S1 |
| `pages/Channels.tsx` | Channel table, Scan/Backfill/Refresh actions, row selection state, bulk enable/disable. | S2 |
| `pages/Settings.tsx` | Settings form. | S3 |
| `pages/Login.tsx` | 3-step Telegram wizard. | S4 |
| `components/StatusStrip.tsx` | Global live status (WS-driven). | S1–S3 |
| `components/QRModal.tsx` | M1. | M1 |
| `components/BackfillModal.tsx` | M2. | M2 |
| `lib/api.ts` | REST client (TanStack Query hooks). | — |
| `lib/ws.ts` | WebSocket connection, reconnect, event dispatch. | — |

---

## 3. Data model / DB schema (SQLite, WAL)

```sql
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- Telegram channels/groups seeded from dialogs, then user-managed.
CREATE TABLE IF NOT EXISTS channels (
  id            INTEGER PRIMARY KEY,      -- Telegram peer id
  username      TEXT,                     -- @handle, nullable
  title         TEXT NOT NULL,
  type          TEXT NOT NULL CHECK (type IN ('channel','group')),
  member_count  INTEGER,
  enabled       INTEGER NOT NULL DEFAULT 0,  -- 0/1
  last_scanned  INTEGER,                  -- unix seconds, nullable
  configs_found INTEGER NOT NULL DEFAULT 0,
  created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_channels_enabled ON channels(enabled);

-- Deduplicated proxies. identity = normalized fingerprint (FR-11, ECg-1).
CREATE TABLE IF NOT EXISTS proxies (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  identity      TEXT NOT NULL UNIQUE,     -- sha256 of normalized (proto+host+port+auth+transport+security)
  raw_uri       TEXT NOT NULL,            -- original config link, re-served in /sub
  protocol      TEXT NOT NULL CHECK (protocol IN ('vmess','vless','trojan','ss')),
  address       TEXT NOT NULL,
  port          INTEGER NOT NULL,
  remark        TEXT,
  transport     TEXT,                     -- ws|grpc|tcp|http…
  security      TEXT,                     -- tls|reality|xtls|none…
  status        TEXT NOT NULL DEFAULT 'untested'
                  CHECK (status IN ('untested','working','dead','blacklisted')),
  latency_ms    INTEGER,                  -- last stage-a result, nullable
  speed_kbps    INTEGER,                  -- stage-c result, nullable (FR-17)
  country_code  TEXT,                     -- ISO-2 or NULL on geo-miss (EC-10)
  pinned        INTEGER NOT NULL DEFAULT 0,
  first_channel INTEGER REFERENCES channels(id) ON DELETE SET NULL,  -- first-seen source (ECg-1)
  first_seen    INTEGER NOT NULL,
  last_tested   INTEGER,                  -- unix seconds, nullable
  fail_count    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_proxies_status  ON proxies(status);
CREATE INDEX IF NOT EXISTS idx_proxies_working ON proxies(status, pinned DESC, latency_ms ASC);
CREATE INDEX IF NOT EXISTS idx_proxies_country ON proxies(country_code);

-- Key/value settings (FR-31). One row per knob; typed on read.
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- Seeded defaults at startup if absent:
-- scan_interval_min=15, test_workers=20, connect_timeout_s=5,
-- probe_timeout_s=10, probe_url='https://www.gstatic.com/generate_204',
-- speed_url='https://speed.cloudflare.com/__down?bytes=10000000',
-- speedtest_top_n=10, live_forward_started_at=<unix>
```

Notes:
- `identity` is the dedup key (FR-11): computed by the parser, enforced by `UNIQUE`. Upsert on ingest — same config from a second channel is a no-op on identity, only bumps `channels.configs_found`.
- No separate `sources` join table at v1 — `first_channel` is enough for "source shows first-seen channel" (ECg-1). Add a join table only if backlog "which channels carry this proxy" is wanted.
- Session file (`session.session`) is Telethon-managed on disk, **not** in SQLite (NFR-2).
- `idx_proxies_working` is the covering index for S1's default query (status='working' ORDER BY pinned DESC, latency_ms ASC).

---

## 4. API contract

Base `http://{BIND_HOST}:8000` (default `127.0.0.1`, NFR-3; LAN opt-in §8). JSON. No auth (NFR-4). Errors: `{ "error": { "code": string, "message": string, "retry_after"?: number } }` with the HTTP status below.

### Auth / Telegram session (S4, F1, F5)

| Method | Path | Body / Query | 2xx | Errors |
|--------|------|--------------|-----|--------|
| GET | `/api/auth/status` | — | `200 {authenticated: bool, phone?: string}` | — |
| POST | `/api/auth/send-code` | `{phone}` | `200 {step: "code"\|"password"}` | `400 invalid_phone`; `429 flood_wait {retry_after}`; `503 telegram_unreachable` |
| POST | `/api/auth/verify-code` | `{code}` | `200 {step: "password"\|"done"}` | `400 invalid_code`; `401 code_expired`; `429 flood_wait`; `503 telegram_unreachable` |
| POST | `/api/auth/verify-password` | `{password}` | `200 {step: "done"}` | `400 wrong_password`; `429 flood_wait {retry_after}`; `503 telegram_unreachable` |
| POST | `/api/auth/logout` | — | `204` | — |

Serves FR-1, EC-1/2/3, AC-K1. `send-code`→`verify-code`→`verify-password` mirror S4 steps 1–3; `step:"done"` triggers frontend redirect to S1. `503 telegram_unreachable` = the MTProto connection could not be established at all (dead proxy/blocked network, bounded by `_CONNECT_TIMEOUT_S` in `telegram/client.py`); `status` never returns it — it answers `{authenticated:false}` so the guard lands on S4 and the login step reports the real error.

### Channels (S2, F1, F3)

| Method | Path | Body / Query | 2xx | Errors |
|--------|------|--------------|-----|--------|
| GET | `/api/channels` | — | `200 [{id,username,title,type,member_count,enabled,last_scanned,configs_found}]` | `401 no_session` |
| POST | `/api/channels/refresh` | — | `200 {added: number, channels: [...]}` | `401 no_session`; `429 flood_wait` |
| PATCH | `/api/channels/{id}` | `{enabled: bool}` | `200 {id, enabled}` | `401 no_session`; `404 not_found` |
| PATCH | `/api/channels/bulk` | `{channel_ids: int[], enabled: bool}` | `200 {updated: int[]}` | `401 no_session`; `404 not_found` |

Serves FR-2, FR-24, AC-K2. `refresh` = re-seed dialogs (existing rows/toggles untouched, FR-2). `bulk` = batch toggle enabled for N channels in one request (all-or-nothing on any missing id).

### Scans (S2, M2, F1, F3)

| Method | Path | Body / Query | 2xx | Errors |
|--------|------|--------------|-----|--------|
| POST | `/api/scan` | — | `202 {status: "started"\|"queued"}` | `401 no_session` |
| POST | `/api/backfill` | `{minutes: int}` | `202 {status: "started"\|"queued"}` | `400 invalid_minutes`; `401 no_session` |
| GET | `/api/scan/status` | — | `200 {state, channel?, tested, total, next_scan_at, flood_wait_until?}` | — |

Serves FR-4, FR-18, FR-20, ECg-5/6, AC-K3, AC-V7. `202 queued` is returned when the single-scan lock is held (FR-20). `scan/status` is the REST fallback for the status strip when WS is down (EC-8); `flood_wait_until` lets a freshly (re)connected client reconstruct the FloodWait banner countdown (EC-4) it would otherwise only learn from the transient `flood_wait` WS event.

### Proxies / pool (S1, M1, F2, F4)

| Method | Path | Body / Query | 2xx | Errors |
|--------|------|--------------|-----|--------|
| GET | `/api/proxies` | `?status=working&protocol=&country=&search=&sort=latency_ms&dir=asc` (all optional; default `status=working`) | `200 [{id,protocol,address,port,remark,transport,security,status,latency_ms,speed_kbps,country_code,pinned,first_channel_title,last_tested,raw_uri}]` | — |
| PATCH | `/api/proxies/{id}` | `{pinned?: bool, status?: "blacklisted"\|"untested"}` | `200 {id, pinned, status}` | `400 invalid_status`; `404 not_found` |
| POST | `/api/proxies/test` | `{proxy_ids: int[], mode: "latency"\|"speed"}` | `202 {status: "started"\|"queued"}` | `400 invalid_mode`; `404 not_found` |

`POST /api/proxies/test` (F4 manual test): reparse→test→persist the selected proxy ids (any status), scheduled on the single-scan lock behind a running scan (`queued`), results streamed back over the existing WS events (`proxy_upsert`/`proxy_remove`, plus the transient `proxy_testing` badge). All-or-nothing: any id not found → `404`, whole batch rejected before scheduling. `mode:"speed"` forces stage-c on the whole selected set (bypasses the `speedtest_top_n` gate).

Serves FR-25/26/27/28, AC-K4/K5/K7, AC-V2/3/4, ECg-2/3/7. Blacklist = `PATCH status:"blacklisted"` — the row leaves the working view immediately, a toast confirms; no undo (blacklisted proxies are reviewed in the Blacklisted filter view). Un-blacklisting there (F4 step 4) = `PATCH status:"untested"` → back into testing rotation. Only `blacklisted|untested` are accepted, else `400 invalid_status`. Pin = `PATCH pinned`. `raw_uri` is included so the frontend builds QR (M1) and copy (F2) without a round-trip. Reopen-after-close (AC-K7, ECg-7) is served by this GET reading persisted rows.

### Subscription output (S1, F1)

| Method | Path | Body / Query | 2xx | Errors |
|--------|------|--------------|-----|--------|
| GET | `/sub` | — | `200 text/plain` — base64 of newline-joined working `raw_uri`s (standard sub format) | — |
| GET | `/api/export` | `?format=txt` | `200 text/plain` (plain URIs) | — |

Serves FR-21/22, AC-K6. `/sub` is the URL pasted into v2rayNG; `/api/export` backs the S1 Export menu.

### Settings (S3, F-none)

| Method | Path | Body / Query | 2xx | Errors |
|--------|------|--------------|-----|--------|
| GET | `/api/settings` | — | `200 {scan_interval_min, test_workers, connect_timeout_s, probe_timeout_s, probe_url, speed_url, speedtest_top_n}` | — |
| PUT | `/api/settings` | full settings object | `200 {...saved}` | `400 validation {field, message}` |

Serves FR-31, VR-3..VR-9, AC-V6, EC-9. Applied from next cycle (FR-31).

### WebSocket (S1–S3 status strip + live table)

`ws://127.0.0.1:8000/ws` — server→client push, one connection. Message envelope `{type, payload}`:

| type | payload | Triggers UI |
|------|---------|-------------|
| `status` | `{state:"idle"\|"scanning"\|"testing"\|"revalidating"\|"backfilling", channel?, tested, total, next_scan_at}` — `tested`/`total` are re-based per phase: **channels read / channels to read** while `scanning`, **configs tested / configs to test** from `testing` on | Status strip text + countdown (FR-29, AC-V5) |
| `proxy_upsert` | one proxy row (same shape as GET item) | Row appears/updates live in S1 table (FR-25, AC-K3) |
| `proxy_remove` | `{id}` | Row drops from working view (revalidation dropped it, FR-19) |
| `proxy_testing` | `{ids: int[], testing: bool, mode?: "latency"\|"speed"}` | Transient "testing…" badge on the selected S1 rows during a manual test (F4); not persisted — cleared on completion, crash, or reconnect |
| `session_expired` | `{}` | Banner on S1–S3 (EC-5, F5) |
| `flood_wait` | `{retry_after}` | S2 banner countdown (EC-4, FR-6) |

On WS drop the frontend falls back to polling `GET /api/scan/status` + refetching `GET /api/proxies` (EC-8), and shows the "Live updates disconnected" banner.

---

## 5. Component hierarchy ↔ UX screen ids

```
App (router; guards on /api/auth/status)
├─ if !authenticated → Login (S4)
│    └─ 3-step wizard: PhoneStep → CodeStep → PasswordStep
└─ AppShell
   ├─ Sidebar (Proxies / Channels / Settings)
   ├─ StatusStrip (S1–S3, subscribes lib/ws.ts: status/session_expired/flood_wait)
   └─ <Outlet>
      ├─ Proxies (S1)
      │   ├─ SubscriptionBar  (GET /sub, /api/export)
      │   ├─ Toolbar          (search/filter/sort → GET /api/proxies params)
      │   ├─ BulkTestBar       (inline; shown when ≥1 row selected → Test latency / Speed test → POST /api/proxies/test)
      │   ├─ ProxyTable       (virtualized; selection column; proxy_upsert/proxy_remove/proxy_testing badge via WS)
      │   │   └─ RowActions   → Copy, QRModal (M1), Pin (PATCH), Blacklist (PATCH + toast)
      │   └─ EmptyStates      (ECg-2 / ECg-3)
      ├─ Channels (S2)
      │   ├─ ChannelActions   (Scan now → POST /api/scan; Backfill → BackfillModal M2; Refresh → POST /api/channels/refresh)
      │   ├─ ChannelTable     (PATCH /api/channels/{id} on toggle, selection checkboxes)
      │   └─ bulk action bar  (inline in Channels.tsx; PATCH /api/channels/bulk on Enable/Disable selected, shown when ≥1 selected)
      └─ Settings (S3)
          └─ SettingsForm     (GET/PUT /api/settings; inline validation VR-3..9)
```

---

## 6. Dependency graph (backend)

```
api/routes.py ─┬─► scheduler/loop.py ─┬─► telegram/client.py ─► (Telethon/MTProto)
               │                      ├─► parser/extract.py
               │                      ├─► testing/engine.py ─► testing/xray.py ─► (xray-core subprocess)
               │                      └─► pool/repo.py ─────► (SQLite)
               ├─► telegram/client.py            │
               ├─► pool/repo.py                  ├─► geo/lookup.py ─► (GeoLite2 mmdb)
               └─► api/events.py ◄───(publish)───┘
api/ws.py ─────► api/events.py (subscribe)
config.py ◄──── (all modules read settings via injected config)
```

Acyclic. `scheduler` is the orchestrator; `api` and `ws` are edges; `parser` and `geo` are leaf/pure. `events.py` decouples producers (scheduler/engine) from the WS consumer.

---

## 7. Error handling strategy

- **Trust boundary = the API layer.** All request bodies validated at `api/routes.py` (Pydantic models); validation failures → `400` with `{field, message}` (VR-1..9). This is the only place untrusted input enters.
- **Telegram errors** are caught in `telegram/client.py` and mapped: `FloodWaitError` → publish `flood_wait` event + sleep the given seconds + auto-resume (FR-6, EC-4); `AuthKeyError`/session invalid → publish `session_expired`, scheduler pauses (EC-5, F5). Login-step errors surface as typed API errors (EC-1/2/3). **A connect that cannot be established at all** (dead proxy / blocked MTProto) is bounded by `_CONNECT_TIMEOUT_S` in `_get_client()` and raised as `TelegramUnreachable` → `503 telegram_unreachable`, so a wedged `TelegramClient.connect()` (Telethon retries 5×, ~150 s against a timed-out proxy) can never hang an HTTP request; `GET /api/auth/status` deliberately degrades it to `authenticated:false` so the SPA guard renders S4 instead of parking on "Loading…". The frontend mirrors this with a hard per-request `AbortSignal.timeout` in `lib/api.ts` (`408 request_timeout`). **A stalled history read** is bounded the same way: `iter_history` wraps one `iter_messages` pass in `asyncio.wait_for(_HISTORY_TIMEOUT_S)` and raises `HistoryTimeout` after dropping the dead socket — otherwise a socket that connects but never answers holds the single-scan lock forever and every later `POST /api/scan` just reports `202 queued` while the UI shows an endless scan. The scheduler skips that channel and continues, but stops the channel loop after `_MAX_CONSECUTIVE_READ_TIMEOUTS` (3) in a row — a dead tunnel must not grind through every channel one timeout at a time; what was read still gets parsed/tested/persisted and the untouched channels keep their `last_scanned` for the next cycle. App-level logging is configured at INFO in `main.py`'s lifespan so scheduler/telegram/engine events actually appear in `docker logs`.
- **Test subprocess isolation** (FR-15, EC-6/7, NFR-7): every xray-core process is spawned with a deadline; on timeout it is hard-killed (`process.kill()`), its port freed, the config marked `dead`. One failing config never blocks the pool — the semaphore slot is released in a `finally`. Stage-b failure (connects, won't route) → `dead` (EC-7).
- **Scheduler resilience**: the loop wraps each cycle in try/except; an exception in one channel/config is logged and skipped, the cycle continues. The single-scan lock is always released in `finally` (FR-20). **The catch-up read is newest-first**: `iter_history` takes one `_HISTORY_LIMIT`-message page (100 = Telethon's own page size, one round-trip) starting from the channel's newest post and stops at `last_scanned`, which is why the watermark can honestly be stamped `now`. It used to read `reverse=True`+`offset_date`, i.e. the *oldest* messages in the window — a real channel with a Dec-7 marker returned Dec 7-8 messages while its newest post was Dec 28 — and then stamped `now` on top, so every cycle re-tested month-old dead configs and permanently skipped the live ones (the pool sat at 16.8k dead / 11 working with zero new identities). A 500-message limit also forced a 5-request chain that a lossy tunnel never finishes: measured `limit=100` → 100 messages in 0.6 s, `limit=500` → still hanging at 180 s. Backfill reads the same method with `oldest_first=True`, walking forward from its window start, because that path exists to surface deep history rather than the newest page. **Read order is yield-first** (`pool/repo.py::list_scan_order_channels`): channels that have produced a config before are read before channels that never have, least-recently-scanned first within each group. Id order (creation order) put the productive channels last — on a real 494-channel set only 90 had ever yielded a config and their median position in id order was #203, at 0.3-60 s per read, so a cycle spent ~2 h on noise before the first useful channel. Ordering changes nothing for a cycle that finishes; it decides what a cycle that cannot finish gets through, and the untried tail keeps its `last_scanned` for the next one.
- **A stalled channel is demoted, not just skipped**: `Scheduler._read_failures` (in-memory, per process) counts consecutive read timeouts per channel and `_run_scan_body` sorts the yield-first order by that count (stable, so ties keep the repo order). Without it the stall guard livelocks: the heaviest channels sort first, are also the ones that stall, `_MAX_CONSECUTIVE_READ_TIMEOUTS` aborts the cycle, and the next cycle opens on the exact same three — observed as a run of `scan_read_stalled consecutive=3 scanned_so_far=0` with one channel at 18 timeouts, i.e. cycles that read nothing at all. A completed read clears the channel's count, so demotion heals itself.
- **A first-channel stall is a transport fault, not scheduler logic**: the host tunnel's SOCKS inbounds are not equivalent. Measured on the same session and channel set, one inbound (`10808`) answered ~2 MTProto requests and then went silent forever (`Server closed the connection: 1024 bytes read on a total of 1100 expected bytes`; a reconnect on it took 155 s), while sibling inbounds served 29 of 30 real `GetHistory` reads at 0.67 s average. The same client, pointed at a healthy inbound, read all 494 channels in ~5 min and parsed 2197 configs in one cycle. Symptom to recognise: `telegram.iter_history_timeout` on the first few channels of every cycle while `get_me`/`get_dialogs` still answer in ~0.25 s. Check `TELEGRAM_PROXY` against the other inbounds before changing scan code.
- **DB**: WAL mode tolerates concurrent read (API) during write (scheduler). All writes go through `pool/repo.py`; upserts are idempotent (dedup), so a retried ingest is safe.
- **WebSocket**: server tolerates zero or dropped clients (broadcast is best-effort); client auto-reconnects with backoff and falls back to REST polling (EC-8).
- **Geo miss** (EC-10): `geo/lookup.py` returns `None` country → stored as NULL, rendered as neutral flag; never raises.
- **Settings save failure** (EC-9): PUT is transactional; on failure prior values stay; frontend shows retry toast.

---

## 8. Configuration strategy

Two tiers:

1. **Environment / deploy-time** (`config.py`, from env, set in `docker-compose.yml`): `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` (required, from my.telegram.org), `SESSION_PATH` (default `/secrets/session.session`), `DB_PATH` (default `/data/app.db`), `XRAY_BIN` (default bundled path), `GEOLITE_DB` (default bundled path), `BIND_HOST` (default `127.0.0.1`; set a LAN IP/`0.0.0.0` on a trusted network so phone clients can reach `/sub` — NFR-3), `PORT` (default 8000), `TELEGRAM_PROXY` (optional; routes the Telethon MTProto connection through a proxy when the host can't reach Telegram directly — URL form `socks5://[user:pass@]host:port`, also `socks4://`/`http://`; empty/unset = direct; `rdns` forced on so DNS resolves through the proxy; parsed in `telegram/client.py`, needs the `python-socks[asyncio]` dep; proxy creds never logged — only host:port at INFO — NFR-2). Because compose runs the container with **host networking** (see below), `TELEGRAM_PROXY` may point at a proxy the host already runs on loopback (`socks5://127.0.0.1:10808`); a bridged container cannot reach a host `127.0.0.1` listener at all. Secrets (`API_HASH`, session) never logged, never returned by any endpoint (NFR-2).
2. **Runtime / user-tunable** (`settings` table, S3, FR-31): scan_interval_min, test_workers, connect_timeout_s, probe_timeout_s, probe_url (latency probe — empty-body 204 endpoint), speed_url (stage-c download target — a real sized payload, distinct from probe_url), speedtest_top_n. Read fresh at the start of each scheduler cycle so a saved change applies next cycle (AC-V6). Defaults seeded on first startup (§3).

**Local dev:** copy `.env.example` → `.env` (repo root, git-ignored) and fill in `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` from my.telegram.org. `config.py` autoloads the repo-root `.env` at import time (anchored to the file path, cwd-independent; a real exported env var overrides the file). In Docker the same keys are injected by compose and no `.env` exists in the image.

Docker Compose bundles: backend image (Python + xray-core binary + GeoLite2-Country.mmdb baked in), built frontend static assets served by the backend. Volumes: `./data` (SQLite), `./secrets` (session file, host-side chmod 600). The service runs with **`network_mode: host`**, not a published port: with host networking `BIND_HOST`/`PORT` from `.env` bind the host's own interface directly (default `127.0.0.1:8000`; LAN opt-in for phone access to `/sub`), and — the reason for the choice — a Telegram proxy listening on the host's loopback (`TELEGRAM_PROXY=socks5://127.0.0.1:<port>`) is reachable from the container. A bridged container cannot reach host loopback, so `host.docker.internal` to a `127.0.0.1`-bound proxy just times out (every Telegram connect then fails and `/api/auth/status` hangs the SPA on "Loading…").

---

## 9. Committed decisions (no alternatives left open)

- **Single backend service** serves both API and built frontend static assets (FastAPI `StaticFiles`). No nginx sidecar in v1 — one container, localhost by default (LAN bind opt-in, §8), no TLS termination needed.
- **SQLite, no migration framework.** Idempotent `CREATE TABLE IF NOT EXISTS` at startup + additive-only schema changes. Revisit if/when multi-user (backlog) demands it.
- **One WebSocket, server-push only.** No client→server WS messages; all commands go over REST. Simpler reconnect, clear REST fallback.
- **Dedup by content identity** (sha256 of normalized tuple), enforced at the DB via `UNIQUE(identity)`, computed in the pure parser. No fuzzy matching.
- **Settings as a KV table**, typed on read, not a one-row wide table — lets backlog knobs be added without schema change.
- **`raw_uri` stored and re-served verbatim** in `/sub` and row QR/copy — the app never rewrites configs (it only aggregates + tests, per SPEC out-of-scope).

---

## 10. Traceability — kernel journey (F1) through the contract

| F1 step (UX) | Serving contract |
|--------------|------------------|
| Open app, no session → S4 | `GET /api/auth/status` → `authenticated:false` |
| Enter phone → code → 2FA | `POST /api/auth/send-code` → `verify-code` → `verify-password` |
| Land on S1 | `GET /api/proxies?status=working` (empty) |
| Channels auto-seed on S2 | `GET /api/channels` (seeded on first login) |
| Enable 3 channels | `PATCH /api/channels/{id} {enabled:true}` ×3 |
| Scan now | `POST /api/scan` → `202 started` |
| See parsing then testing X/Y | WS `status` events (`scanning`→`testing`) |
| Working proxies stream into table | WS `proxy_upsert` events |
| Copy subscription URL, connect client | `GET /sub` |
| Close app; scheduler keeps working | `scheduler/loop.py` periodic scan + revalidation (FR-19), no client needed |
| Reopen later; pool persisted & fresher | `GET /api/proxies` reads persisted rows; drops served earlier via WS `proxy_remove` while open |

Every kernel step has a named serving call. Secondary flows: F2 (QR/copy) → `GET /api/proxies` supplies `raw_uri`; F3 (backfill) → `POST /api/channels/refresh` + `POST /api/backfill`; F4 (curate) → `PATCH /api/proxies/{id}`, manual test → `POST /api/proxies/test`; F5 (session recovery) → WS `session_expired` + auth endpoints.
