# PLAN — Proxy Pool Dashboard (v1)

Implementation plan in ordered chunks. Derived from PRD.md + ARCHITECTURE.md + UX.md + DESIGN.md.
FR/AC/EC/VR ids reference PRD.md; S/M/F ids reference UX.md; module paths reference FILE_STRUCTURE.md.

**Milestone A is the WALKING SKELETON**: the thinnest *real* end-to-end slice that makes the
kernel journey (F1 steps 1–8) pass in the running app. Ugly is fine — fake is not. Every proxy
in the table is one that a real `xray-core` subprocess connected to and probed. Later milestones
deepen it (live push, scheduler, geo, curation, settings, backfill, packaging).

Rules for every chunk: **max ~300 lines of new code**, falsifiable acceptance, explicit non-goals.
Do NOT build ahead of the current chunk. Do NOT stub what a later chunk owns unless the chunk says so.

---

## Milestone A — Walking skeleton (kernel end-to-end, ugly-but-real)

### Chunk A1 — Backend skeleton + DB + config
**Files:** `backend/app/main.py`, `backend/app/config.py`, `backend/app/db.py`, `backend/app/pool/repo.py`, `backend/app/pool/schema.sql`, `backend/pyproject.toml`, `backend/app/__init__.py` (+ package `__init__.py`s).
**Requirements**
- FastAPI app on `BIND_HOST`/`PORT` (defaults `127.0.0.1:8000`, NFR-3). Env loaded in `config.py` per ARCHITECTURE §8 (two tiers: env + settings table).
- `db.py`: open SQLite (`DB_PATH`), `PRAGMA journal_mode=WAL; foreign_keys=ON`; run `schema.sql` idempotently at startup (all `CREATE TABLE IF NOT EXISTS` from ARCHITECTURE §3). Seed default settings rows if absent.
- `pool/repo.py`: connection accessor + typed getters/setters for `settings`; stub `list_proxies()`/`list_channels()` returning `[]`. All SQL lives here (boundary rule, ARCHITECTURE §2).
- `GET /api/health` → `{ok:true}`.
**Acceptance**
- Fresh start creates `app.db` with all tables and seeded settings (verify: query `settings` returns 7 keys).
- Restart does not error or duplicate seed rows.
- `GET /api/health` returns 200.
**Not doing:** no Telegram, no routes beyond health, no static mount yet.

### Chunk A2 — Frontend skeleton + shell, served by backend
**Files:** `frontend/*` scaffold (`package.json`, `vite.config.ts`, `tsconfig.json`, `postcss.config.js`, `components.json`, `index.html`, `tailwind.config.ts`, `src/main.tsx`, `src/App.tsx`, `src/globals.css`, `src/lib/api.ts`, `src/components/AppShell.tsx`, `src/components/Sidebar.tsx`, `src/pages/{Proxies,Channels,Settings,Login}.tsx` empty); backend `main.py` StaticFiles mount.
**Requirements**
- Vite + React 18 + TS + Tailwind + shadcn/ui initialized. Import DESIGN.md token layer into `globals.css` (this is the token source of truth — see DESIGN.md SINGLE-SOURCE RULE). Fonts (Geist/Geist Mono) self-hosted per DESIGN.md.
- Router: `/` → Proxies (S1), `/channels` (S2), `/settings` (S3), `/login` (S4). AppShell = Sidebar + StatusStrip slot + `<Outlet>`; Login renders without shell.
- `lib/api.ts`: typed fetch wrapper + TanStack Query client. `GET /api/health` wired to prove connectivity.
- Backend serves built assets from `frontend/dist` via `StaticFiles` (ARCHITECTURE §9), SPA fallback to `index.html`.
**Acceptance**
- `npm run build` then hitting `http://127.0.0.1:8000/` renders the shell with sidebar and dark theme tokens applied.
- Navigating sidebar switches routes; unknown route serves the SPA (no 404 HTML).
**Not doing:** no real page content, no WS, no auth guard yet (stub: always show shell).

