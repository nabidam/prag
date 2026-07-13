# TASKS — Proxy Pool Dashboard (v1)

Phase 4 output. Splits PLAN.md into small, isolated, sequential tasks — one implementation
prompt each (~50–300 lines of new code). Task ids are fresh for this cycle (`specs/001-core/`).

Conventions:
- **AC = acceptance criteria** are observable behaviors in the running app (or a test that drives
  one). "Compiles / type-checks / renders" are gates, never the criterion.
- **Context pack** files are *hints* predicted before code exists — the implementation session
  verifies against real files. "ARCH §N" = ARCHITECTURE.md section. "S#/M#/F#" = UX.md ids.
- FR/AC/EC/VR/NFR ids reference PRD.md; chunk ids (A1…) reference PLAN.md.
- Walking-skeleton tasks (Milestone A, T0–T13) come first and may not be reordered after feature
  tasks. Demo-gate tasks (T14, T20, T31) are explicit and never deleted.

Dependency order (mirrors PLAN §"Chunk dependency order"):
T0→T1→T2→T3→T4→T5→T6→T7→(T8 ∥ T9→T10)→T11→T12→T13→**T14 GATE 1**→T15→T16→T17→**T18 GATE 2**
→T19→(T20 backend→T21 fe→T22 fe)→T23→T24→T25→T26→T27→T28→**T29 GATE 3**.
T8 (pure parser) and the T9→T10 engine pair are independent and may be built in parallel before T11.

---

## Milestone A — Walking skeleton (kernel end-to-end, ugly-but-real)

### T0 — Backend scaffold + DB + config + health  *(chunk A1; Task 0 scaffold)*
- **Status:** DONE
- **Objective:** A runnable FastAPI process that idempotently creates the SQLite schema, seeds
  default settings, and answers a health check. No feature logic.
- **Inputs:** ARCH §3 schema, §8 config tiers, FILE_STRUCTURE backend tree.
- **Outputs:** importable `backend/app` package; `app.db` created on first run.
- **Dependencies:** none.
- **Files (create):** `backend/pyproject.toml`, `backend/app/__init__.py`, `backend/app/main.py`,
  `backend/app/config.py`, `backend/app/db.py`, `backend/app/pool/__init__.py`,
  `backend/app/pool/repo.py`, `backend/app/pool/schema.sql`, plus empty package `__init__.py`s for
  `telegram/ parser/ testing/ scheduler/ geo/ api/`, and `backend/tests/__init__.py`,
  `backend/tests/conftest.py` (temp-db fixture).
- **AC (observable):**
  - Fresh start creates `app.db` with all ARCH §3 tables; querying `settings` returns the 7 seeded
    keys (scan_interval_min, test_workers, connect_timeout_s, probe_timeout_s, probe_url,
    speedtest_top_n, live_forward_started_at).
  - Restarting the process does not error and does not duplicate seed rows (count stays 7).
  - `GET /api/health` returns `200 {ok:true}`.
- **Difficulty:** M.
- **Context pack:** PLAN A1 · ARCH §2 (boundary rule: all SQL in `repo.py`), §3, §8 · FILE_STRUCTURE
  backend section · CONVENTIONS.md. Backend-only — no UX/DESIGN.
- **Not doing:** no Telegram, no routes beyond health, no static mount.

### T1 — Frontend scaffold + design tokens + backend static serve  *(chunk A2, part 1)*
- **Status:** DONE
- **Objective:** A Vite+React+TS+Tailwind+shadcn app that builds to `frontend/dist`, is served by
  the backend, and applies DESIGN.md dark tokens. Blank page is fine.
- **Inputs:** DESIGN.md token layer (SINGLE-SOURCE RULE), ARCH §9 static-serve decision.
- **Outputs:** `frontend/dist` served at `http://127.0.0.1:8000/`.
- **Dependencies:** T0.
- **Files (create):** `frontend/package.json`, `frontend/vite.config.ts`, `frontend/tsconfig.json`,
  `frontend/postcss.config.js`, `frontend/tailwind.config.ts`, `frontend/components.json`,
  `frontend/index.html`, `frontend/src/main.tsx`, `frontend/src/App.tsx`,
  `frontend/src/globals.css` (token source of truth), `frontend/src/fonts/` (Geist/Geist Mono
  woff2). **Modify:** `backend/app/main.py` (StaticFiles mount + SPA fallback).
- **AC (observable):**
  - `npm run build` then loading `http://127.0.0.1:8000/` shows a page with DESIGN.md dark-theme
    tokens applied (background/foreground colors, Geist font active — inspect computed styles).
  - An unknown route (e.g. `/nope`) serves the SPA `index.html`, not a 404 HTML page.
- **Difficulty:** M.
- **Context pack:** PLAN A2 · ARCH §9 · **DESIGN.md** (full — token layer + fonts) · FILE_STRUCTURE
  frontend section + "Token source of truth" note.
- **Not doing:** no router, no pages, no API calls yet.

### T2 — Router + AppShell + Sidebar + api client + health probe  *(chunk A2, part 2)*
- **Status:** DONE
- **Objective:** The app shell (sidebar + status-strip slot + outlet) with client-side routing and
  a typed fetch/Query layer proving backend connectivity.
- **Inputs:** ARCH §5 component hierarchy, §4 health, UX global sidebar.
- **Outputs:** navigable shell; `lib/api.ts` + TanStack Query wired.
- **Dependencies:** T1.
- **Files (create):** `frontend/src/lib/api.ts`, `frontend/src/lib/types.ts`,
  `frontend/src/components/AppShell.tsx`, `frontend/src/components/Sidebar.tsx`,
  `frontend/src/pages/{Proxies,Channels,Settings,Login}.tsx` (empty placeholders). **Modify:**
  `frontend/src/main.tsx` (router + QueryClientProvider), `frontend/src/App.tsx` (route table).
- **AC (observable):**
  - Routes resolve: `/`→Proxies, `/channels`→Channels, `/settings`→Settings, `/login`→Login;
    clicking sidebar items switches the visible page without a full reload.
  - Login renders without the shell; the other three render inside AppShell (sidebar visible).
  - The health query fires and succeeds on load (Network shows `GET /api/health` 200; a visible
    "connected" indicator or absence of an error state proves it).
- **Difficulty:** S.
- **Context pack:** PLAN A2 · ARCH §4 (health), §5 · UX §1 (global sidebar) · DESIGN.md · S1–S4 ids
  (placeholders only).
- **Not doing:** no auth guard (stub: always show shell), no page content, no WS.

### T3 — Telegram client: real Telethon login flow  *(chunk A3, part 1)*
- **Status:** DONE (real-login ACs deferred to DEMO GATE 1)
- **Objective:** A single owned Telethon client that performs phone→code→2FA login, persists the
  session, and reports auth status; FloodWait mapped to a typed error.
- **Inputs:** ARCH §2 (telegram boundary), §7 (error mapping), §8 (`SESSION_PATH`), FR-1/6, NFR-2.
- **Outputs:** `telegram/client.py` service object on app state.
- **Dependencies:** T0.
- **Files (create):** `backend/app/telegram/client.py`. **Modify:** `backend/app/main.py` (construct
  client in lifespan, hold on app state), `backend/app/config.py` (api id/hash, session path).
