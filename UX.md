# UX — Proxy Pool Dashboard

Living document. Screens inform PRD requirements and the architecture contract. Screen ids (S1…) and modal ids (M1…) are referenced by PRD.md and ARCHITECTURE.md.

Design personality (from SPEC): precise, technical, dense. Patterns adapted from Linear (crisp keyboard-friendly table), Vercel/Observable (data density), Grafana (live status). Dark-first. No layouts cloned.

---

## 1. Screen inventory

| Id | Name | Type | Purpose | Entry points |
|----|------|------|---------|--------------|
| S1 | Proxies (Dashboard) | Screen | The working pool: proxy table (row selection + bulk manual test), subscription URL, live status. Home screen. | App open (default route); sidebar "Proxies" |
| S2 | Channels | Screen | Manage which Telegram channels/groups are scanned; trigger Scan now / Backfill. | Sidebar "Channels"; S1 empty-state CTA |
| S3 | Settings | Screen | Program parameters: scan interval, concurrency, timeouts, probe URL, speed-test URL, speed-test count. | Sidebar "Settings" |
| S4 | Telegram Login | Screen (full-page wizard) | Create/renew Telethon session: phone → code → optional 2FA password. | First launch with no session; session-expired banner CTA from any screen |
| M1 | QR modal | Modal | Show QR of one proxy URI for mobile-client import. | S1 row action "QR" |
| M2 | Backfill modal | Modal | Choose history window (minutes) and start a backfill scan. | S2 "Backfill" button |

Global (not a screen): persistent left sidebar (Proxies / Channels / Settings), persistent **status strip** at the top of the content area on S1–S3, transient toasts (copy confirmations, blacklist confirmations, errors).

---

## 2. Navigation map

```
App open
  │
  ├─ no valid Telegram session ──────────────► S4 Telegram Login
  │                                              │ (success)
  └─ session valid ─► S1 Proxies ◄───────────────┘
                        │  ▲
        sidebar ────────┼──┼──────────── sidebar
                        ▼  │
                     S2 Channels ──"Backfill"──► M2 ──(start)──► closes, progress in status strip
                        │
        sidebar ────────▼
                     S3 Settings

S1 row action "QR" ──► M1 (Esc / click-outside closes)
Any screen, session expires ──► banner ──"Re-login"──► S4 ──(success)──► back to previous screen
```

Sidebar is always visible on S1–S3. S4 has no sidebar (nothing else works without a session).

---

## 3. Screens

### S1 — Proxies (Dashboard)

Regions, top to bottom:

```
┌────────┬──────────────────────────────────────────────────────────┐
│        │ STATUS STRIP: ● Idle · next scan in 12m   |  42 working  │
│ SIDE   ├──────────────────────────────────────────────────────────┤
│ BAR    │ SUBSCRIPTION BAR:                                        │
│        │  http://127.0.0.1:8000/sub   [Copy]  [Export ▾]          │
│ Proxies├──────────────────────────────────────────────────────────┤
│ Channels TOOLBAR: [Search…] [Protocol ▾] [Country ▾] [Status ▾]   │
│ Settings         [☆ pinned only]                 [Columns ▾]      │
│        ├──────────────────────────────────────────────────────────┤
│        │ BULK BAR (only when ≥1 selected): 2 selected             │
│        │   [Test latency] [Speed test] [Deselect all]             │
│        ├──────────────────────────────────────────────────────────┤
│        │ PROXY TABLE (fills remaining height, virtual-scrolls)    │
│        │ ☐ ● | 🇩🇪 DE | vless | host:443 | remark | 87ms | ch | 2m│
│        │ ☑ ↻ testing… | 🇳🇱 NL | vmess | host:8443| … | ch | 5m  │
│        │  …   hover row → inline actions: [copy] [QR] [☆] [⊘]     │
└────────┴──────────────────────────────────────────────────────────┘
```

- **Status strip** (top, persistent): one line — current activity (`Idle`, `Scanning @channel…`, `Testing 34/120`, `Revalidating 12 working…`), next scheduled scan countdown, working-pool count. Live via WebSocket. This is where the eye goes first when a scan is running; otherwise the table is the focal point.
- **Subscription bar**: the live sub URL (host = configured bind address; default 127.0.0.1) as selectable monospace text, primary action **Copy** (one click, toast confirms). Export ▾ offers "Download .txt" and "Copy all URIs".
- **Toolbar**: free-text search (matches remark/address/channel), dropdown filters for protocol, country, status (working / dead / untested / blacklisted — default view shows **working only**), pinned-only toggle. Every column sortable by clicking its header; default sort latency ascending, pinned rows always float to top.
- **Proxy table** (primary region): compact dense rows. Leading **selection checkbox** column + header select-all (scoped to the current filtered/sorted view). Columns: status dot, country flag+code, protocol, address:port, remark (truncated, full on hover), latency ms, speed (only if speed-tested, else "—"), source channel, last-tested relative time. While a manual test runs, the selected rows' status cell shows a transient **`↻ testing…`** badge (WS-driven, cleared on completion/reconnect). Row hover reveals actions: copy URI, QR (→ M1), pin toggle, blacklist. Blacklist applies immediately (toast confirms — no confirm modal, no undo); review/restore via Status filter → Blacklisted.
- **Bulk test bar** (inline, appears above the table when ≥1 row selected; hidden at 0): selection count + **Test latency** / **Speed test** (both → `POST /api/proxies/test` for the selected ids) + **Deselect all**. Results arrive live over WS (no page reload); selection clears on success. Hidden in the Blacklisted status view (blacklisted proxies never enter a test batch).