### Chunk A3 — Telegram auth (real Telethon) + Login wizard S4
**Files:** `backend/app/telegram/client.py`, `backend/app/api/routes.py` (auth block), `backend/app/api/models.py` (Pydantic), `frontend/src/pages/Login.tsx`, `frontend/src/lib/api.ts` (auth hooks), App auth guard.
**Requirements**
- `telegram/client.py`: own a single Telethon client; `SESSION_PATH` (chmod 600 host-side, NFR-2). Login flow: `send_code(phone)` → `verify_code(code)` → `verify_password(pw)`; persist session; `is_authenticated()`. FloodWait mapped (FR-6) — return typed error with `retry_after`.
- Auth routes exactly per ARCHITECTURE §4 (`/api/auth/status|send-code|verify-code|verify-password|logout`). Request bodies validated in `api/models.py` (VR-1, VR-2).
- S4: 3-step wizard (PhoneStep→CodeStep→PasswordStep), one field + one primary button each, inline errors (EC-1/2/3), field retains value. App guard: `GET /api/auth/status` → unauth routes to S4, else shell.
**Acceptance (AC-K1)**
- No session → app shows S4. Completing phone→code(→2FA) lands on S1. **Restart backend → no re-login** (session reused).
- Wrong code → inline "Invalid code", field keeps value. FloodWait → inline countdown.
**Not doing:** no channel seeding yet (next chunk); phone-prefill-on-relogin deferred to F5 chunk (C5).

### Chunk A4 — Channels: seed dialogs + toggle (S2)
**Files:** `telegram/client.py` (`list_dialogs`), `pool/repo.py` (channels upsert/list/patch), `api/routes.py` (channels block), `frontend/src/pages/Channels.tsx`, `frontend/src/lib/api.ts`.
**Requirements**
- On first successful login and on `POST /api/channels/refresh`, seed `channels` from account dialogs (channels+groups); existing rows/toggles untouched on refresh (FR-2). Serial per account (FR-7).
- Routes: `GET /api/channels`, `POST /api/channels/refresh`, `PATCH /api/channels/{id} {enabled}` per contract.
- S2: header actions (Refresh dialogs; Scan/Backfill buttons present but Scan wired next chunk, Backfill disabled until C5), channel table (checkbox, title/@username, type, members, last-scan, configs-found). Toggle saves immediately (FR-24). Empty states: seeding spinner, no-dialogs (ECg-4).
**Acceptance (AC-K2)**
- After login, S2 lists dialogs without manual entry. Toggling a checkbox persists (reload keeps state). Refresh adds new dialogs, leaves existing toggles unchanged.
**Not doing:** no scan trigger yet; no search/sort on channels beyond enabled-only toggle (S2 search + sortable headers land in C2).

### Chunk A5 — Config parser (pure)
**Files:** `backend/app/parser/extract.py`, `backend/app/parser/models.py`, `backend/tests/test_parser.py`, `backend/tests/conftest.py` (fixtures: sample configs).
**Requirements**
- Pure functions (no network/DB/subprocess): `extract_configs(text) -> list[ParsedConfig]`. Handle `vmess://` (base64 JSON), `vless://`, `trojan://`, `ss://` (both plain and SIP002); decode base64 subscription blobs and recurse (FR-8/9). Full transport/security matrix parsed without discarding unclassifiable configs (FR-10) — unknown fields preserved on `raw_uri`.
- `identity`: sha256 of normalized tuple (proto+host+port+auth+transport+security) → dedup key (FR-11).
- `raw_uri` retained verbatim (re-served in `/sub`, ARCHITECTURE §9).
**Acceptance (unit, AC-K8 groundwork)**
- Test corpus of real-world configs across all 4 protocols + a base64 blob parses to expected count; two textually-different links for the same endpoint produce the **same** identity; a malformed link is skipped without raising.
**Not doing:** no proxy testing (engine owns that), no DB write. Parser stays leaf/pure (ARCHITECTURE §6).

### Chunk A6 — Test engine + xray runner
**Files:** `backend/app/testing/xray.py`, `backend/app/testing/engine.py`, `backend/tests/test_engine.py`.
**Requirements**
- `xray.py`: render an xray-core JSON inbound(socks/local port)+outbound for a `ParsedConfig`; allocate a free local port; spawn `XRAY_BIN` subprocess; hard-kill + free port. No business logic.
- `engine.py`: `asyncio.Semaphore(N)` bounded pool (N from settings, default per ARCHITECTURE §3). Per config: stage-a connectivity+latency (record resolved server IP for later geo, NFR-9), stage-b HTTP probe via the local proxy to `probe_url`; both pass → `working`, else `dead` (FR-13/14). Timeout + hard kill; semaphore released in `finally` (FR-15, EC-6/7, NFR-7). Returns `TestResult`.
**Acceptance (AC-K9 groundwork)**
- Given a known-good config, engine returns `working` with a latency int. Given a config to an unroutable host, returns `dead` (stage-b fail). A config engineered to hang is killed at timeout and returned `dead`; other concurrent tests complete.
**Not doing:** no stage-c speed test (C4), no persistence (scheduler owns), no geo call.