- **AC (observable):**
  - `send_code(phone)` triggers a real Telegram code send; `verify_code`/`verify_password` complete
    a login and write a session file at `SESSION_PATH` (chmod 600 host-side).
  - After a successful login, restarting the process and calling `is_authenticated()` returns true
    with **no re-login** (session reused).
  - A rapid re-send that trips FloodWait returns a typed error carrying `retry_after` (not an
    unhandled exception).
- **Difficulty:** L.
- **Context pack:** PLAN A3 · ARCH §2 (telegram row + boundary rule), §7 (Telegram errors), §8 ·
  FR-1/6, NFR-2 · CONVENTIONS.md. Backend-only.
- **Not doing:** no routes yet (T4), no dialog seeding (T6), no phone-prefill-on-relogin (T27).

### T4 — Auth routes + Pydantic models  *(chunk A3, part 2)*
- **Status:** DONE
- **Objective:** The `/api/auth/*` REST surface exactly per contract, delegating to the telegram
  service, with request-body validation at the trust boundary.
- **Inputs:** ARCH §4 auth table, §7 (trust boundary), VR-1/VR-2, EC-1/2/3.
- **Outputs:** working auth endpoints returning the contract's step shapes/errors.
- **Dependencies:** T3.
- **Files (create):** `backend/app/api/routes.py` (auth block), `backend/app/api/models.py`
  (auth Pydantic models). **Modify:** `backend/app/main.py` (include router).
- **AC (observable):**
  - `GET /api/auth/status` returns `{authenticated:false}` with no session, `{authenticated:true,
    phone}` after login.
  - `POST /api/auth/send-code {phone}` → `200 {step:"code"|"password"}`; an invalid phone → `400
    invalid_phone`; a wrong code → `400 invalid_code`; FloodWait → `429 {retry_after}`.
  - `POST /api/auth/logout` → `204` and status flips to `authenticated:false`.
- **Difficulty:** M.
- **Context pack:** PLAN A3 · ARCH §4 (auth), §7 (trust boundary) · VR-1/2, EC-1/2/3 · `telegram/client.py`
  (from T3). Backend-only.
- **Not doing:** no channel seeding; no frontend.

### T5 — Login wizard S4 + auth guard  *(chunk A3, part 3)*
- **Status:** DONE (real login+session-reuse verified at GATE 1; guard+error-states headless-verified)
- **Objective:** The 3-step login wizard and the app-level guard that routes unauthenticated users
  to S4 and authenticated users to the shell.
- **Inputs:** UX S4 + F1 steps 1–3, ARCH §5 guard, EC-1/2/3.
- **Outputs:** working login flow landing on S1.
- **Dependencies:** T2, T4.
- **Files (modify):** `frontend/src/pages/Login.tsx` (PhoneStep→CodeStep→PasswordStep co-located),
  `frontend/src/lib/api.ts` (auth hooks), `frontend/src/App.tsx` (guard on `GET /api/auth/status`).
- **AC (observable, AC-K1):**
  - With no session the app shows S4; completing phone→code(→2FA) lands on S1.
  - Restarting the backend and reloading keeps the user on S1 (session reused — no re-login).
  - A wrong code shows inline "Invalid code" and the field keeps its value; FloodWait shows an
    inline countdown.
- **Difficulty:** M.
- **Context pack:** PLAN A3 · ARCH §4 (auth), §5 · **UX S4 + F1 steps 1–3** · **DESIGN.md** · EC-1/2/3.
- **Not doing:** no channel content; phone-prefill-on-relogin deferred to T27.

### T6 — Channels backend: seed dialogs + routes  *(chunk A4, part 1)*
- **Status:** DONE (real dialog seeding verified at GATE 1; routes+upsert+toggle-preservation headless-verified)
- **Objective:** Seed `channels` from the account's dialogs on first login and on refresh, and
  expose the channels REST contract; existing toggles untouched on refresh.
- **Inputs:** ARCH §4 channels table, §2 (serial per account), FR-2/7/24.
- **Outputs:** `GET/POST/PATCH /api/channels*` live.
- **Dependencies:** T4.
- **Files (modify):** `backend/app/telegram/client.py` (`list_dialogs`), `backend/app/pool/repo.py`
  (channels upsert/list/patch), `backend/app/api/routes.py` (channels block),
  `backend/app/api/models.py` (channel PATCH body).
- **AC (observable, AC-K2 backend half):**
  - After first successful login, `GET /api/channels` returns the account's channels+groups without
    any manual entry.
  - `PATCH /api/channels/{id} {enabled}` persists (a subsequent GET reflects it); unknown id → `404`.
  - `POST /api/channels/refresh` adds newly-appeared dialogs and leaves existing rows' `enabled`
    values unchanged.
- **Difficulty:** M.
- **Context pack:** PLAN A4 · ARCH §2 (telegram + repo rows), §4 (channels) · FR-2/7/24. Backend-only.
- **Not doing:** no scan trigger (T11); no search/sort (T22).

### T7 — Channels page S2  *(chunk A4, part 2)*
- **Status:** DONE (S2 driven headless in a real browser against the real backend + faked dialog seam; real dialog seeding verified at GATE 1)
- **Objective:** The Channels screen: header actions, channel table with instant-saving toggles,
  and seeding/empty states.
- **Inputs:** UX S2 + F1 steps 4–5, ARCH §5.
- **Outputs:** working S2 driving the T6 endpoints.
- **Dependencies:** T5, T6.
- **Files (modify):** `frontend/src/pages/Channels.tsx`, `frontend/src/lib/api.ts` (channel hooks).
  **Create (as needed):** `frontend/src/components/ChannelTable.tsx`.
- **AC (observable, AC-K2 frontend half):**
  - After login, S2 lists the seeded dialogs (columns: checkbox, title/@username, type, members,
    last-scan, configs-found).
  - Toggling a channel's checkbox persists — reloading the page keeps the new state.
  - Refresh dialogs adds new dialogs while leaving existing toggles unchanged; the seeding empty
    state (spinner) and no-dialogs state (ECg-4) render appropriately.
- **Difficulty:** M.
- **Context pack:** PLAN A4 · ARCH §4 (channels), §5 · **UX S2 + F1 4–5** · **DESIGN.md** · ECg-4.
- **Not doing:** Scan wired in T13; Backfill disabled until T26; search/sort in T22.

### T8 — Config parser (pure)  *(chunk A5; parallelizable with T9/T10)*
- **Status:** DONE
- **Objective:** Pure functions turning channel text/base64 blobs into normalized `ParsedConfig`s
  with a dedup identity, across all four protocols.
- **Inputs:** ARCH §2 (parser is leaf/pure), FR-8/9/10/11, ARCH §9 (raw_uri verbatim).
- **Outputs:** `extract_configs(text) -> list[ParsedConfig]` + identity computation.
- **Dependencies:** T0 (package scaffold) — no other runtime deps.
- **Files (create):** `backend/app/parser/extract.py`, `backend/app/parser/models.py`,
  `backend/tests/test_parser.py`, sample-config fixtures in `backend/tests/conftest.py`.
- **AC (observable, unit — AC-K8 groundwork):**
  - A corpus of real-world configs across `vmess://`/`vless://`/`trojan://`/`ss://` (plain + SIP002)
    plus a base64 subscription blob parses to the expected count.
  - Two textually-different links for the same endpoint produce the **same** `identity`.
  - A malformed link is skipped (not raised); an unclassifiable-but-valid config is kept with its
    `raw_uri` preserved verbatim.
