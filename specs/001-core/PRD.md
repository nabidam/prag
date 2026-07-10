# PRD — Proxy Pool Dashboard (v1)

Derived from SPEC.md + UX.md. Preserves the Kernel / v1 / Backlog split from SPEC. Acceptance criteria are falsifiable: observable behavior in the running app. No implementation detail. Screen ids (S1–S4, M1–M2) and flow ids (F1–F5) reference UX.md.

---

## 1. User stories

### Kernel
- **US-K1** As the operator I authenticate my own Telegram account so the app can read my channels on my behalf.
- **US-K2** As the operator I enable specific channels/groups so only sources I trust are scanned.
- **US-K3** As the operator I trigger a scan and see configs get parsed then tested in real time.
- **US-K4** As the operator I see only end-to-end-verified working proxies, with latency, in a table.
- **US-K5** As the operator I copy a single local subscription URL into my V2ray client and connect.
- **US-K6** As the operator I close the app and the pool keeps refreshing on a schedule; when I return it's persisted and fresher.

### v1
- **US-V1** As the operator I speed-test the top-N lowest-latency working proxies.
- **US-V2** As the operator I see each proxy's country and flag.
- **US-V3** As the operator I filter and sort the table on every field, and copy/QR/pin/blacklist any row.
- **US-V4** As the operator I watch a live status panel (scanning / testing X of Y / next scan countdown).
- **US-V5** As the operator I tune program parameters (scan interval, concurrency, timeouts, probe URL, speed-test count).

---

## 2. Functional requirements

### 2.1 Telegram ingestion (Kernel)
- **FR-1** The app authenticates a single Telegram account via phone → code → optional 2FA password (S4), producing a persisted session reused across restarts.
- **FR-2** On first successful login and on demand ("Refresh dialogs", S2), the app seeds the channel list from the account's dialogs (channels and groups).
- **FR-3** Newly enabled channels are captured in **live-forward** mode: configs from new messages arriving after enablement are ingested automatically.
- **FR-4** The operator can run a **backfill** (M2) over the last N minutes of history for enabled channels.
- **FR-5** Telegram access is read-only: the app never sends messages, joins, or reacts.
- **FR-6** The app honors Telegram FloodWait: on a rate-limit signal it backs off for the server-specified duration and surfaces a countdown (S2 banner).
- **FR-7** Telegram access is serial per account: channels are scanned sequentially, not in parallel.

### 2.2 Config parsing (Kernel)
- **FR-8** The parser extracts `vmess://`, `vless://`, `trojan://`, and `ss://` links from message text.
- **FR-9** The parser decodes base64 subscription blobs and extracts the individual config links within.
- **FR-10** The parser handles the full transport/security matrix (TLS, REALITY, XTLS, WS, raw HTTP, gRPC, and combinations) without discarding configs it cannot fully classify.
- **FR-11** Configs are deduplicated by a normalized identity so the same proxy from multiple channels/messages appears once.

### 2.3 Test engine (Kernel)
- **FR-12** Each config is tested by launching an actual xray-core subprocess bound to a local port.
- **FR-13** Testing has two mandatory stages: (a) connectivity + latency measurement; (b) real reachability — an HTTP probe routed through the proxy. Only configs passing both are marked **working**.
- **FR-14** A config that connects but fails to route (stage b) is marked **dead**, not working.
- **FR-15** Each test runs sandboxed with a timeout and hard kill so a malformed config cannot hang or crash the engine.
- **FR-16** The test engine is a bounded worker pool of configurable size (default 20 parallel workers).
- **FR-17 (v1)** After latency testing, the top-N lowest-latency working proxies undergo an optional third **speed-test** stage; measured speed is recorded.

### 2.4 Pool, scheduling & output (Kernel)
- **FR-18** New arrivals (live-forward and backfill) are parsed then tested; passing ones are added to the working pool.
- **FR-19** A **scan** (scheduled or "Scan now") does two things: per enabled channel it reads message history since that channel's last scan (catch-up for anything live-forward missed, e.g. downtime), then it revalidates the existing working set and drops proxies that no longer pass. It never full-retests the entire historical pool each cycle.
- **FR-20** The scheduled loop and any manual/backfill scan never overlap: a single-scan lock queues or no-ops a second request while one runs.
- **FR-21** The app serves a live subscription URL, bound to localhost, returning the current working pool in standard subscription format.
- **FR-22** The operator can copy the subscription URL and export the pool (download .txt / copy all URIs) from S1.
- **FR-23** The working pool persists across app restarts.