### Chunk A7 — Manual scan orchestration + pool table + /sub (S1)
**Files:** `backend/app/scheduler/loop.py` (manual scan path only), `pool/repo.py` (proxy upsert/list, dedup), `api/routes.py` (scan, proxies, /sub, export blocks), `frontend/src/pages/Proxies.tsx`, `frontend/src/components/SubscriptionBar.tsx`, `frontend/src/lib/api.ts`.
**Requirements**
- `scheduler/loop.py`: `run_scan()` acquires the global single-scan lock (FR-20); per enabled channel read history since `last_scanned` → `parser` → `engine` → `repo` dedup upsert; update `last_scanned`, `configs_found`. Only the scheduler orchestrates parse→test→persist (ARCHITECTURE §2). Second concurrent request → `202 queued` / no-op.
- Routes: `POST /api/scan`, `GET /api/scan/status` (poll shape), `GET /api/proxies?status=working` (default), `GET /sub` (base64 sub format), `GET /api/export?format=txt`.
- S1: SubscriptionBar (URL as mono text, Copy → toast, Export menu), plain proxy table (status dot, protocol, address:port, remark, latency ms — mono/tabular per DESIGN.md), polled every few seconds during/after scan; a plain polled status line above the table (text from `GET /api/scan/status`: idle / scanning / testing X/Y) stands in until StatusStrip (B1). Empty states ECg-2 (no channels) / ECg-3 (0 working).
**Acceptance (DEMO GATE 1 — see below).**
**Not doing:** no WS (poll only here), no scheduler timer (B2), no geo/filters/row-actions/pin/blacklist (Milestone C). Keep table read-only.

### ▶ DEMO GATE 1 — Kernel walking skeleton
Walk **F1 steps 1–8** in the running app (real Telegram account, real xray, real client):
1. Fresh app, no session → **S4**; complete phone→code(→2FA) → land **S1** (AC-K1). Restart backend → still logged in.
2. S1 empty → Manage channels → **S2** auto-seeded (AC-K2); enable 3 channels.
3. **Scan now** → S1's polled status line shows scanning then testing X/Y advancing (AC-K3, via poll).
4. Working proxies appear in the table; **every row passed stage-a+b** (AC-K4); each shows latency ms (AC-K5).
5. Same config from two enabled channels → exactly one row (AC-K8).
6. A hang-prone config does not stall the run; ends `dead`; run completes (AC-K9).
7. **Copy** sub URL → open it → subscription payload of working proxies → paste into v2rayNG (phone reaches `/sub` via `BIND_HOST` LAN bind, NFR-3) → **connects** (AC-K6).
**Observe:** at least one working, connectable proxy served via `/sub`. If any step fails, fix before Milestone B.

---

## Milestone B — Live push + scheduler (kernel completion)

### Chunk B1 — WebSocket + events + StatusStrip live
**Files:** `backend/app/api/events.py`, `backend/app/api/ws.py`, `frontend/src/lib/ws.ts`, `frontend/src/components/StatusStrip.tsx`, `frontend/src/components/Banner.tsx` (WS-lost banner; reused by C5), wire into `scheduler/loop.py` and `Proxies.tsx`.
**Requirements**
- `events.py`: in-process `asyncio.Queue` fan-out pub/sub. `ws.py`: single `/ws` endpoint, server→push only (ARCHITECTURE §9), broadcasts `status` / `proxy_upsert` / `proxy_remove` (envelope per §4). Best-effort broadcast (tolerates 0/dropped clients).
- Scheduler/engine publish `status` (state, channel, tested, total, next_scan_at) and `proxy_upsert` as each proxy resolves.
- `lib/ws.ts`: connect + auto-reconnect w/ backoff + dispatch. StatusStrip renders live activity + working count + the DESIGN.md signature (pulse dot + hairline scan wire while active). Table applies `proxy_upsert` live. On WS drop → REST fallback (poll `scan/status` + refetch `proxies`) + "Live updates disconnected" banner (EC-8).
**Acceptance**
- During a scan, StatusStrip shows `Testing X/Y` advancing and rows stream in live (AC-K3 via WS). Kill the WS → banner appears, table still updates via poll, reconnects automatically.
**Not doing:** no session_expired/flood_wait events yet (C5).