- **Difficulty:** L.
- **Context pack:** PLAN A5 · ARCH §2 (parser row + boundary), §3 (identity note), §6 (leaf/pure),
  §9 (raw_uri) · FR-8/9/10/11 · CONVENTIONS.md. Backend-only, no network/DB/subprocess.

### T9 — xray runner  *(chunk A6, part 1; parallelizable with T8)*
- **Status:** DONE
- **Objective:** Render an xray-core JSON config for a `ParsedConfig`, allocate a free local port,
  spawn the subprocess, and hard-kill + free the port. No business logic.
- **Inputs:** ARCH §2 (`testing/xray.py` row), §7 (subprocess isolation), §8 (`XRAY_BIN`).
- **Outputs:** `testing/xray.py` primitives used by the engine.
- **Dependencies:** T8 (needs `ParsedConfig`).
- **Files (create):** `backend/app/testing/xray.py`.
- **AC (observable):**
  - Given a `ParsedConfig`, a socks inbound on a free local port + matching outbound JSON is
    rendered and an `XRAY_BIN` subprocess starts listening on that port.
  - Killing the runner terminates the subprocess and frees the port (a second allocation can reuse
    or bind cleanly; no leaked processes).
- **Difficulty:** M.
- **Context pack:** PLAN A6 · ARCH §2 (xray row), §7 (test subprocess isolation), §8 (XRAY_BIN) ·
  `parser/models.py` (from T8). Backend-only.
- **Not doing:** no probing logic (T10), no persistence.

### T10 — Test engine (stage a/b, bounded pool)  *(chunk A6, part 2)*
- **Status:** DONE (engine logic headless-verified; real known-good end-to-end at GATE 1)
- **Objective:** A `Semaphore(N)`-bounded engine that, per config, runs stage-a connectivity+latency
  and stage-b HTTP probe via the local proxy, with timeout+hard-kill and guaranteed slot release.
- **Inputs:** ARCH §2 (engine row), §7 (isolation), FR-13/14/15/16, EC-6/7, NFR-7/9.
- **Outputs:** `engine.py` returning `TestResult` (status, latency, resolved server IP).
- **Dependencies:** T9.
- **Files (create):** `backend/app/testing/engine.py`, `backend/tests/test_engine.py` (subprocess
  faked at the xray seam).
- **AC (observable, AC-K9 groundwork):**
  - A known-good config returns `working` with an integer latency and the resolved server IP
    recorded (for later geo, NFR-9).
  - A config to an unroutable host returns `dead` (stage-b fail).
  - A config engineered to hang is hard-killed at timeout and returned `dead`; other concurrent
    tests still complete (slot released in `finally`).
- **Difficulty:** L.
- **Context pack:** PLAN A6 · ARCH §2 (engine row + boundary), §7 (subprocess isolation) ·
  FR-13/14/15/16, EC-6/7, NFR-7/9 · `testing/xray.py` (T9), `parser/models.py` (T8). Backend-only.
- **Not doing:** no stage-c speed test (T24); no geo call; no persistence.

### T11 — Manual scan orchestration + proxy upsert/dedup  *(chunk A7, part 1)*
- **Status:** DONE (orchestration headless-verified; real end-to-end at GATE 1)
- **Objective:** The scheduler's manual-scan path: acquire the single-scan lock, read each enabled
  channel's history since `last_scanned`, run parser→engine→repo dedup-upsert, and update channel
  bookkeeping. The scheduler is the only orchestrator of parse→test→persist.
- **Inputs:** ARCH §2 (scheduler + repo boundaries), §6 (dependency graph), FR-19/20, ARCH §3 dedup.
- **Outputs:** `run_scan()`; proxy upsert/list in repo.
- **Dependencies:** T6, T8, T10.
- **Files (create):** `backend/app/scheduler/loop.py` (manual scan path only). **Modify:**
  `backend/app/pool/repo.py` (proxy dedup upsert + list + `last_scanned`/`configs_found` update).
- **AC (observable):**
  - Calling `run_scan()` on an account with 1+ enabled channels reads history, tests configs, and
    inserts `working` rows; `channels.last_scanned` and `configs_found` are updated.
  - The same config seen in two enabled channels yields exactly one proxy row (dedup on `identity`);
    the second occurrence only bumps `configs_found`.
  - Invoking a second scan while one holds the lock is a no-op/queued (does not run concurrently).
- **Difficulty:** L.
- **Context pack:** PLAN A7 · ARCH §2 (scheduler + repo rows + boundary rule), §3 (identity/upsert),
  §6 · FR-19/20 · `telegram/client.py`, `parser/extract.py`, `testing/engine.py`. Backend-only.
- **Not doing:** no periodic timer (T17), no WS (T15), no revalidation, no geo/filters.

### T12 — Scan/proxy/sub/export routes  *(chunk A7, part 2)*
- **Status:** DONE
- **Objective:** The REST surface for scanning and reading the pool: scan trigger + poll status,
  the proxies list (default working), and the subscription/export outputs.
- **Inputs:** ARCH §4 (scans, proxies, subscription tables), FR-20/21/22/25.
- **Outputs:** `POST /api/scan`, `GET /api/scan/status`, `GET /api/proxies`, `GET /sub`,
  `GET /api/export`.
- **Dependencies:** T11.
- **Files (modify):** `backend/app/api/routes.py` (scan/proxies/sub/export blocks),
  `backend/app/api/models.py` (proxy response shape).
- **AC (observable):**
  - `POST /api/scan` returns `202 {status:"started"}`; a second call while running returns
    `202 {status:"queued"}`.
  - `GET /api/scan/status` returns a poll shape (`state`, `tested`, `total`) that advances during a
    scan.
  - `GET /api/proxies` defaults to `status=working` and returns rows with `raw_uri`; `GET /sub`
    returns base64 of newline-joined working `raw_uri`s; `GET /api/export?format=txt` returns plain
    URIs.
- **Difficulty:** M.
- **Context pack:** PLAN A7 · ARCH §4 (scans/proxies/subscription), §9 (raw_uri verbatim) ·
  FR-20/21/22/25 · `scheduler/loop.py`, `pool/repo.py`. Backend-only.
- **Not doing:** no query params beyond default (T20); no WS.

### T13 — Proxies page S1: subscription bar + polled table  *(chunk A7, part 3)*
- **Status:** DONE (S1 driven headless via faked scan — Testing X/Y + working rows captured; real end-to-end at GATE 1)
- **Objective:** The S1 dashboard: subscription bar (copy + export), a plain proxy table, and a
  polled status line standing in for the StatusStrip until B1. Wire Scan-now from S2.
- **Inputs:** UX S1 + F1 steps 6–8, DESIGN.md (mono/tabular numerics), ECg-2/3.
- **Outputs:** working S1 that shows a scan progressing and working rows appearing.
- **Dependencies:** T7, T12.
- **Files (modify):** `frontend/src/pages/Proxies.tsx`, `frontend/src/pages/Channels.tsx` (wire
  Scan now → `POST /api/scan`), `frontend/src/lib/api.ts` (proxies/scan/sub hooks). **Create:**
  `frontend/src/components/SubscriptionBar.tsx`.
- **AC (observable):**
  - S1 shows the sub URL as selectable mono text; Copy copies it and shows a toast; Export offers
    download .txt / copy-all.
  - Clicking Scan now (S2) drives S1's polled status line through idle→scanning→testing X/Y, and
    working rows (status dot, protocol, address:port, remark, latency ms in tabular numerics)
    appear as the scan completes (poll refresh).
  - Empty states render: ECg-2 (no channels enabled → "Manage channels →") and ECg-3 (0 working).