### 2.5 Dashboard (Kernel + v1)
- **FR-24** S2 lists channels (auto-seeded, then user-managed) with enable/disable toggles that save immediately.
- **FR-25** S1 shows the working pool in a table; updates arrive live via WebSocket during scanning/testing.
- **FR-26 (v1)** The table supports free-text search and filter/sort on every field.
- **FR-27 (v1)** Each row supports copy URI, QR (M1), pin/favorite, and blacklist; pinned rows float to top, blacklisted proxies leave the working view and testing rotation.
- **FR-28 (v1)** Blacklisting applies immediately with no confirmation modal and no undo; blacklisted proxies are reviewed in the Blacklisted status view, where un-blacklisting returns them to the testing rotation.
- **FR-29 (v1)** A live status panel (status strip) shows current activity, testing X-of-Y counts, and next-scan countdown on S1–S3.
- **FR-30 (v1)** Each proxy shows country + flag from offline GeoLite2 lookup.
- **FR-31 (v1)** S3 exposes editable parameters: scan interval, parallel test workers, connect timeout, probe timeout, probe URL, speed-test top-N. Saved values apply from the next cycle.

---

## 3. Non-functional requirements

- **NFR-1 (Account safety)** All Telegram usage is read-only and rate-limit-respecting; no behavior that risks an account ban (no aggressive polling beyond configured interval, FloodWait always honored).
- **NFR-2 (Secrets)** The Telethon session file is stored outside the repo with restricted permissions; it is never logged or exposed via the API.
- **NFR-3 (Binding)** The subscription URL and all API/WebSocket endpoints bind to localhost by default; an explicit `BIND_HOST` override may expose them on a trusted LAN — the supported way for phone clients to reach `/sub`. Never public hosting.
- **NFR-4 (No auth layer)** Single-user; no login/authorization for the dashboard itself (default localhost binding is the boundary; a LAN bind assumes a trusted network).
- **NFR-5 (Density/responsiveness)** The UI is dark-first, data-dense, and remains responsive with a table of at least several hundred rows (virtualized scrolling).
- **NFR-6 (Accessibility)** UI meets WCAG AA (contrast, keyboard navigability of table and forms).
- **NFR-7 (Resource safety)** Test concurrency is bounded so testing does not exhaust local ports or thrash CPU; each subprocess is always killed after its timeout.
- **NFR-8 (Packaging)** The full stack (backend, frontend, bundled xray-core, GeoLite2 DB) runs via Docker Compose.
- **NFR-9 (Offline geo)** Country lookup uses the bundled GeoLite2 DB with no external geo API; the IP looked up is the one already resolved during connectivity testing (no separate DNS traffic for geo).

---

## 4. Validation rules

- **VR-1** Phone number: non-empty, E.164-ish (leading `+`, digits). Reject otherwise with inline error (S4).
- **VR-2** Login code: numeric, expected length; reject non-numeric.
- **VR-3** Scan interval: integer ≥ 1 minute.
- **VR-4** Parallel test workers: integer 1–100.
- **VR-5** Connect timeout / probe timeout: integer ≥ 1 second.
- **VR-6** Probe URL: valid absolute http(s) URL.
- **VR-7** Speed-test top-N: integer ≥ 0 (0 disables speed test).
- **VR-8** Backfill minutes: integer 1–10080 (≤ 7 days).
- **VR-9** Settings Save is blocked while any field fails validation; the offending field shows an inline message.

---

## 5. Error cases

- **EC-1** Invalid login code → S4 inline error "Invalid code", field retains value for retry.
- **EC-2** Wrong 2FA password → S4 inline error "Wrong password".
- **EC-3** FloodWait during login → S4 inline error with countdown; retry allowed after it elapses.
- **EC-4** FloodWait during scanning → S2 banner "Telegram rate limit — retrying in Ns" with live countdown; scan resumes automatically.
- **EC-5** Session expired/invalid mid-operation → banner on S1–S3 "Telegram session expired — scanning is paused. [Re-login]"; pool and sub URL keep serving; scheduler paused until re-login.
- **EC-6** Malformed config crashing/hanging xray probe → sandboxed test times out, subprocess killed, config marked dead; engine continues.
- **EC-7** Connects-but-won't-route → marked dead (stage b failure), not working.
- **EC-8** WebSocket disconnect → thin banner "Live updates disconnected — retrying…"; REST-backed table stays usable; reconnects automatically.
- **EC-9** Settings save failure → toast with retry; prior values remain in effect.
- **EC-10** GeoLite2 lookup miss (unknown/IPv6-only IP) → proxy shows a neutral placeholder flag; row otherwise unaffected.