### Chunk B2 — Scheduler loop + revalidation + live-forward
**Files:** `scheduler/loop.py` (periodic loop + revalidation + live-forward handler), `telegram/client.py` (live-forward event handler), `api/routes.py` (`scan/status` next_scan_at).
**Requirements**
- Periodic loop: every `scan_interval_min` (read fresh each cycle, AC-V6/FR-31) acquire lock → per-channel catch-up read since `last_scanned` → then **revalidate working set** (re-test working proxies), drop failures (`proxy_remove`, FR-19). Never full-retest whole history.
- Live-forward: Telethon new-message handler on enabled channels → parse → test → upsert (FR-3, FR-18).
- `next_scan_at` surfaced in status (countdown, FR-29 groundwork).
**Acceptance (DEMO GATE 2).**
**Not doing:** no backfill (C5); no speed test.

### ▶ DEMO GATE 2 — Kernel persistence & live
1. With a working pool, **close the browser tab** for longer than one scan interval; reopen → S1 shows a pool that changed (≥1 added or dropped) without a manual scan (AC-K7, ECg-7).
2. StatusStrip shows a next-scan countdown decreasing to zero → a scan fires (FR-29 groundwork).
3. Revalidation drops a now-dead proxy live (row disappears, `proxy_remove`).
**Observe:** the scheduler runs unattended and the persisted pool survives restart.

---

## Milestone C — v1 depth

### Chunk C1 — Geo lookup + flag column
**Files:** `backend/app/geo/lookup.py`, wire into `engine.py`/`repo.py`, `Proxies.tsx` table.
**Requirements**
- `geo/lookup.py`: `ip → country_code` via bundled GeoLite2 mmdb, cached; miss → `None` (EC-10), never raises. IP is the one resolved during stage-a (no separate DNS, NFR-9).
- Store `country_code`; table renders flag+code column; miss → neutral placeholder flag (ECg-8).
**Acceptance (AC-V2):** each working row shows flag+code; a geo-miss row shows neutral placeholder and is still listed.
**Not doing:** no external geo API.

### Chunk C2 — Table full control: search/filter/sort/virtualize + row copy/QR/pin
**Files:** `Proxies.tsx`, `frontend/src/components/{ProxyTable,Toolbar,RowActions,QRModal}.tsx`, `frontend/src/lib/format.ts`, `Channels.tsx`, `frontend/src/components/ChannelTable.tsx`, `api/routes.py` (proxies query params, PATCH pinned), `pool/repo.py`.
**Requirements**
- `GET /api/proxies` honors `status/protocol/country/search/sort/dir` (contract). Virtualized table (NFR-5, ≥ several hundred rows). Toolbar: search, protocol/country/status filters, pinned-only toggle, columns menu. Every column header sortable; default latency asc, pinned float top.
- Complete S1 columns per UX: add source channel (`first_channel_title`) and last-tested relative time (`lib/format.ts`).
- S2: client-side search + sortable title / last-scanned / configs-found headers (UX S2).
- RowActions (hover-revealed): Copy URI (toast), QR → M1 (`QRModal`, scannable, Esc/outside closes), Pin → `PATCH {pinned}` (floats top, survives re-sort). `raw_uri` from the GET (no round-trip).
**Acceptance (AC-V3, AC-V4 partial):** search narrows rows; each header sorts; each filter changes the set; source-channel + last-tested columns render; S2 search narrows channels and its headers sort; Copy→clipboard+toast; QR shows scannable code; Pin floats+persists across re-sort.
**Not doing:** blacklist (C3).

### Chunk C3 — Blacklist + status views
**Files:** `RowActions.tsx`, `Toolbar.tsx` (status filter), `api/routes.py` (PATCH status semantics), `pool/repo.py`.
**Requirements**
- Blacklist = `PATCH status:"blacklisted"` → row leaves working view immediately, confirm toast (`--dur-toast`), no confirm modal, no undo (FR-27/28). Un-blacklist from Blacklisted filter view = `PATCH status:"untested"` → back into rotation. PATCH accepts only `blacklisted|untested`, else `400` (ARCHITECTURE §4).
**Acceptance (AC-V4 remainder):** blacklist removes row instantly with toast; Blacklisted filter lists it; un-blacklisting there returns it to testing.
**Not doing:** nothing new server-side beyond PATCH semantics.

