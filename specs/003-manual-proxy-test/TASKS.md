---
status: ready
---

# TASKS — 003 Manual proxy test (selected)

Route B delta on top of `specs/001-core` + `specs/002-channel-bulk-actions`. No
walking-skeleton milestone — 6 small, sequential tasks on an already-running
app (Tasks 1-5 build; Task 6 is the demo gate). Gate-passed impact analysis in
SPEC.md is the source of truth for the seams reused here; every backend seam
below already exists and is quoted in the interfaces blocks.

Design spine (from the gate): a manual test is a **scoped revalidation over
selected proxy ids** — `run_manual_test` mirrors `revalidate_working_set`'s
reparse→test→persist loop but over an explicit id set, and takes the
single-scan lock with **`run_backfill`'s blocking-acquire shape** (queue behind
a running scan), NOT `run_scan`'s drop-when-busy shape. `mode:"speed"` forces
stage-c on the whole selected set (bypasses the scheduler's `_speed_test_top_n`
gate, which lives in the scheduler, not the engine). No new WS message type.

---

## Task 1 — Backend: repo reads/mutations for a selected-id test batch

**Objective:** The two additive `pool/repo.py` primitives the gate flagged, so
the scheduler can test an arbitrary set of proxy ids and flip failures to dead
regardless of their prior status.

**Inputs:** `conn: sqlite3.Connection`, `ids: Sequence[int]` /
`identity: str`, `tested_at: int`
**Outputs:** `list[ProxyRow]` for existing ids; `int | None` flipped id.

**Dependencies:** none

**Files to modify:**
- `backend/app/pool/repo.py` — add:
  - `list_proxies_by_ids(conn, ids: Sequence[int]) -> list[ProxyRow]` — return
    the `ProxyRow`s whose `id` is in `ids` (any status). Placed near
    `list_proxies` (repo.py:397). The route computes missing ids by diffing the
    returned rows' ids against the request (same all-or-nothing shape
    `patch_channels_bulk` uses off `list_channels`).
  - `mark_proxy_tested_dead(conn, identity: str, *, tested_at: int) -> int | None`
    — a sibling of `mark_proxy_dead` (repo.py:313) that flips a proxy to `dead`
    from **any status except `blacklisted`** (`WHERE status != 'blacklisted'`),
    so a selected `untested`/`dead` row that fails a manual test also flips.
    Same SELECT-then-UPDATE + `fail_count`+1 + `last_tested` shape as
    `mark_proxy_dead`; returns the flipped id or `None`. **Never touches
    `blacklisted`** (user intent is preserved, same rule `mark_proxy_dead` keeps).

**Acceptance criteria (observable):**
- A unit test seeds proxies with mixed statuses (`working`, `untested`,
  `blacklisted`), calls `list_proxies_by_ids(conn, [id1, id2])` and asserts it
  returns exactly those two rows regardless of status; calling with a
  nonexistent id simply omits it (no raise).
- A unit test seeds an `untested` proxy, calls
  `mark_proxy_tested_dead(conn, identity, tested_at=T)`, and asserts the row is
  now `status='dead'`, `fail_count` incremented, `last_tested=T`, and its id
  returned. Seeding a `blacklisted` proxy and calling the same returns `None`
  and leaves it `blacklisted`.

**Interfaces:**
- CONSUMES: `ProxyRow` (existing dataclass, repo.py:349), `sqlite3.Connection`.
- PRODUCES:
  ```python
  def list_proxies_by_ids(conn: sqlite3.Connection, ids: Sequence[int]) -> list[ProxyRow]
  def mark_proxy_tested_dead(conn: sqlite3.Connection, identity: str, *, tested_at: int) -> int | None
  ```
  Tasks 2 and 3 call these.

**Context pack (hints, verify against real files):**
- `backend/app/pool/repo.py` — read `list_proxies` (397), `mark_proxy_dead`
  (313), `ProxyRow` (349), and `set_channels_enabled` (166) for the
  existing-id-diff precedent.