- **Difficulty:** M.
- **Context pack:** PLAN A7 · ARCH §4 (proxies/scan/sub), §5 · **UX S1 + F1 6–8, §5 density notes** ·
  **DESIGN.md** · ECg-2/3.
- **Not doing:** no WS/live push (T16); no filters/sort/virtualize/row-actions (T21). Table read-only.

### T14 — DEMO GATE 1: Kernel walking skeleton  *(PLAN DEMO GATE 1)*
- **Status:** GATE PASSED (human walkthrough 2026-07-11 — F1 steps 1–8 confirmed OK).
- **Type:** Human walkthrough gate. Completion artifact = the human's walkthrough result
  (pass/fail notes; screenshots optional). A skip is recorded here as `GATE SKIPPED`, never deleted.
- **Dependencies:** T13.
- **Journey to walk — F1 steps 1–8, in the running app (real Telegram account, real xray, real
  client):**
  1. Fresh app, no session → **S4**; complete phone→code(→2FA) → land **S1** (AC-K1). Restart
     backend → still logged in.
  2. S1 empty → Manage channels → **S2** auto-seeded (AC-K2); enable 3 channels.
  3. **Scan now** → S1's polled status line shows scanning then testing X/Y advancing (AC-K3 via poll).
  4. Working proxies appear; **every row passed stage-a+b** (AC-K4); each shows latency ms (AC-K5).
  5. Same config from two enabled channels → exactly one row (AC-K8).
  6. A hang-prone config does not stall the run; ends `dead`; run completes (AC-K9).
  7. **Copy** sub URL → open it → subscription payload of working proxies → paste into v2rayNG
     (phone reaches `/sub` via `BIND_HOST` LAN bind, NFR-3) → **connects** (AC-K6).
- **Observations required:** at least one working, connectable proxy served via `/sub` and reached
  from a real client. If any step fails, fix before Milestone B.
- **Context pack:** PLAN DEMO GATE 1 · UX F1 · running app.

---

## Milestone B — Live push + scheduler (kernel completion)

### T15 — WebSocket endpoint + in-process events  *(chunk B1, part 1)*
- **Status:** DONE (headless-verified: `EventHub` fan-out/best-effort-drop unit tested; `/ws`
  driven with FastAPI `TestClient`'s websocket client against a real `Scheduler.run_scan()` through
  the shared hub — AC-1 status+proxy_upsert frames with the GET-item shape, and AC-2 zero-client
  scan completion + mid-scan disconnect not erroring the server/other clients, both demonstrated.
  Live browser verification against a real running scan (StatusStrip wiring is T16) deferred to
  DEMO GATE 2.)
- **Objective:** A single server-push `/ws` endpoint fed by an in-process pub/sub queue that the
  scheduler/engine publish to; best-effort broadcast tolerant of zero/dropped clients.
- **Inputs:** ARCH §4 (WS envelope), §2 (events/ws rows), §9 (one WS, server-push only).
- **Outputs:** `/ws` broadcasting `status`/`proxy_upsert`/`proxy_remove`.
- **Dependencies:** T12.
- **Files (create):** `backend/app/api/events.py`, `backend/app/api/ws.py`. **Modify:**
  `backend/app/scheduler/loop.py` (publish `status` + `proxy_upsert` as each proxy resolves),
  `backend/app/main.py` (mount `/ws`).
- **AC (observable):**
  - A client connected to `/ws` during a scan receives `status` frames (`state`, `tested`, `total`)
    and a `proxy_upsert` frame per resolved proxy, with the GET-item shape.
  - Disconnecting a client mid-scan does not error the server; other clients keep receiving; a scan
    with zero connected clients still completes.
- **Difficulty:** M.
- **Context pack:** PLAN B1 · ARCH §2 (events/ws rows), §4 (WS table + envelope), §6 (events
  decouples), §9 · `scheduler/loop.py`. Backend-only.
- **Not doing:** no `session_expired`/`flood_wait` events yet (T27); no client→server messages.

### T16 — StatusStrip live + ws client + live table + WS-lost banner  *(chunk B1, part 2)*
- **Status:** DONE (headless-verified: `npm run build` green — `tsc -b --noEmit` + `vite build`,
  and the built CSS confirmed the `--dur-wire`-driven sweep + `animate-pulse` utilities were
  generated. WS→cache→component wiring (one socket opened once from AppShell via `useLiveUpdates()`,
  `proxy_upsert`/`proxy_remove`/`status` writing straight into the exact `["proxies"]`/`["scan",
  "status"]` TanStack keys, `useConnectionStatus()` read-only elsewhere, REST poll fallback wired in
  Proxies.tsx via `polling: isScanActive || !wsConnected`) is code-complete and typechecked. The
  LIVE VISUAL ACs — pulse dot + sweeping scan-wire while a real scan runs, rows streaming in live,
  banner-on-kill + auto-reconnect against a real backend/browser — are deferred to DEMO GATE 2 (T18)
  per the task spec.)
- **Objective:** The live StatusStrip (DESIGN signature pulse/scan-wire), a reconnecting WS client,
  live table upserts, and REST fallback + banner on WS drop.
- **Inputs:** UX S1 status strip + WS-lost state, DESIGN.md signature, EC-8, ARCH §4 WS.
- **Outputs:** live-updating S1; graceful degradation.
- **Dependencies:** T13, T15.
- **Files (create):** `frontend/src/lib/ws.ts`, `frontend/src/components/StatusStrip.tsx`,
  `frontend/src/components/Banner.tsx`. **Modify:** `frontend/src/pages/Proxies.tsx`,
  `frontend/src/components/AppShell.tsx` (mount StatusStrip in its slot).
- **AC (observable, AC-K3 via WS):**
  - During a scan the StatusStrip shows `Testing X/Y` advancing and the working count, with the
    DESIGN pulse dot + hairline scan-wire while active; rows stream into the table live (no manual
    refresh).
  - Killing the WS shows the "Live updates disconnected" banner, the table keeps updating via poll
    fallback, and the connection auto-reconnects (banner clears).
- **Difficulty:** M.
- **Context pack:** PLAN B1 · ARCH §4 (WS), §5 · **UX S1 status strip + WS-lost error state** ·
  **DESIGN.md** (signature: pulse dot + scan wire) · EC-8.
- **Not doing:** no session_expired/flood_wait banners (T27).