States:
- **Empty (no channels enabled)**: table area shows "No channels enabled yet" + button **Manage channels →** (to S2).
- **Empty (channels enabled, pool empty)**: "No working proxies yet — last scan found 0 working / N tested" + **Scan now** button.
- **Loading (initial fetch)**: skeleton rows in table, status strip shows "Connecting…".
- **Error — WebSocket lost**: thin banner under status strip "Live updates disconnected — retrying…"; table stays usable (REST still works).
- **Error — Telegram session expired**: prominent banner "Telegram session expired — scanning is paused. [Re-login]" (→ S4). Pool and sub URL keep serving.

### S2 — Channels

```
┌────────┬──────────────────────────────────────────────────────────┐
│ SIDE   │ STATUS STRIP (same as S1)                                │
│ BAR    ├──────────────────────────────────────────────────────────┤
│        │ HEADER: Channels        [Refresh dialogs] [Backfill] [Scan now] │
│        ├──────────────────────────────────────────────────────────┤
│        │ TOOLBAR: [Search…]  [enabled only ⬜]                     │
│        ├──────────────────────────────────────────────────────────┤
│        │ CHANNEL TABLE                                            │
│        │ [✓] @configs_daily   channel   1.2k members  last scan 4m│
│        │ [ ] @some_group      group     …             never       │
└────────┴──────────────────────────────────────────────────────────┘
```

- **Header actions**: **Scan now** is the primary action (starts a scan of enabled channels; disabled with tooltip "scan already running" while one runs). **Backfill** opens M2. **Refresh dialogs** re-seeds the list from the Telegram account (new dialogs appear unchecked; existing rows and their toggles untouched).
- **Channel table**: leftmost column shows row selection checkboxes (for bulk actions); per-row enabled toggle checkbox; title/@username, type (channel/group), member count, last-scanned relative time, configs-found count. Toggling enabled saves immediately (no save button). Header checkbox selects/deselects all currently-visible rows under the active search filter. Sortable by title / last scanned / configs found.
- **Bulk action bar** (appears above table when rows selected): displays selection count and "Enable selected" / "Disable selected" buttons; hidden when 0 rows selected.
- Eye goes first to the selection column — enabling channels is this screen's job; bulk actions let users act on many at once.

States:
- **Empty (first visit, auto-seed running)**: spinner + "Loading your Telegram dialogs…".
- **Empty (no dialogs)**: "No channels or groups found on this account."
- **Loading**: skeleton rows.
- **Error (Telegram unreachable / FloodWait)**: banner "Telegram rate limit — retrying in 43 s" (countdown from FloodWait value); table shows last-known list, read-only refresh disabled.

### S3 — Settings

```
┌────────┬──────────────────────────────────────────────┐
│ SIDE   │ STATUS STRIP                                 │
│ BAR    ├──────────────────────────────────────────────┤
│        │ Scanning                                     │
│        │   Scan interval (min)        [ 15 ]          │
│        │ Testing                                      │
│        │   Parallel test workers      [ 20 ]          │
│        │   Connect timeout (s)        [ 5 ]           │
│        │   Probe timeout (s)          [ 10 ]          │
│        │   Probe URL                  [ https://…  ]  │
│        │   Speed-test URL             [ https://…  ]  │
│        │   Speed-test top N           [ 10 ]          │
│        │                                              │
│        │              [Save]   (dirty-state only)     │
└────────┴──────────────────────────────────────────────┘
```

- Single form, grouped by section (Scanning / Testing). Each field shows its default as placeholder and inline validation (range hints, e.g. "1–100"). **Save** enabled only when dirty; toast confirms; new values apply from the next scan/test cycle.
- Eye goes to first field group; Save is bottom-anchored.

States:
- **Loading**: skeleton form.
- **Error (validation)**: inline red message under the offending field; Save blocked.
- **Error (save failed)**: toast with retry.

### S4 — Telegram Login

Full-page centered wizard, three sequential steps, no sidebar:

```
        ┌──────────────────────────────┐
        │  Connect Telegram            │
        │  Step 1 of 3                 │
        │                              │
        │  Phone number                │
        │  [ +49…            ]         │
        │                              │
        │            [Send code →]     │
        └──────────────────────────────┘
```

- **Step 1**: phone number → "Send code". **Step 2**: 5-digit code input → "Verify". **Step 3** (only when account has 2FA): password input → "Sign in". Success → redirect to S1 (or back to the screen the expired-session banner came from). Each step shows one field and one primary button; back link to previous step.
- Eye goes to the single input field; primary button directly under it.