- ARCHITECTURE.md §3 (proxies schema — `status`/`fail_count`/`last_tested`
  columns; no schema change), §2 (`pool/repo.py` = the only module with SQL).

**Estimated difficulty:** small (~40-60 lines incl. tests)

**Status:** DONE — commit `4052daf`. Verification evidence: `pytest
backend/tests/test_pool_repo.py -q` → 6 passed, exercising both acceptance
criteria (mixed-status id-set fetch incl. a missing id omitted with no
raise; `mark_proxy_tested_dead` on an `untested` row observed flipping
`status='dead'`, `fail_count` 2→3, `last_tested=T`, returning the id; on a
`blacklisted` row observed returning `None` and leaving `status`
unchanged). Full backend suite (`pytest -q` in `backend/`) ran before/after:
52 failed/115 passed baseline (pre-existing, unrelated to this change) vs
46 failed/121 passed after — the 6 new tests all pass and no other test
regressed. `ruff check`/`ruff format --check`/`mypy` clean on both files.

---

## Task 2 — Backend: `Scheduler.run_manual_test(proxy_ids, mode)`

**Objective:** The manual-test orchestration entry: reparse selected proxies'
stored `raw_uri`, test them (latency, or latency+forced speed), persist fresh
results, drop failures — under the single-scan lock, queuing behind a running
scan.

**Dependencies:** Task 1 (`list_proxies_by_ids`, `mark_proxy_tested_dead`)

