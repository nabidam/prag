# SPEC — Proxy Pool Dashboard (v1)

## 1. Core promise
A self-hosted dashboard that watches your Telegram channels, harvests every V2ray/Xray config posted there, actually tests which ones work, and serves you a live subscription URL of only the working ones.

## 2. Kernel (pointless without these)
1. **Telegram ingestion (Telethon / MTProto)** — log in as the user, list their dialogs, scan selected channels+groups for configs. Two modes: **(1) live-forward** (default) — capture configs from new messages as they arrive; **(2) backfill** (optional, dashboard-invoked) — scan the last N minutes of history.
2. **Config parser** — extract `vmess://`, `vless://`, `trojan://`, `ss://` links and base64 subscription blobs across the full transport/security matrix (TLS, REALITY, XTLS, WS, raw HTTP, gRPC…). Deduplicate.
3. **Real test engine** — spawn actual `xray-core` per config on a local port; two stages: (a) connectivity + latency, (b) real reachability (route a probe HTTP request through it). Only end-to-end-verified configs count as "working".
4. **Fresh working pool + output** — live-forward loop (new config → parse → test → update pool) + periodic revalidation of the working set, plus a manual **backfill** button; serve a live local **subscription URL** and an export/copy action.
5. **Dashboard** — channel manager (auto-seeded from account dialogs, then user-managed) + proxy table showing the working pool.

### Kernel journey (walking-skeleton + demo-gate script)
Open dashboard → channels auto-populate from my Telegram account → I enable 3 → hit **Scan now** → live status shows parsing then testing X/Y → working proxies appear in the table with latency → I copy the **subscription URL** into v2rayNG and it connects → I close the app → the scheduler keeps scanning/testing in the background → I reopen later → the pool is still there and fresher, dead ones dropped, new working ones added.

## 3. v1 (built on top of kernel)
- Optional 3rd test stage: **speed test top-N** by latency.
- **Country detector** (offline GeoLite2) + flag per proxy.
- Proxy table full control: **filter/sort on every field**, per-row **copy + QR**, **pin/favorite**, **blacklist**.
- **Live status** panel (scanning / testing X of Y / next scan in N).
- **Settings page** — configurable program parameters (scan interval, concurrency, test timeouts, probe URL, speed-test count).

## Backlog (ranked)
1. Config files/attachments (`.txt`, config as file).
2. Speed test as full sortable metric on all proxies.
3. Desktop packaging (Tauri) beyond Docker.
4. Light theme / localization / notifications.
5. Multi-user / accounts.

## 4. Edge cases
Duplicate configs across channels (dedup by normalized identity); Telegram FloodWait / rate limits; expired or invalid session; malformed config crashing xray probe (sandbox per test, timeout+kill); connects-but-won't-route (why stage b exists); geo miss / IPv6; empty pool state.

## 5. Non-functional + constraints
- **Don't get the account banned**: read-only usage, honor FloodWait/backoff, no spammy scanning.
- **Credentials**: Telethon session file = secret; store outside repo, restrict perms; sub URL and API bind to localhost by default — explicit LAN bind (`BIND_HOST`) is the supported way for a phone client on the trusted network to reach `/sub`. Never public hosting.
- Requires bundled `xray-core` binary + GeoLite2 DB. Single-user, no auth layer.

### Concurrency & scan model
- **Test engine** = bounded asyncio worker pool. Each test = 1 xray-core subprocess + 1 local port + 1 probe. Default **N=20** parallel workers, configurable. Too-high N causes port exhaustion / CPU thrash / false-dead configs, so N is a real tuning knob. Each probe has a timeout + hard kill.
- **Telegram** = serial per account (one session, honor FloodWait). Channels scanned sequentially; not parallelized.
- **Single-scan lock** — scheduled loop and manual/backfill scans never overlap; a second request queues or no-ops while one runs.
- **Retest policy** — test **new arrivals** as they come; **periodically revalidate the working set** and drop dead ones. Never full-retest the entire historical pool each cycle.
- **Scan definition** — a scan (scheduled or "Scan now") = per enabled channel, read message history since that channel's last scan (catch-up for anything live-forward missed, e.g. downtime), then revalidate the working set. Live-forward covers real-time arrivals; backfill covers arbitrary user-chosen windows.

## 6. Tech stack
Backend **Python / FastAPI + asyncio**, **SQLite**, **Telethon**, `xray-core` subprocess, **GeoLite2** (offline geo). Frontend **React + TypeScript + Vite + shadcn/ui (Tailwind)**, live updates via WebSocket. Packaged with **Docker Compose** (bundles xray-core + geo DB; one backend service also serves the built frontend).

## 7. Design direction
Personality: **precise, technical, dense**. References: **Linear** (crisp table, keyboard feel), **Vercel/Observable** dashboards (data density), **Grafana** (live-metrics status). Data-dense compact rows. **Dark-first**. Accessibility floor **WCAG AA**.

## 8. Out of scope (v1)
Multi-user/accounts, public hosting, config-file attachments, full speed-test metric, light theme, localization, mobile app, generating/hosting proxies (this only aggregates + tests existing ones).