### T17 — Scheduler loop + revalidation + live-forward  *(chunk B2)*
- **Status:** DONE (headless-verified: `Scheduler.next_scan_at` unit-tested to be a real future
  timestamp seeded from `scan_interval_min` (default and custom) at construction time, and reflected
  through `GET /api/scan/status`; `revalidate_working_set()` driven with the engine faked to return
  `dead` — asserts the row flips `working`→`dead` in the DB (via the new `repo.mark_proxy_dead`) and
  a `proxy_remove {id}` event is published, plus a "still working" pass that refreshes
  latency/last_tested via `proxy_upsert` without dropping; `handle_new_message()` driven directly —
  a config for an ENABLED channel is parsed→tested→upserted with `proxy_upsert` published, a
  disabled/unknown channel is ignored before ever reaching the test engine, and an engine exception
  is swallowed (never propagates). Full suite green (98 passed), ruff clean, mypy --strict clean. A
  sanity script also exercised the REAL `main.py` lifespan wiring (not a test-rebuilt scheduler):
  `app.state.periodic_task` is running-not-done, the live-forward callback is registered on the
  telegram service, `GET /api/scan/status` returns a real `next_scan_at` immediately, and shutdown
  cancels the task cleanly with no hang/error. DEFERRED to DEMO GATE 2 (T18): the live, real-time
  walkthrough — countdown-to-zero triggering a real auto-scan, and a real dead-proxy row visibly
  disappearing from the browser table via `proxy_remove`.
  Two AUTHORIZED file-list deviations (predicted list didn't include them; both are hard-stop spec
  requirements, not scope creep — see this task's ambiguity/deviation notes in `loop.py`/`main.py`):
  1. `backend/app/pool/repo.py` — added `mark_proxy_dead(conn, identity, *, tested_at)`, the one
     small SQL mutation revalidation needs (flips `working`→`dead`, returns the row `id` for
     `proxy_remove`); all SQL stays in `repo.py` per ARCH §2.
  2. `backend/app/main.py` — lifespan now starts `Scheduler.run_periodic()` as a tracked background
     `asyncio.Task` (strong ref on `app.state.periodic_task`, cancelled cleanly in `finally`) and
     registers `scheduler.handle_new_message` on the telegram service via
     `set_new_message_handler` — both had to be started/wired somewhere, and lifespan is the only
     place that already does this for the sibling `Scheduler`/`TelegramService` objects.
  Also adjusted two pre-existing T12/T15 test assertions that pinned `next_scan_at is None` as their
  contract (`test_scan_routes.py::test_scan_status_is_idle_before_any_scan`,
  `test_ws_routes.py::test_ws_client_receives_status_and_proxy_upsert_during_scan`) to match the new
  real (never-null) `next_scan_at` behavior — both explicitly called out as expected to change by
  this task.)
- **Objective:** The unattended scheduler: a periodic loop that catches up per channel then
  revalidates the working set (dropping failures), plus a Telethon live-forward handler that tests
  new messages as they arrive.
- **Inputs:** ARCH §2 (scheduler row), §7 (scheduler resilience), FR-3/18/19/29/31, AC-V6.
- **Outputs:** hands-off scan cycles; `next_scan_at` in status; live-forward ingest.
- **Dependencies:** T15, T16.
- **Files (modify):** `backend/app/scheduler/loop.py` (periodic loop + revalidation + live-forward
  handler), `backend/app/telegram/client.py` (new-message event handler),
  `backend/app/api/routes.py` (`scan/status` `next_scan_at`).
- **AC (observable, DEMO GATE 2 groundwork):**
  - With settings' `scan_interval_min`, a scan fires automatically each interval (interval re-read
    fresh each cycle, AC-V6/FR-31); `GET /api/scan/status` and the StatusStrip show a decreasing
    `next_scan_at` countdown.
  - Revalidation re-tests the working set and a now-dead proxy is dropped live via `proxy_remove`
    (row disappears).
  - A new message in an enabled channel is parsed→tested→upserted without a manual scan (FR-3/18).
- **Difficulty:** L.
- **Context pack:** PLAN B2 · ARCH §2 (scheduler + telegram rows), §7 (scheduler resilience) ·
  FR-3/18/19/29/31, AC-V6 · `scheduler/loop.py`, `telegram/client.py`, `api/events.py`. Backend-only.
- **Not doing:** no backfill (T26); no speed test.

### T18 — ▶ DEMO GATE 2: Kernel persistence & live  *(PLAN DEMO GATE 2)*
- **Status:** GATE PASSED (human walkthrough 2026-07-11).
- **Type:** Human walkthrough gate. Completion artifact = walkthrough result. Skip = `GATE SKIPPED`.
- **Dependencies:** T17.
- **Journey to walk:**
  1. With a working pool, **close the browser tab** for longer than one scan interval; reopen → S1
     shows a pool that changed (≥1 added or dropped) without a manual scan (AC-K7, ECg-7).
  2. StatusStrip shows a next-scan countdown decreasing to zero → a scan fires (FR-29 groundwork).
  3. Revalidation drops a now-dead proxy live (row disappears, `proxy_remove`).
- **Observations required:** the scheduler runs unattended and the persisted pool survives restart.
- **Context pack:** PLAN DEMO GATE 2 · UX F1 steps 9–10 · running app.

---

## Milestone C — v1 depth

### T19 — Geo lookup + flag column  *(chunk C1)*
- **Status:** DONE (miss-path + faked-reader positive path headless-verified — 11 new backend tests
  covering `geo/lookup.py` and the scheduler's persist path; `npm run build` green. Real-mmdb flag
  rendering deferred to DEMO GATE 3 (T28 bundles the actual GeoLite2-Country.mmdb)).
- **Objective:** Resolve each working proxy's country from the stage-a IP via bundled GeoLite2, and
  render a flag+code column with a neutral placeholder on miss.
- **Inputs:** ARCH §2 (geo row), §7 (geo miss), EC-10, ECg-8, NFR-9, AC-V2.
- **Outputs:** `country_code` stored; flag column on S1.
- **Dependencies:** T13 (+ T10 for the resolved IP).
- **Files (create):** `backend/app/geo/lookup.py`. **Modify:** `backend/app/testing/engine.py` or
  `scheduler/loop.py` (call lookup with stage-a IP), `backend/app/pool/repo.py` (store
  `country_code`), `frontend/src/pages/Proxies.tsx` + `frontend/src/lib/format.ts` (flag glyph).
- **AC (observable, AC-V2):**
  - Each working row shows a flag + ISO-2 code derived from the resolved server IP (no separate DNS).
  - A geo-miss row shows a neutral placeholder flag and is **still listed** (never dropped, never
    raises).
- **Difficulty:** M.
- **Context pack:** PLAN C1 · ARCH §2 (geo row + boundary), §3 (`country_code`), §7 (geo miss) ·
  EC-10, ECg-8, NFR-9, AC-V2 · **UX S1 table**, **DESIGN.md** (flag column) · `testing/engine.py`.
- **Not doing:** no external geo API.

### T20 — Proxies query params + repo filtering/sorting  *(chunk C2, part 1 — backend)*
- **Status:** DONE (headless-verified: 7 new backend tests — protocol/country/search filters,
  sort+dir with pinned-floats-to-top, PATCH pinned persist/404 — full suite 115 passed)
- **Objective:** Extend `GET /api/proxies` to honor `status/protocol/country/search/sort/dir` and
  add `PATCH /api/proxies/{id} {pinned}`, all in the repo SQL layer.
- **Inputs:** ARCH §4 (proxies query + PATCH), §3 (covering index), FR-25/26.
- **Outputs:** filtered/sorted list endpoint; pin mutation.
- **Dependencies:** T12.
- **Files (modify):** `backend/app/api/routes.py` (query params + PATCH pinned),
  `backend/app/api/models.py`, `backend/app/pool/repo.py` (parameterized filter/sort queries).
- **AC (observable, AC-V3 backend half):**
  - `GET /api/proxies?protocol=vless` returns only vless rows; `?country=DE` only DE; `?search=foo`
    matches remark/address/channel; `?sort=latency_ms&dir=asc` orders accordingly with pinned rows
    floated to top.
  - `PATCH /api/proxies/{id} {pinned:true}` persists and the row floats to top on the next default
    query; unknown id → `404`.