---

## 6. Edge cases

- **ECg-1** Duplicate config across multiple channels → stored/shown once (dedup by normalized identity); source shows first-seen channel.
- **ECg-2** Empty pool, no channels enabled → S1 empty state with "Manage channels →" CTA.
- **ECg-3** Empty pool, channels enabled but last scan found 0 working → S1 empty state "0 working / N tested" with Scan now.
- **ECg-4** No dialogs on the account → S2 "No channels or groups found on this account."
- **ECg-5** Second scan requested while one runs → queued or no-op (single-scan lock); Scan now disabled with tooltip while running.
- **ECg-6** Backfill requested while a scan runs → queued to run after (M2 button reads "Queue backfill").
- **ECg-7** App reopened after being closed → pool loads immediately from persistence, reflecting scheduler activity that ran while closed.
- **ECg-8** IPv6-only / geo-miss proxy → still tested and served; neutral flag (see EC-10).

---

## 7. Acceptance criteria

Each is verifiable by a human operating the running app.

### Kernel
- **AC-K1** Starting the app with no session shows S4; completing phone → code (→ 2FA if prompted) lands on S1. Restarting the app does **not** ask to log in again.
- **AC-K2** On S2, the channel list is populated from the logged-in account's dialogs without manual entry; clicking "Refresh dialogs" adds any new dialogs while leaving existing toggles unchanged.
- **AC-K3** Enabling a channel and clicking "Scan now" causes the status strip to show a scanning phase then a "Testing X/Y" phase with X advancing.
- **AC-K4** After a scan, every row in the default table view corresponds to a proxy that passed both connectivity and HTTP-probe stages; a proxy that only connected but failed the probe does **not** appear.
- **AC-K5** Each working row shows a latency value in ms.
- **AC-K6** Clicking Copy on the subscription bar copies the subscription URL; opening it from a device that can reach the configured bind address returns a subscription payload listing the current working proxies; pasting it into a V2ray client (e.g. v2rayNG on a phone, via LAN bind) yields a connectable profile.
- **AC-K7** With the browser tab closed for longer than one scan interval and then reopened, S1 shows a pool that has changed (at least one added or dropped proxy) versus before closing, without a manual scan.
- **AC-K8** Feeding the same config from two enabled channels results in exactly one row for it.
- **AC-K9** Triggering a config known to hang xray does not stall other tests; that config ends up marked dead and the run completes.

### v1
- **AC-V1** With speed-test top-N = k (k>0), after a run at most the k lowest-latency working proxies show a non-empty speed value; the rest show "—".
- **AC-V2** Each working row shows a country flag+code; a geo-miss proxy shows a neutral placeholder and is still listed.
- **AC-V3** Typing in Search narrows visible rows; clicking any column header sorts by it; each protocol/country/status filter changes the visible set accordingly.
- **AC-V4** Row actions work: Copy → toast + clipboard holds that row's URI; QR → M1 shows a scannable QR of that URI; Pin → row moves to top and stays on top after re-sorting; Blacklist → row leaves the working view immediately (toast confirms); the Blacklisted status filter lists it, and un-blacklisting there returns it to the testing rotation.
- **AC-V5** The status strip shows a next-scan countdown that decreases over time and reaches a scan when it hits zero.
- **AC-V6** Changing "Parallel test workers" in S3, saving, then starting a scan results in the new value governing that scan (observably different concurrency in the status counts / timing); Save is disabled while any field is invalid.
- **AC-V7** Running a backfill (M2) over N minutes surfaces configs from messages older than the app's live-forward start, appearing in the table after testing.

---

## 8. Constraints

- Single-user, no dashboard auth; localhost binding by default, LAN opt-in via `BIND_HOST` (NFR-3, NFR-4).
- Requires bundled xray-core binary and GeoLite2 DB; runs via Docker Compose (NFR-8).
- Telegram serial-per-account; test engine bounded-concurrent (SPEC §5).
- Session file is a secret stored outside the repo (NFR-2).

---

## 9. Out of scope (v1)

Multi-user/accounts, public hosting, config-file attachments (.txt/file configs), full speed-test as a sortable metric on all proxies, light theme, localization, mobile app, notifications, desktop packaging beyond Docker, and generating/hosting proxies (this only aggregates + tests existing configs).

---

## 10. Future improvements (Backlog, ranked — not built in v1)

1. Config files/attachments (`.txt`, config-as-file).
2. Speed test as a full sortable metric across all proxies.
3. Desktop packaging (Tauri) beyond Docker.
4. Light theme / localization / notifications.
5. Multi-user / accounts.