States:
- **Loading**: button shows spinner, field disabled while request is in flight.
- **Error**: inline message under the field, exact-cause text ("Invalid code", "FloodWait — try again in 30 s", "Wrong password"). Field stays filled for correction.

### M1 — QR modal

Centered modal: proxy remark as title, large QR of the full URI, the URI in monospace beneath it, [Copy URI] button. Esc / click-outside / × closes. Eye: the QR.

### M2 — Backfill modal

Centered modal: "Backfill history" title, one numeric field **Minutes of history** (default 60, validated 1–10080), note "Scans enabled channels' history; runs after any current scan finishes." Primary [Start backfill], secondary [Cancel]. On start: modal closes, status strip shows backfill progress. If a scan is already running, the button reads [Queue backfill].

---

## 4. Key flows

### F1 — Kernel journey (first run → connected client)

1. User opens app → no session → sees **S4** step 1.
2. User enters phone, taps **Send code** → system sends Telegram code, advances to step 2.
3. User enters code (and 2FA password if step 3 appears) → system creates session, redirects to **S1**.
4. S1 is empty-state "No channels enabled yet" → user clicks **Manage channels →** → sees **S2** with dialogs auto-seeding, then listed.
5. User checks 3 channels → system saves each toggle instantly (row shows enabled state).
6. User clicks **Scan now** → system starts scan; status strip switches to `Scanning @channel…` then `Testing 34/120`; Scan now becomes disabled.
7. User navigates to **S1** (or stays — strip is global) → working proxies stream into the table live, each row appearing with flag, latency, source channel.
8. User clicks **Copy** in the subscription bar → toast "Subscription URL copied" → pastes into v2rayNG → client connects.
9. User closes the browser tab. Scheduler keeps scanning/testing server-side.
10. User reopens later → **S1** loads the persisted pool immediately (fresher: dead ones gone, new ones present); status strip shows `Idle · next scan in Nm`.

### F2 — Daily check + single-proxy grab

1. User opens app → **S1**, table sorted by latency, working-only view.
2. User sees a low-latency 🇩🇪 row, hovers → row actions appear.
3. User clicks **QR** → **M1** opens with the QR; user scans it with phone client; system: nothing else, modal closes on Esc.
4. (Alternative: user clicks **copy** → toast "URI copied".)

### F3 — Backfill a newly added channel

1. User on **S2** clicks **Refresh dialogs** → new channel appears unchecked.
2. User checks it → saved instantly.
3. User clicks **Backfill** → **M2** opens; user sets 240 minutes, clicks **Start backfill**.
4. Modal closes; status strip shows `Backfilling 4 channels · testing 12/58` (backfill always covers all enabled channels — dedup makes re-reading old channels a no-op); found configs stream into S1's table as they pass testing.

### F4 — Curate the pool

1. User on **S1** filters Protocol=vless, sorts by latency.
2. User pins two favorites (☆) → they float to the top and survive re-sorts.
3. User selects a few rows via the checkboxes → bulk bar appears → clicks **Speed test** (or **Test latency**) → those rows show `↻ testing…`, then refresh live with fresh latency/speed (dead ones drop out); selection clears.
4. User blacklists a flaky row (⊘) → row leaves the working view instantly; toast "Blacklisted".
5. User opens Status filter → "Blacklisted" to review; unchecking blacklist there restores a proxy to testing rotation.

### F5 — Session expiry recovery

1. Scheduler hits an expired session → banner appears on S1–S3: "Telegram session expired — scanning is paused. [Re-login]"; pool and sub URL keep working.
2. User clicks **Re-login** → **S4** step 1 (phone prefilled).
3. User completes steps → system resumes the scheduler → banner gone, status strip shows next scan countdown.

---

## 5. Density & hierarchy notes

**S1 Proxies** — everything about the *working set* is zero-click: sub URL copy, live status, the table itself. One click away: filters, sort, row actions (hover-revealed to keep rows dense), Export menu, row selection + bulk test bar (bar hidden at 0 selected, same pattern as S2). Deliberately buried: dead/untested/blacklisted proxies (behind the Status filter — the default view is the answer to "what works right now"), column show/hide (Columns ▾), full URI text (hover/QR/copy only — never a visible column, it's noise).

**S2 Channels** — enable/disable and Scan now are zero-click; the bulk action bar is zero-click when visible (hidden when 0 rows selected). One click away: Backfill (modal — it needs a parameter), Refresh dialogs. Deliberately buried: nothing hidden; this screen is small. Disabled dialogs are shown (not hidden) so enabling is one click, but the "enabled only" toggle lets power users collapse long dialog lists.

**S3 Settings** — deliberately one flat form; no tabs, no advanced-mode disclosure — there are only ~7 knobs and hiding any of them costs more than it saves. Everything one click from sidebar.

**S4 Login** — one field per step, nothing else on screen. Error text inline, never a toast (user must correct the field).

**Global** — status strip is visible on every main screen so a running scan is never invisible; its detail (per-channel progress, X/Y counts) lives in the strip text itself, not a separate log view (backlog).