- **Difficulty:** M.
- **Context pack:** PLAN C2 · ARCH §4 (proxies query + PATCH), §3 (idx_proxies_working) · FR-25/26 ·
  `pool/repo.py`. Backend-only.
- **Not doing:** blacklist status semantics (T23); source-channel/last-tested columns are frontend (T21).

### T21 — S1 table full control + row actions (copy/QR/pin)  *(chunk C2, part 2 — frontend)*
- **Status:** DONE (headless-verified via Playwright against the built app + a seeded 300-row
  dev DB: search narrows rows, protocol/country/pinned-only/sort work client-side, status filter
  round-trips to T20's `?status=`, virtualization renders ~35 `<tr>`s of 300 and stays bounded on
  scroll, Copy → clipboard + toast, QR modal opens/closes (Esc), Pin `PATCH` persists — backend
  suite still 115 passed. Two out-of-list deviations, both justified/documented in-file: added
  `qrcode-generator` dep (QRModal.tsx has no other way to render a real scannable code without
  `package.json`), and fixed `AppShell.tsx`'s `min-h-screen`→`h-screen` (a pre-existing layout gap
  that silently defeated virtualization — `min-height` never bounded the scroll region). Also
  extended `lib/api.ts` (`useProxies` status param + `usePinProxy`) since Toolbar/RowActions can't
  call `fetch` directly per CONVENTIONS.md.)
- **Objective:** The full S1 table experience: toolbar (search/filters/pinned-only/columns),
  sortable virtualized table with all columns, and hover row actions (Copy, QR modal, Pin).
- **Inputs:** UX S1 toolbar+table+row actions + F2/F4, DESIGN.md, NFR-5, AC-V3/V4(partial).
- **Outputs:** interactive S1 driving the T20 params.
- **Dependencies:** T16, T20.
- **Files (create):** `frontend/src/components/{Toolbar,ProxyTable,RowActions,QRModal}.tsx`.
  **Modify:** `frontend/src/pages/Proxies.tsx`, `frontend/src/lib/format.ts` (relative time, latency
  tier, flag).
- **AC (observable, AC-V3 + AC-V4 partial):**
  - Search narrows rows; each column header sorts (default latency asc); each protocol/country/status
    filter changes the visible set; pinned-only toggle works; the table virtualizes (usable at
    several hundred rows, NFR-5).
  - Source-channel (`first_channel_title`) and last-tested relative-time columns render.
  - Row hover reveals actions: Copy URI → clipboard + toast; QR → M1 shows a scannable code
    (Esc/outside closes); Pin floats the row to top and survives a re-sort. `raw_uri` comes from the
    GET (no round-trip).
- **Difficulty:** L.
- **Context pack:** PLAN C2 · ARCH §4 (proxies), §5 · **UX S1 toolbar/table/row-actions, M1, F2, F4,
  §5** · **DESIGN.md** · NFR-5, AC-V3/V4 · `lib/api.ts`, `Proxies.tsx`.
- **Not doing:** blacklist action (T23); channel-table controls (T22).

### T22 — S2 channel table search + sortable headers  *(chunk C2, part 3 — frontend)*
- **Status:** DONE (headless-verified via Playwright against the built app + the seeded 494-row
  dev DB: search narrows the list matching title/@username, title/last-scanned/configs-found
  headers sort asc/desc with `aria-sort` toggling, never-scanned rows sort last regardless of
  direction — no console errors; `tsc -b --noEmit && vite build` clean).
- **Objective:** Client-side search and sortable headers on the Channels table.
- **Inputs:** UX S2 (search + sort by title/last-scanned/configs-found).
- **Outputs:** filterable/sortable S2 table.
- **Dependencies:** T7, T21.
- **Files (modify):** `frontend/src/pages/Channels.tsx`, `frontend/src/components/ChannelTable.tsx`.
- **AC (observable):**
  - The S2 search box narrows the channel list (matches title/@username); clicking the title,
    last-scanned, and configs-found headers sorts by each.
- **Difficulty:** S.
- **Context pack:** PLAN C2 · **UX S2** · **DESIGN.md** · `ChannelTable.tsx`.
- **Not doing:** nothing server-side.