**Files to modify:**
- `backend/app/scheduler/loop.py` — add `async def run_manual_test(self,
  proxy_ids: Sequence[int], mode: Literal["latency", "speed"]) -> None`, placed
  after `run_backfill` (loop.py:900). Blocking-lock shape:
  `async with self._lock: await self._run_manual_test_body(proxy_ids, mode)` —
  exactly `run_backfill`'s shape (loop.py:900-917), so a manual test requested
  while a scan/backfill runs sits in the lock's FIFO queue and starts when the
  scan's `finally` releases it. Body sets `self._state = "testing"` (reuse the
  existing phase literal — no new `state` value), publishes status, then:
  - `rows = await db.to_thread(repo.list_proxies_by_ids, self._conn, list(proxy_ids))`
  - reparse each `row.raw_uri` via `extract_configs` → `ParsedConfig` (lossless,
    same as `revalidate_working_set`, loop.py:709); skip+warn any that no longer
    parse.
  - `results = await test_configs(configs, ...)` using fresh
    `repo.get_all_settings` (same param wiring as `revalidate_working_set`).
  - `if mode == "speed":` `await speed_test_configs(configs_of_working, ...)` on
    the working subset (all of them — **no `_speed_test_top_n` gate**), keyed by
    identity, feeding `ProxyUpsert.speed_kbps` (latency mode leaves `speed_kbps`
    unset → preserved by upsert).
  - working results → `_country_codes_for` + `repo.upsert_working_proxies` +
    one `proxy_upsert` per touched row (same publish loop as
    `revalidate_working_set`, loop.py:787-800).
  - failing results → `repo.mark_proxy_tested_dead(identity)` + `proxy_remove
    {id}` per flipped row (Task 1's variant, NOT `mark_proxy_dead` — the
    selected set may include non-`working` rows).
  - `finally:` reset `self._state="idle"` + publish status (mirror
    `_run_backfill_body`'s finally, loop.py:1065).

**Acceptance criteria (observable):**
- A test constructs a `Scheduler` with a stub telegram + a fake engine that
  returns `working` for a seeded proxy, calls `run_manual_test([id], "latency")`,
  and asserts the proxy's `latency_ms`/`last_tested` are refreshed in the DB and
  a `proxy_upsert` was published for it.
- With the fake engine returning `dead` for a seeded `untested` proxy,
  `run_manual_test([id], "latency")` flips it to `dead` and publishes
  `proxy_remove {id: <that id>}`.
- With `mode="speed"` and a fake `speed_test_configs` returning a kbps value,
  the persisted row's `speed_kbps` is set even when the scheduler's
  `speedtest_top_n` setting is `0` (proves the top-N gate is bypassed).
- A test that holds the lock (start a `run_backfill` on a slow fake engine, then
  call `run_manual_test`) shows the manual test runs only after the backfill
  releases the lock (queued, not concurrent).

**Interfaces:**
- CONSUMES:
  ```python
  # Task 1
  repo.list_proxies_by_ids(conn, ids) -> list[ProxyRow]
  repo.mark_proxy_tested_dead(conn, identity, *, tested_at) -> int | None
  # existing seams (loop.py already imports these)
  extract_configs(text) -> list[ParsedConfig]
  test_configs(configs, *, xray_bin, test_workers, connect_timeout_s, probe_timeout_s, probe_url) -> list[TestResult]
  speed_test_configs(configs, *, xray_bin, test_workers, connect_timeout_s, probe_timeout_s, probe_url) -> list[SpeedResult]
  repo.upsert_working_proxies(conn, proxies: Sequence[ProxyUpsert]) -> int
  repo.get_all_settings(conn) -> dict[str, str]
  self._lock, self._publish, self._publish_status, self._country_codes_for  # loop.py
  ```
- PRODUCES:
  ```python
  async def run_manual_test(self, proxy_ids: Sequence[int], mode: Literal["latency","speed"]) -> None
  ```
  Task 3's route schedules this.

**Context pack (hints):**
- `backend/app/scheduler/loop.py` (full file — `revalidate_working_set`
  681-807 is the reparse→test→dead/upsert loop to mirror; `run_backfill`
  900-917 is the lock shape; `_speed_test_top_n` 335-368 shows the gate being
  bypassed; `_run_backfill_body` finally 1065-1070).
- ARCHITECTURE.md §2 (scheduler = sole orchestrator; API never calls the engine
  directly — this method is what the route calls into), §4 (WS `status`/
  `proxy_upsert`/`proxy_remove` payload shapes — reused, no new type), §7
  (single-scan lock always released in `finally`).

**Estimated difficulty:** medium (~90-130 lines incl. tests)

**Status:** DONE — commit `5c0faa9`. Verification evidence: `pytest
backend/tests/test_scheduler_manual_test.py -q` → 5 passed, exercising all
four acceptance criteria (latency mode refreshing `latency_ms`/
`last_tested` on an already-`working` proxy + a `proxy_upsert` observed on
the event queue; an `untested` proxy flipped to `dead` with `fail_count`
incremented + a `proxy_remove {id}` observed; `mode="speed"` with
`speedtest_top_n=0` still invoking stage-c and persisting `speed_kbps`
[plus a companion test proving latency mode never calls stage-c]; a manual
test requested while `run_backfill` holds the single-scan lock observed
still-pending after 50 cooperative yields with `scheduler.state ==
"backfilling"`, then completing only after the backfill's lock release).
Full backend suite `pytest -q` in `backend/`: 172 passed (167 baseline + 5
new), no regressions. `ruff check`/`ruff format --check`/`mypy` clean on
both files.

---

## Task 3 — Backend: `POST /api/proxies/test` route + request model

**Objective:** New endpoint validating the id batch all-or-nothing (404 on any
missing id, matching `PATCH /api/proxies/{id}`) and scheduling
`run_manual_test`, returning `202 started/queued` off an `is_scanning` snapshot.

**Dependencies:** Task 1 (`list_proxies_by_ids`), Task 2 (`run_manual_test`)

**Files to modify:**
- `backend/app/api/models.py` — add `ProxyTestRequest(BaseModel)` with
  `proxy_ids: list[int]` and `mode: Literal["latency", "speed"]`, placed near
  `ProxyPatchRequest` (models.py:213). Reuse the existing `ScanStartResponse`
  (models.py:139, `status: Literal["started","queued"]`) for the 2xx body. If
  Pydantic validation of `mode` needs a `_FIELD_TO_CODE` entry to surface a
  clean `400`, add `"mode"` there (same as `BackfillRequest`'s `minutes`).
- `backend/app/api/routes.py` — add `@scan_router.post("/proxies/test",
  status_code=202)` (scan_router owns `/api/proxies`, routes.py:423/454),
  placed after `patch_proxy` (routes.py:454-472). Logic:
  - resolve scheduler off app state (same helper `start_scan`/`start_backfill`
    use, routes.py:341-377).
  - `rows = repo.list_proxies_by_ids(conn, body.proxy_ids)`; `found =
    {r.id for r in rows}`; if any requested id ∉ `found`, raise
    `ProxyNotFound(missing_first)` (reuse existing exception, routes.py:145 +
    handler 598-599) — **before** scheduling anything (all-or-nothing).
  - `already = scheduler.is_scanning`; schedule `run_manual_test(body.proxy_ids,
    body.mode)` the same fire-and-return way `start_backfill` schedules
    `run_backfill` (routes.py:362-377); return `ScanStartResponse(status=
    "queued" if already else "started")`.

**Acceptance criteria (observable):**
- `POST /api/proxies/test {"proxy_ids":[id1,id2],"mode":"latency"}` against 2
  real proxies returns `202 {"status":"started"}` (via `TestClient`), and the
  scheduler's `run_manual_test` is invoked with those ids + mode (assert via a
  spy/fake scheduler on app state).
- Same call with one nonexistent id (`[id1, 999999]`) returns `404 not_found`
  with the existing error envelope, and `run_manual_test` is **never** invoked
  (no partial test).
- `{"mode":"sideways"}` (not latency|speed) returns `400`.
- When `scheduler.is_scanning` is true, the call returns `202
  {"status":"queued"}`.

**Interfaces:**
- CONSUMES:
  ```python
  repo.list_proxies_by_ids(conn, ids) -> list[ProxyRow]   # Task 1
  Scheduler.run_manual_test(proxy_ids, mode)              # Task 2
  Scheduler.is_scanning: bool                             # loop.py:230
  ProxyNotFound                                           # routes.py:145
  ```
- PRODUCES:
  ```
  POST /api/proxies/test
  body:   {proxy_ids: int[], mode: "latency"|"speed"}
  202:    {status: "started"|"queued"}
  404:    not_found (any id in proxy_ids doesn't exist — whole batch rejected)
  400:    validation (mode not latency|speed)
  ```
  Task 4 (frontend hook) calls this exact shape.

**Context pack (hints):**
- `backend/app/api/routes.py` (scan_router block ~341-472: `start_scan`,
  `start_backfill`, `patch_proxy`; exception handler 598-599).
- `backend/app/api/models.py` (`ScanStartResponse` 139, `ProxyPatchRequest`
  213, `BackfillRequest` 149 for the `_FIELD_TO_CODE` precedent).
- ARCHITECTURE.md §4 (Proxies/pool route table — this task adds a row; note for
  doc sync after merge, don't edit ARCHITECTURE.md now), §7 (trust boundary =
  API layer validates the body).

**Estimated difficulty:** small (~50-70 lines incl. tests)

**Status:** DONE — commit `622f2a1`. Verification evidence: `pytest
backend/tests/test_manual_test_route.py -q` → 4 passed, exercising all four
ACs via `TestClient` against a spy `FakeScheduler` on app state (202
`started` + `run_manual_test` observed invoked with the exact ids+mode; one
nonexistent id → 404 `not_found` with `run_manual_test.calls == []`
[never invoked]; `mode:"sideways"` → 400 `invalid_mode`; `is_scanning=True`
→ 202 `queued` with `run_manual_test` still invoked). Full backend suite
`pytest -q` in `backend/`: 176 passed (172 baseline + 4 new), no
regressions. `ruff check`/`ruff format --check`/`mypy` clean on
`app/api/models.py`, `app/api/routes.py`, and the new test file.

---

## Task 4 — Frontend: `useTestProxies` mutation hook

**Objective:** `lib/api.ts` mutation wrapping `POST /api/proxies/test`. No
optimistic update — results arrive live over WS (`proxy_upsert`/`proxy_remove`
already handled by `lib/ws.ts` into `PROXIES_KEY`); the hook just fires the
request and invalidates on settle.

**Dependencies:** Task 3 (endpoint contract)

**Files to modify:**
- `frontend/src/lib/api.ts` — add `useTestProxies`, placed near the other proxy
  mutations `usePinProxy`/`useSetProxyStatus` (api.ts:387-457). Body sent:
  `{proxy_ids: ids, mode}`. `onSettled` → `invalidateQueries({queryKey:
  PROXIES_KEY})` (api.ts:339). No `onMutate` optimistic write (unlike
  pin/blacklist) — a test's outcome isn't known client-side until WS pushes it.

**Acceptance criteria (observable):**
- Calling `mutate({ ids: [1,2], mode: "latency" })` POSTs `/api/proxies/test`
  with `{"proxy_ids":[1,2],"mode":"latency"}` (verify via build + code review /
  a mocked-fetch test); on settle it invalidates `PROXIES_KEY` so the table
  refetches fresh latency/speed even if a WS frame was missed.
- `frontend` `npm run build` (`tsc -b --noEmit && vite build`) passes with the
  declared signature type-checking against `useMutation`'s generics and the
  Task 5 call site.

**Interfaces:**
- CONSUMES: `POST /api/proxies/test` (Task 3's exact contract above),
  `ApiError`/`apiFetch` (api.ts:1-60), `PROXIES_KEY` (api.ts:339).
- PRODUCES:
  ```ts
  function useTestProxies(): UseMutationResult<
    { status: "started" | "queued" },
    ApiError,
    { ids: number[]; mode: "latency" | "speed" }
  >
  ```
  Task 5 (Proxies.tsx) calls this.

**Context pack (hints):**
- `frontend/src/lib/api.ts` (lines 1-60 `ApiError`/`apiFetch`; 387-457
  `usePinProxy`/`useSetProxyStatus` for the mutation shape; 481+ `useStartScan`
  for a non-optimistic `202 {status}` mutation to mirror most closely).
- ARCHITECTURE.md §4 (WS events already drive `PROXIES_KEY` — this hook does not
  hand-write proxy rows), §5 (no component-hierarchy edit needed here).

**Estimated difficulty:** small (~25-40 lines)

**Status:** DONE — commit `4fcf3f6`. Verification evidence: `npm run build`
(`tsc -b --noEmit && vite build`) in `frontend/` passes clean — the declared
`useTestProxies(): UseMutationResult<{status:"started"|"queued"}, ApiError,
{ids:number[]; mode:"latency"|"speed"}>` signature type-checks against
`useMutation`'s generics with no cast. Code review: body sent is
`{proxy_ids: ids, mode}` via `apiFetch`; no `onMutate`; `onSettled` calls
`invalidateQueries({queryKey: PROXIES_KEY})`, matching `useStartScan`'s
non-optimistic shape. Only `frontend/src/lib/api.ts` modified.

---

## Task 5 — Frontend: S1 selection column + bulk test bar

**Objective:** `ProxyTable.tsx` gets a selection checkbox column + header
select-all; `Proxies.tsx` owns selection state and renders an inline bulk action
bar with **Test latency** and **Speed test** buttons when `selectedIds.size >
0`. Direct mirror of the 002 Channels pattern (`ChannelTable`/`Channels.tsx`),
adapted to S1's dense virtualized table.

**Dependencies:** Task 4 (`useTestProxies`)

**Files to modify:**
- `frontend/src/components/ProxyTable.tsx` — add a leading selection checkbox
  column (a `<th>`/`<td>` before the existing status-dot column, ProxyTable.tsx
  ~258-260) with a header select-all checkbox. New props: `selectedIds:
  ReadonlySet<number>`, `onToggleSelect: (id: number) => void`,
  `onToggleSelectAll: (checked: boolean) => void`. Header checkbox
  checked/indeterminate computed from `props.proxies` (which the page passes as
  `sorted`).
- `frontend/src/pages/Proxies.tsx` — add `selectedIds` state (`Set<number>`,
  same pattern as `pinningIds`/`blacklistingIds`, Proxies.tsx:134-135), an
  inline bulk bar above the table shown when `selectedIds.size > 0` reading
  `"{n} selected"` with **Test latency** / **Speed test** buttons wired to
  `useTestProxies` (`{ ids: Array.from(selectedIds), mode }`), a **Deselect
  all**, and select-all wired against `sorted` (Proxies.tsx:170-178, the
  filtered+sorted array — NOT raw `proxies`). Clear `selectedIds` on mutation
  success (action bar, not a status view — matches 002 Task 4's choice).
- **Blacklisted exclusion:** the bulk test actions operate on the current view;
  when the Status filter is `blacklisted`, either hide the test buttons or omit
  blacklisted ids from the fired batch (backend also refuses to flip
  blacklisted via Task 1, so either is safe — pick hiding the buttons in the
  blacklisted view for a clear affordance).

**Acceptance criteria (observable):**
- With 0 rows selected, no bulk bar renders.
- Checking 2 row checkboxes shows a bar reading "2 selected" with **Test
  latency** / **Speed test** buttons.
- Clicking the header checkbox selects every row in `sorted` — narrowing the
  table with a search query then clicking header-select checks only the
  narrowed set, not filtered-out rows.
- Clicking **Test latency** with 2 rows selected POSTs `/api/proxies/test` with
  `mode:"latency"` and those 2 ids; the rows' latency/last-tested refresh live
  (WS) without a full-page reload; selection clears on success.
- Clicking **Speed test** fires the same with `mode:"speed"`; selected rows show
  a `speed_kbps` value once the WS frame lands.
- In the Blacklisted status view, the test buttons are not offered (or fire on
  no blacklisted ids) — a blacklisted proxy never enters a test batch.
- Search/sort state on the table survives a manual test (orthogonal `useState`).

**Interfaces:**
- CONSUMES: `useTestProxies()` (Task 4's exact hook signature above).
- PRODUCES: nothing further consumed by other tasks (leaf UI task).

**Context pack (hints):**
- `frontend/src/components/ProxyTable.tsx` (full file — header row ~258-260,
  `ProxyTableProps` 46; the 002 `ChannelTable` selection column is the visual
  precedent).
- `frontend/src/pages/Proxies.tsx` (full file — `pinningIds`/`blacklistingIds`
  state 134-135, `sorted` memo 170-178, `<ProxyTable proxies={sorted}>` 325-327;
  compare `Channels.tsx`'s bulk bar for the inline-bar pattern).
- UX.md §3 S1 (proxy-table bullet + wireframe — the new UI must fit S1's dense
  virtualized rows), §5 S1 density note. DESIGN.md §5 (checkbox states) and §6
  (density rules) for token/spacing reuse — same tokens 002 used on S2.

**Estimated difficulty:** medium (~110-160 lines across 2 files)

**Status:** DONE — commit `8651d39`. Verification evidence: `npm run build`
(`tsc -b --noEmit && vite build`) in `frontend/` passes clean. Code review:
`ProxyTable.tsx` adds a leading `w-touch` selection `<th>`/`<td>` before the
status column with a header `SelectionCheckbox` (checked/indeterminate
computed from `props.proxies`, the `sorted` array the page passes) — a
direct port of 002 `ChannelTable.tsx`'s `SelectionCheckbox` (same
border/accent/focus-ring tokens, DESIGN.md §5). `Proxies.tsx` adds
`selectedIds` state (same `Set<number>` pattern as `pinningIds`), an inline
bulk bar (`role="status"`, `aria-live="polite"`) shown only when
`selectedIds.size > 0` reading `"{n} selected"` with **Test latency** /
**Speed test** wired to `useTestProxies({ids: Array.from(selectedIds),
mode})` and **Deselect all**; `handleToggleSelectAll` sets from `sorted.map`
(filtered+sorted, not raw `proxies`); `onSuccess` clears `selectedIds`. Test
buttons are gated behind `canBulkTest = status !== "blacklisted"` so they
don't render in the Blacklisted status view. Only `ProxyTable.tsx` and
`Proxies.tsx` modified. Visual states (hover/focus-visible/checked/
indeterminate) not screenshotted per instructions — deferred to Task 6's
human demo-gate walkthrough.

---

## Task 6 — DEMO GATE: manual test end-to-end walkthrough

**Objective:** Human walkthrough of the whole feature in the running app — the
seam bugs (selection ↔ endpoint ↔ scheduler queue ↔ WS refresh) live here, not
inside the well-tested units.

**Dependencies:** Task 5

**Journey to walk (S1 Proxies, running app):**
1. Select 2-3 working proxies via the new checkboxes; confirm the bulk bar shows
   the right count.
2. Click **Test latency** → observe the selected rows' latency + last-tested
   refresh live (no reload); selection clears.
3. Click **Speed test** on a selection → observe `speed_kbps` populate on those
   rows even though the scheduler's top-N would not have covered them.
4. Point one selected proxy at a now-dead server (or use a config known to
   fail) → run **Test latency** → confirm it flips to `dead` and drops out of
   the working view.
5. Start a scan (Channels → Scan now) and, while it runs, fire a manual test →
   confirm the status strip shows it queue, then run after the scan finishes
   (not concurrently, no error).
6. Header select-all under an active search filter → confirm only visible rows
   are selected.

**Observations required:** live row refresh over WS; forced speed value outside
top-N; dead-flip + drop; queue-behind-scan behavior; select-all respects the
filter.

**Completion artifact:** the human's walkthrough result recorded here (pass +
notes; screenshots to `specs/003-manual-proxy-test/screenshots/` optional).

**Status:** PASS (human walkthrough, running Docker app). Selection + bulk bar,
live WS refresh, dead-flip + drop, queue-behind-scan, and filter-scoped
select-all all confirmed. Two bugs found + fixed at the gate (see below); after
the fixes, speed values populate on tested rows (low/zero only for genuinely
weak proxies with no throughput) and the transient `testing…` badge shows
in-flight.

**Gate fixes (folded in before sign-off):**
- `speed_url` default was `0 kbps` for all: stage-c downloaded the empty-body
  latency `probe_url` (204 No Content). Added a dedicated `speed_url` setting
  (default Cloudflare `__down?bytes=10000000`), commit `df5945c`.
- Speed test then returned `None` (10 MB fixed download timed out on slow
  proxies) → reworked to time-boxed streaming; both test clients set
  `trust_env=False` so test traffic never egresses through an ambient
  `HTTP(S)_PROXY`/`ALL_PROXY` (e.g. `TELEGRAM_PROXY`); added the transient
  per-row `proxy_testing` badge. Commit `50d8064`.

**Estimated difficulty:** gate (no code)

---

## Doc sync — DONE (post-gate, non-optional per brana-7-change)

Applied the gate's confirmed targets plus the two gate-fix additions
(`speed_url` setting, `proxy_testing` WS event, testing badge):
- ARCHITECTURE.md §4 Proxies/pool table — added `POST /api/proxies/test` row. ✅
- ARCHITECTURE.md §4 WS table — added `proxy_testing` frame. ✅
- ARCHITECTURE.md §4 Settings + §3 seed defaults + §8 runtime list — added
  `speed_url`. ✅
- ARCHITECTURE.md §2 — scheduler row gains manual-test orchestration;
  `pages/Proxies.tsx` row gains "row selection + bulk test bar". ✅
- ARCHITECTURE.md §5 — S1 hierarchy: selection column + `BulkTestBar` +
  `proxy_testing` badge under `ProxyTable`. ✅
- UX.md §3 S1 proxy-table bullet + wireframe — selection column + bulk test bar
  + testing badge. ✅
- UX.md §3 S3 wireframe + inventory + §5 density note — `Speed-test URL` field
  (~7 knobs). ✅
- UX.md §1 S1 inventory row + §5 S1 density note — bulk bar visibility rule
  (hidden at 0 selected). ✅
- UX.md §4 F4 — added the manual-test step. ✅