### Chunk C4 — Settings (S3) + validation + speed-test stage-c
**Files:** `frontend/src/pages/Settings.tsx`, `frontend/src/components/SettingsForm.tsx`, `api/routes.py` (settings GET/PUT), `api/models.py` (VR-3..9), `testing/engine.py` (stage-c), `scheduler/loop.py` (apply top-N).
**Requirements**
- S3: single grouped form (Scanning/Testing), placeholders show defaults, inline validation w/ range hints, Save enabled only when dirty, toast confirm, apply next cycle (FR-31). `GET/PUT /api/settings`; PUT validates VR-3..9, transactional, `400 {field,message}`, Save blocked while invalid (VR-9), save-fail toast keeps prior values (EC-9).
- Engine stage-c: after latency, top-N lowest-latency working proxies get an optional speed test; record `speed_kbps`; N=0 disables (FR-17, VR-7). Table shows speed or "—".
**Acceptance (AC-V1, AC-V6):** changing Parallel test workers + save → next scan uses new value (observable in counts/timing); Save disabled while any field invalid. With top-N=k>0, at most k rows show a speed value, rest "—".
**Not doing:** speed as a global sortable metric (backlog).

### Chunk C5 — Backfill (M2) + FloodWait & session-expiry recovery (F5)
**Files:** `frontend/src/components/BackfillModal.tsx`, `Channels.tsx` (wire Backfill), `api/routes.py` (`/api/backfill`), `scheduler/loop.py` (backfill path + queue), `api/ws.py`/`events.py` (`session_expired`, `flood_wait`), banners on S1–S3, `Login.tsx` (phone prefill on relogin).
**Requirements**
- M2: minutes field (default 60, VR-8 1–10080), note, Start; if a scan runs button reads **Queue backfill** (ECg-6). `POST /api/backfill {minutes}` → `202 started|queued`; runs after current scan (single-scan lock). Backfill covers all enabled channels; dedup makes re-reads no-ops.
- `flood_wait` event → S2 banner countdown, auto-resume (EC-4, FR-6). `session_expired` event → banner on S1–S3, pool+/sub keep serving, scheduler paused; Re-login → S4 (phone prefilled) → resume (EC-5, F5).
**Acceptance (AC-V7 + DEMO GATE 3):** backfill over N minutes surfaces older-than-live-forward configs after testing; FloodWait shows countdown and auto-resumes; session-expiry banner + re-login resumes scheduler.

### Chunk C6 — Packaging (Docker)
**Files:** `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`, `.dockerignore`, `README.md`, `assets/` (xray-core binary, GeoLite2-Country.mmdb).
**Requirements**
- Image: Python 3.12 + `assets/` xray-core + GeoLite2 baked in; frontend built at image build and served by the backend (NFR-8, ARCHITECTURE §8/§9).
- Compose: one service; ports published to `BIND_HOST` (default `127.0.0.1`; LAN opt-in documented in README + `.env.example` for phone access to `/sub`, NFR-3); volumes `./data`, `./secrets` (chmod 600 noted).
- `.gitignore`: `secrets/`, `*.session`, `data/`, `.env`, `node_modules`, `dist`.
- README: my.telegram.org creds, `docker compose up`, LAN-bind instructions.
**Acceptance**
- Fresh clone + `.env` → `docker compose up` → app on `127.0.0.1:8000`; login, then container restart → session + pool persist (volumes). With `BIND_HOST` set to a LAN IP, `/sub` reachable from a phone on that network (AC-K6 walkable in v2rayNG).
**Not doing:** no TLS, no public hosting, no multi-arch builds.

### ▶ DEMO GATE 3 — v1 exit bar
Verify **AC-V1…AC-V7** end to end against the compose-packaged app (C6): speed-test top-N, country flags (+geo-miss placeholder), search/filter/sort, row copy/QR/pin/blacklist+restore, live next-scan countdown, settings governing a scan, backfill surfacing old configs. Plus a full re-walk of DEMO GATE 1 to confirm no kernel regression.

---

## Chunk dependency order
A1 → A2 → A3 → A4 → (A5 ∥ A6) → A7 → **GATE 1** → B1 → B2 → **GATE 2** → C1 → C2 → C3 → C4 → C5 → C6 → **GATE 3**.
A5 and A6 are independent (pure parser vs engine) and may be built in parallel before A7 joins them.