### T23 — Blacklist + status views  *(chunk C3)*
- **Status:** DONE (backend suite 120 passed, up from 115 — 5 new tests: blacklist removes row
  from default working view, un-blacklist from the Blacklisted filter returns it to rotation,
  `working`/`dead`/garbage `status` values all 400 `invalid_status`; `tsc -b --noEmit && vite
  build` clean. Frontend row action/toolbar wiring not browser-verified — no per-task visual
  check requested and CONVENTIONS.md defers frontend verification to the demo gate (GATE 3,
  T29), same as T22's default. Out-of-list files touched beyond the predicted four, all load-
  bearing for the stated AC, each justified in-file: `backend/app/api/models.py`
  (`ProxyPatchRequest`/`ProxyPatchResponse` — the Pydantic shapes `routes.py`'s PATCH handler
  validates against and returns, ARCH §4's full `{pinned?, status?}` body wasn't accepted until
  now); `frontend/src/lib/api.ts` (new `useSetProxyStatus` mutation — CONVENTIONS.md "no fetch in
  components" means the PATCH call can't live in `RowActions.tsx`); `frontend/src/components/
  ProxyTable.tsx` and `frontend/src/pages/Proxies.tsx` (prop-threading + the mutation/toast, same
  owns-the-mutation split `usePinProxy` already established for Pin). `repo.set_proxy_pinned` was
  folded into a single `repo.patch_proxy(pinned?, status?)` (one round trip covers either field or
  both) — the one pre-existing direct caller in `test_scan_routes.py` updated to match.)
- **Objective:** Blacklist/un-blacklist via `PATCH /api/proxies/{id} {status}`, removing the row
  from the working view instantly with a toast, and restoring from the Blacklisted filter.
- **Inputs:** ARCH §4 (PATCH status semantics), FR-27/28, AC-V4 remainder, DESIGN `--dur-toast`.
- **Outputs:** working blacklist flow (no modal, no undo).
- **Dependencies:** T21.
- **Files (modify):** `backend/app/api/routes.py` (PATCH status semantics),
  `backend/app/pool/repo.py`, `frontend/src/components/RowActions.tsx`,
  `frontend/src/components/Toolbar.tsx` (status filter includes Blacklisted).
- **AC (observable, AC-V4 remainder):**
  - Blacklisting a row (⊘) removes it from the working view immediately with a confirm toast (no
    confirm modal, no undo).
  - The Blacklisted status filter lists it; un-blacklisting there (`PATCH status:"untested"`)
    returns it to testing rotation.
  - `PATCH` with a status other than `blacklisted|untested` → `400 invalid_status`.
- **Difficulty:** S.
- **Context pack:** PLAN C3 · ARCH §4 (PATCH status) · FR-27/28, AC-V4 · **UX S1 (F4 step 3–4)** ·
  **DESIGN.md** (`--dur-toast`) · `RowActions.tsx`, `Toolbar.tsx`.
- **Not doing:** nothing new server-side beyond PATCH semantics.

### T24 — Settings backend + validation + stage-c speed test  *(chunk C4, part 1)*
- **Status:** DONE — `19a4db8`. Verification evidence: `pytest -q` (backend) 139
  passed incl. new `test_settings_routes.py` (GET returns the 6 seeded
  defaults; PUT persists valid values and a fresh GET reflects them; each
  VR-3..7 out-of-range field 400s with its own error code and leaves prior
  values unchanged, driven through the real FastAPI app + a real sqlite DB
  via `TestClient`, not mocks) and new stage-c tests in `test_scheduler.py`
  (`Scheduler.run_scan()` with `speedtest_top_n=2` calls `speed_test_configs`
  exactly once with exactly the 2 lowest-latency working identities, the
  other 2 persist `speed_kbps=None`; `speedtest_top_n=0` never calls
  `speed_test_configs` at all, all `speed_kbps` null). `ruff check`/`ruff
  format` clean on touched files, `mypy app/` clean (23 files).
- **Objective:** The settings GET/PUT contract with VR-3..9 validation, and engine stage-c speed
  testing the top-N lowest-latency working proxies.
- **Inputs:** ARCH §4 (settings), §8 (runtime tier), FR-17/31, VR-3..9, EC-9, AC-V1/V6.
- **Outputs:** persisted tunables applied next cycle; `speed_kbps` on top-N rows.
- **Dependencies:** T17.
- **Files (modify):** `backend/app/api/routes.py` (settings GET/PUT), `backend/app/api/models.py`
  (VR-3..9), `backend/app/testing/engine.py` (stage-c), `backend/app/scheduler/loop.py` (apply
  top-N).
- **AC (observable, AC-V1/V6 backend half):**
  - `GET /api/settings` returns the 6 knobs; `PUT` with valid values persists and the next scan
    cycle uses them (observable in worker count/timing); an out-of-range field → `400 {field,
    message}` and prior values are unchanged (transactional, EC-9).
  - With `speedtest_top_n=k>0`, at most k working proxies get a `speed_kbps`; `k=0` disables speed
    testing entirely (all `speed_kbps` null).
- **Difficulty:** M.
- **Context pack:** PLAN C4 · ARCH §4 (settings), §8 (runtime tier) · FR-17/31, VR-3..9, EC-9,
  AC-V1/V6 · `testing/engine.py`, `scheduler/loop.py`. Backend-only.
- **Not doing:** speed as a global sortable metric (backlog); the form UI (T25).

### T25 — Settings page S3  *(chunk C4, part 2)*
- **Status:** DONE — `d4e327b`. Verification evidence: Playwright headless run against the built app
  (backend serving `frontend/dist`, real dev DB/session) — Save starts disabled, enables on dirty
  edit, blocks + shows inline range hint on an out-of-range `test_workers` (500) and an invalid
  `probe_url`, re-enables once fixed; a valid save shows the confirm toast, persists
  (`GET /api/settings` round-tripped `test_workers:42`), and re-baselines Save back to disabled; a
  mocked `500` PUT shows the retry toast and clicking Retry re-submits and succeeds
  (`scan_interval_min:30` persisted, EC-9). No console errors. Backend suite still 139 passed
  (unchanged — T25 is frontend-only); `tsc -b --noEmit && vite build` clean. Dev DB settings reset
  to defaults afterward.
- **Objective:** The S3 grouped settings form with placeholders, inline range validation, dirty-only
  Save, and save-fail handling.
- **Inputs:** UX S3, DESIGN.md, VR-9, EC-9.
- **Outputs:** working S3 driving `GET/PUT /api/settings`.
- **Dependencies:** T24.
- **Files (modify):** `frontend/src/pages/Settings.tsx`, `frontend/src/lib/api.ts` (settings hooks).
  **Create:** `frontend/src/components/SettingsForm.tsx`.
- **AC (observable):**
  - S3 shows one grouped form (Scanning / Testing) with defaults as placeholders; Save is disabled
    until a field changes and while any field is invalid (VR-9), with inline range hints.
  - Saving valid values shows a confirm toast; a save failure shows a retry toast and keeps prior
    values (EC-9).
  - Changing Parallel test workers and saving makes the next scan use the new value (observable in
    counts/timing — ties to AC-V1/V6).
- **Difficulty:** M.
- **Context pack:** PLAN C4 · ARCH §4 (settings), §5 · **UX S3** · **DESIGN.md** · VR-9, EC-9.
- **Not doing:** nothing backend (T24 owns it).

### T26 — Backfill (M2) + backend path  *(chunk C5, part 1)*
- **Status:** DONE — `8e78bd1`. Verification evidence: backend suite 151 passed (up from 139 — 12 new
  tests: `Scheduler.run_backfill` reads `since = live_forward_started_at - minutes*60`, only enabled
  channels, cross-channel dedup to one row, never bumps `last_scanned`/`configs_found`, `state`
  transitions idle→backfilling→idle, and — deterministically via a blocked fake `iter_history` —
  genuinely runs after a concurrently-running scan releases the lock rather than being dropped
  (`POST /api/backfill` route-level test asserts the same via two real `iter_history` calls
  landing); plus `401 no_session`/`400 invalid_minutes`/`202 started` route tests); `mypy`/`ruff`
  clean. Playwright headless run against the built app (real dev DB/session): Backfill button opens
  the modal, primary label reads "Start backfill" when idle, `0`/`99999` minutes show the inline
  VR-8 range error and block submit, Esc closes, a valid submit closes the modal immediately and
  shows the "Backfill started…" inline confirmation, `GET /api/scan/status` observed
  idle→backfilling→idle with no console errors. The "Queue backfill" label + queued-confirmation
  path is covered by the deterministic backend tests above rather than the live run — the sandboxed
  dev channels' real scans complete too fast to reliably catch mid-flight from a fresh page load.
  Two authorized file-list deviations (documented in-file, same pattern T21/T25 already used):
  `lib/api.ts` (`useStartBackfill` — CONVENTIONS.md's "no fetch in components" rule), and
  `Channels.tsx` also pulls in `useScanStatus` (needed to drive the modal's live label).
- **Objective:** The Backfill modal and its endpoint: a minutes window that queues after any running
  scan and covers all enabled channels (dedup makes re-reads no-ops).
- **Inputs:** UX M2 + F3, ARCH §4 (backfill), FR (backfill), VR-8, ECg-6, AC-V7 (backfill half).
- **Outputs:** working backfill surfacing older-than-live-forward configs.
- **Dependencies:** T17, T7.
- **Files (create):** `frontend/src/components/BackfillModal.tsx`. **Modify:**
  `frontend/src/pages/Channels.tsx` (wire Backfill / Queue backfill), `backend/app/api/routes.py`
  (`POST /api/backfill`), `backend/app/api/models.py` (minutes VR-8), `backend/app/scheduler/loop.py`
  (backfill path + queue).
- **AC (observable, AC-V7 backfill half):**
  - M2 opens from S2 with a Minutes field (default 60, validated 1–10080, VR-8) and a note; Start →
    `202 {status:"started"}`; if a scan is running the button reads **Queue backfill** and returns
    `202 {status:"queued"}`, running after the current scan (single-scan lock).
  - Backfill over N minutes surfaces older configs (present before live-forward started) into the S1
    table after testing; re-reading already-seen channels adds no duplicates.
- **Difficulty:** M.
- **Context pack:** PLAN C5 · ARCH §4 (backfill/scans), §5 (M2) · VR-8, ECg-6, AC-V7 · **UX M2, F3** ·
  **DESIGN.md** · `scheduler/loop.py`.
- **Not doing:** FloodWait/session-expiry recovery (T27).

### T27 — FloodWait & session-expiry recovery + phone prefill  *(chunk C5, part 2)*
- **Status:** DONE — `7e235c8`. Verification evidence: backend suite 156 passed (up from
  151 — 5 new tests: `iter_history` auto-resumes a faked `FloodWaitError` (publishes
  `flood_wait` with `retry_after`, sleeps via a patched `asyncio.sleep`, retries, clears
  `flood_wait_until`), sets `flood_wait_until` during the sleep, publishes `session_expired`
  exactly once across two `AuthKeyError`/`AuthKeyUnregisteredError` channel reads (debounced),
  and re-publishes after a simulated fresh login resets the debounce flag; plus
  `GET /api/auth/status` returns the remembered phone while unauthenticated after a prior
  login); `mypy`/`ruff` clean. Live Playwright run against the real running app (real dev
  DB/session, backend on :8000 serving the built frontend): S1/S2/S3 all load with zero
  console errors (confirming the new AppShell banners + Login prefill wiring don't regress the
  authenticated happy path); a synthetic `session_expired` WS frame (injected via a WebSocket
  constructor proxy in the real browser tab, no real Telegram session touched) renders the
  danger-muted "Telegram session expired — scanning is paused. Re-login" banner, and clicking
  Re-login invalidates auth status without crashing; a synthetic `flood_wait` frame
  (`retry_after: 3`) renders the warning-muted "Telegram rate limit — retrying in 3s" banner,
  which ticks down and auto-hides once elapsed, matching EC-4's "auto-resumes when it
  elapses". Real FloodWait/session-invalidation was deliberately NOT forced against the live
  Telegram credentials (destructive/unsafe) — covered by the deterministic backend tests
  above instead.
- **Objective:** Resilience UX: `flood_wait` and `session_expired` WS events with their banners
  (auto-resume / pause + re-login), pool + `/sub` keep serving, and phone prefill on relogin.
- **Inputs:** ARCH §4 (WS events), §7 (Telegram errors), EC-4/5, FR-6, F5, AC-V7 (recovery half).
- **Outputs:** banners + recovery flow on S1–S3.
- **Dependencies:** T16, T26, T5.
- **Files (modify):** `backend/app/telegram/client.py` (emit events), `backend/app/api/ws.py` +
  `backend/app/api/events.py` (`session_expired`, `flood_wait`), `backend/app/api/routes.py`
  (`scan/status.flood_wait_until`), `frontend/src/components/Banner.tsx` (both banner variants,
  mounted S1–S3), `frontend/src/pages/Login.tsx` (phone prefill on relogin).
- **AC (observable, AC-V7 recovery half + F5):**
  - A FloodWait shows an S2 banner countdown and auto-resumes when it elapses (EC-4, FR-6); a
    freshly reconnected client reconstructs the countdown from `scan/status.flood_wait_until`.
  - A session expiry shows a banner on S1–S3 while the pool and `/sub` keep serving and the
    scheduler pauses; clicking Re-login opens S4 with the phone prefilled; completing login resumes
    the scheduler and clears the banner.
- **Difficulty:** M.
- **Context pack:** PLAN C5 · ARCH §4 (WS events + scan/status), §7 (Telegram errors) · EC-4/5, FR-6,
  F5, AC-V7 · **UX S1–S3 banner states, F5** · **DESIGN.md** · `telegram/client.py`, `Banner.tsx`.
- **Not doing:** nothing new in the scan pipeline.

### T28 — Packaging (Docker)  *(chunk C6)*
- **Status:** DONE (`d50238f`)
- **Verification evidence:** `docker compose build` (with sandbox proxy args for outbound net) then `docker run` with volumes bind-mounted: root `/` returns `200`, `GET /api/auth/status` returns `{"authenticated":false}`, `data/app.db(-wal/-shm)` created on the host volume, `assets/xray-core` inside the container runs (`xray version` → `Xray 26.3.27`), `assets/GeoLite2-Country.mmdb` ships as an empty placeholder when no `MAXMIND_LICENSE_KEY` is supplied (geo lookups degrade to neutral flag per EC-10, not a crash). `docker restart` → container comes back `Up`, `app.db` still present, `/` still `200`. Full backend suite: `pytest -q` → 156 passed.
- **Note (asset acquisition, internal ambiguity resolved):** `xray-core` and `GeoLite2-Country.mmdb` are fetched at Docker *build* time (pinned Xray release; MaxMind via an operator-supplied `MAXMIND_LICENSE_KEY`) rather than committed to git — a 30MB+ binary and a MaxMind-EULA-restricted db don't belong in source control, and this mirrors the existing `TELEGRAM_API_ID/HASH` "bring your own credential" pattern. Functionally equivalent to vendoring (both still end up baked into the image), so treated as internal/non-user-visible per the ambiguity rule. Consequence for GATE 3 walkthrough: real country flags (AC-V2) only render if `MAXMIND_LICENSE_KEY` was set before `docker compose build`; without it the app runs fine but every row shows the neutral geo-miss flag (documented in README.md).
- **Objective:** A single-service Docker image with xray-core + GeoLite2 baked in and the frontend
  built and served by the backend; compose with volumes and LAN-bind option; README + ignores.
- **Inputs:** ARCH §8/§9, NFR-3/8, FILE_STRUCTURE root files.
- **Outputs:** `docker compose up` runs the whole app with persistent volumes.
- **Dependencies:** T27 (feature-complete app).
- **Files (create):** `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`,
  `.dockerignore`, `README.md`, `assets/` (xray-core binary, GeoLite2-Country.mmdb).
- **AC (observable):**
  - Fresh clone + `.env` → `docker compose up` serves the app on `127.0.0.1:8000`; login, then
    `docker restart` → session + pool persist (volumes).
  - With `BIND_HOST` set to a LAN IP, `/sub` is reachable from a phone on that network (AC-K6
    walkable in v2rayNG).
  - `.gitignore` excludes `secrets/ *.session data/ .env node_modules dist`.
- **Difficulty:** M.
- **Context pack:** PLAN C6 · ARCH §8 (config/bundling), §9 (single service) · NFR-3/8 ·
  FILE_STRUCTURE root files + `assets/` note. Backend/infra.
- **Not doing:** no TLS, no public hosting, no multi-arch builds.

### T29 — ▶ DEMO GATE 3: v1 exit bar  *(PLAN DEMO GATE 3)*
- **Type:** Human walkthrough gate. Completion artifact = walkthrough result. Skip = `GATE SKIPPED`.
- **Dependencies:** T28.
- **Journey to walk — against the compose-packaged app (T28), verify AC-V1…AC-V7 end to end:**
  - Speed-test top-N shows speed on ≤N rows, "—" elsewhere (AC-V1).
  - Country flags render, geo-miss shows the neutral placeholder (AC-V2).
  - Search / filter / sort all change the visible set (AC-V3).
  - Row copy / QR / pin / blacklist + restore all behave (AC-V4).
  - Live next-scan countdown decreases and fires (AC-V5/V6).
  - A settings change governs the next scan (AC-V6).
  - Backfill surfaces older-than-live-forward configs (AC-V7).
  - **Plus a full re-walk of DEMO GATE 1** to confirm no kernel regression.
- **Observations required:** every AC-V passes on the packaged app and the kernel journey still
  works. This is the v1 exit bar.
- **Context pack:** PLAN DEMO GATE 3 · PRD AC-V1..V7 · UX F1–F5 · packaged running app.
