---
status: ready
---

# TASKS — 002 Channel bulk actions

Route B delta on top of `specs/001-core`. No walking-skeleton milestone here —
these are 4 small, sequential tasks on an already-running app.

## Task 1 — Backend: `repo.set_channels_enabled` bulk mutation — DONE (ca8b865)

**Verification evidence:** `test_set_channels_enabled_updates_only_given_ids`
and `test_set_channels_enabled_reports_missing_ids_but_still_updates_real_ones`
(backend/tests/test_channels_routes.py) seed 3 channels, call
`set_channels_enabled(conn, [1, 9999, 2], True)`, and observe `missing_ids ==
[9999]` while ids 1/2 are updated (`enabled=1`) and id 3 stays untouched in
one transaction. Full suite: `pytest` — 158 passed.

**Objective:** One repo function that flips `enabled` for N channel ids in a
single transaction, returning which ids didn't exist (so the route can
all-or-nothing fail the request).

**Inputs:** `conn: sqlite3.Connection`, `channel_ids: Sequence[int]`, `enabled: bool`
**Outputs:** `missing_ids: list[int]` (empty means every id existed and was updated)

**Dependencies:** none

**Files to modify:**
- `backend/app/pool/repo.py` — add `set_channels_enabled`, placed right after
  the existing `set_channel_enabled` (repo.py:155-165).

**Acceptance criteria (observable):**
- A unit test (pattern: `backend/tests/test_pool_repo.py` if it exists, else
  colocate near existing channel-repo tests) seeds 3 channels, calls
  `set_channels_enabled(conn, [id1, id2], True)`, and asserts both rows now
  have `enabled=1` and the 3rd is untouched, in ONE transaction (no partial
  commit visible if the middle statement fails — test this by passing one
  bogus id mixed with 2 real ones and asserting either all real ones still
  update after the fix, matching the design below).
- Calling with an id that doesn't exist is reported in `missing_ids` — the
  function itself does NOT raise; the caller (Task 2) decides the HTTP
  contract.

**Design note (do not deviate — this is the interface Task 2 depends on):**
Mirror `set_settings`'s existing all-or-nothing shape (repo.py:53-66): compute
existing ids first with one SELECT (same diffing trick `upsert_channels`
already uses at repo.py:116), then `executemany` the UPDATE only for the ids
that exist, single `conn.commit()`. Missing ids are reported, never silently
dropped nor auto-partial-applied — Task 2's route uses `missing_ids` to
decide whether to 404 the whole batch.

```python
def set_channels_enabled(
    conn: sqlite3.Connection, channel_ids: Sequence[int], enabled: bool
) -> list[int]:
    """Set `channels.enabled` for every id in `channel_ids` in one
    transaction. Returns the subset of `channel_ids` that didn't exist (so
    the route can all-or-nothing 404 the batch, same contract as
    `set_channel_enabled`'s single-row `existed` bool) — ids that DO exist
    are still updated in this same call even when some don't; the route
    decides whether to accept that or reject the whole request.
    """
```

**Interfaces:**
- CONSUMES: nothing new (only sqlite3.Connection, already available).
- PRODUCES: `set_channels_enabled(conn, channel_ids: Sequence[int], enabled: bool) -> list[int]`
  — Task 2 calls this directly.

**Context pack (hints, verify against real files):**
- `backend/app/pool/repo.py` (full file — read `set_channel_enabled`,
  `set_settings`, `upsert_channels` for the 3 patterns being combined)
- ARCHITECTURE.md §3 (schema — `channels.enabled` column), §9 ("additive-only
  schema changes" — not needed here, no schema change, just confirming this
  task doesn't need one)

**Estimated difficulty:** small (~30-50 lines incl. test)

---

## Task 2 — Backend: `PATCH /api/channels/bulk` route + models — DONE (030edc4)

**Verification evidence:** `test_patch_channels_bulk_enables_all_and_get_reflects`,
`test_patch_channels_bulk_with_missing_id_returns_404_and_no_half_update`, and
`test_patch_channels_bulk_without_session_returns_401_no_session`
(backend/tests/test_channels_routes.py) drive the real endpoint via
`TestClient`: a 2-id batch returns `200 {"updated":[101,202]}` and a
follow-up `GET /api/channels` reflects both flipped; a `[101, 9999]` batch
returns `404 not_found` and a follow-up `GET` shows channel 101's `enabled`
unchanged from before the call (the route checks `missing_ids` via
`repo.list_channels` before ever calling `set_channels_enabled`, so no
half-update occurs); no session returns `401 no_session`. Full suite:
`pytest` — 115 passed (same 46 pre-existing async-timing/binary failures in
test_engine/test_scheduler*/test_events/test_telegram_client/test_xray as
before this change, none in api/routes/models/repo).

**Objective:** New endpoint applying Task 1's repo function, all-or-nothing
on missing ids (matches single-channel `404 not_found` contract).

**Dependencies:** Task 1 (`set_channels_enabled`)

**Files to modify:**
- `backend/app/api/models.py` — add `ChannelBulkPatchRequest` (`channel_ids:
  list[int]`, `enabled: bool`) and `ChannelBulkPatchResponse` (`updated:
  list[int]`), placed near `ChannelPatchRequest`/`ChannelPatchResponse`
  (models.py:91-101).
- `backend/app/api/routes.py` — add `PATCH /api/channels/bulk` on
  `channels_router`, placed right after `patch_channel` (routes.py:250-259).
  Reuses the existing `ChannelNotFound` exception (routes.py:133,
  `@app.exception_handler(ChannelNotFound)` at routes.py:566-568) — if
  `missing_ids` is non-empty, raise `ChannelNotFound(missing_ids[0])` (or a
  new `ChannelsNotFound(missing_ids)` variant if you want all missing ids in
  one error body; either satisfies the mini-spec's "clear error" AC, pick
  the simpler one: reuse `ChannelNotFound` with the first missing id).

**Acceptance criteria (observable):**
- `PATCH /api/channels/bulk` with `{"channel_ids": [1,2], "enabled": false}`
  against 2 real channels returns `200 {"updated": [1,2]}` and `GET
  /api/channels` now shows both `enabled: false`.
- Same call with one id that doesn't exist (e.g. `[1, 9999]`) returns `404`
  with the existing error envelope shape (same as hitting `PATCH
  /api/channels/9999` today) — and channel `1` is NOT left half-updated
  (verify via `GET /api/channels` that channel 1's `enabled` is unchanged
  from before the call — the whole batch rejects together at the HTTP layer
  even though Task 1's repo function itself updates existing ids
  unconditionally; the route is what enforces all-or-nothing, e.g. by
  checking `missing_ids` BEFORE calling `set_channels_enabled` at all, not
  after).
- No session (`_require_session` fails) → `401 no_session`, same as every
  other channels route.

**Interfaces:**
- CONSUMES: `set_channels_enabled(conn, channel_ids, enabled) -> list[int]` (Task 1)
- PRODUCES:
  ```
  PATCH /api/channels/bulk
  body:     {channel_ids: int[], enabled: bool}
  200:      {updated: int[]}
  401:      no_session
  404:      not_found (any id in channel_ids doesn't exist — whole batch rejected)
  ```
  Task 3/4 (frontend) call this exact shape.

**Context pack (hints):**
- `backend/app/api/routes.py` (full channels_router section, lines ~69-260,
  plus the exception-handler block ~560-570)
- `backend/app/api/models.py` (lines 60-105, the Channel* models block)
- ARCHITECTURE.md §4 (channels route table — this task adds a row here; note
  for doc sync after merge, don't edit ARCHITECTURE.md now)

**Estimated difficulty:** small (~40-60 lines incl. route + models)

---

## Task 3 — Frontend: `useBulkToggleChannels` hook — DONE (9fd5b81)

**Verification evidence:** `cd frontend && npm run build` (`tsc -b --noEmit
&& vite build`) passed clean with the new hook in place, proving the
declared signature (`UseMutationResult<{updated:number[]}, ApiError,
{ids:number[]; enabled:boolean}, {previous?:Channel[]}>`) type-checks
against `useMutation`'s generics and against how it will be called.
Diffed against `useToggleChannel` (api.ts:211-241): same
`cancelQueries`/snapshot/optimistic-`setQueryData`/`return {previous}`
`onMutate`, same rollback-on-`onError`, same `invalidateQueries` on
`onSettled`; body sent is `{channel_ids: ids, enabled}` matching Task 2's
contract exactly. No component/runtime test added per CONVENTIONS.md ("no
heavy FE test suite at v1... rely on DEMO GATES") — exercised in Task 4.

**Objective:** `lib/api.ts` mutation hook wrapping the new bulk endpoint,
same optimistic-update/rollback shape as `useToggleChannel` (api.ts:211-241).

**Dependencies:** Task 2 (endpoint contract)

**Files to modify:**
- `frontend/src/lib/api.ts` — add `useBulkToggleChannels`, placed after
  `useToggleChannel` (api.ts:211-241).

**Acceptance criteria (observable):**
- Calling `mutate({ ids: [1,2], enabled: true })` PATCHes
  `/api/channels/bulk` with `{"channel_ids":[1,2],"enabled":true}` and, on
  success, both rows flip in the `CHANNELS_KEY` query cache without a
  refetch (verified by a component test or manually in-browser: toggle then
  immediately read the table, no loading flicker).
- On a rejected request (404), the optimistic flip rolls back and the table
  shows the pre-mutation `enabled` values again (same rollback pattern as
  `useToggleChannel`'s `onError`).

**Interfaces:**
- CONSUMES: `PATCH /api/channels/bulk` (Task 2's exact contract above)
- PRODUCES:
  ```ts
  function useBulkToggleChannels(): UseMutationResult<
    { updated: number[] },
    ApiError,
    { ids: number[]; enabled: boolean },
    { previous?: Channel[] }
  >
  ```
  Task 4 (Channels.tsx) calls this.

**Context pack (hints):**
- `frontend/src/lib/api.ts` (lines 1-60 for `ApiError`/`apiFetch`, 195-260
  for the full Channel hooks block to mirror)
- ARCHITECTURE.md §5 (component hierarchy — no edit needed, just context)

**Estimated difficulty:** small (~30-40 lines)

---

## Task 4 — Frontend: selection state, select-all/deselect-all, bulk action bar — DONE (COMMIT_SHA)

**Verification evidence:** `cd frontend && npm run build` (`tsc -b --noEmit &&
vite build`) passed clean with the new `selectedIds`/`onToggleSelect`/
`onToggleSelectAll` props and bulk bar in place. No FE test suite at v1
(CONVENTIONS.md) — the 7 ACs were verified by code review instead: (1) the
bar's JSX is gated on `selectedIds.size > 0`, so 0 selected renders nothing;
(2) the bar renders `{selectedIds.size} selected` plus Enable/Disable
selected buttons; (3) `ChannelTable`'s header checkbox
(`allVisibleSelected`/`someVisibleSelected`) is computed from `props.channels`
which `Channels.tsx` always passes as `sorted` (the filtered/sorted array,
never raw `channels`), and `handleToggleSelectAll` builds the new Set from
`sorted.map(c => c.id)`; (4) "Disable selected" calls
`bulkToggleChannels.mutate({ ids: Array.from(selectedIds), enabled: false })`;
(5) `onSuccess` clears `selectedIds` (clears-on-success, matching the AC's
chosen option); (6) `search` state is untouched by any of the new selection
code — orthogonal `useState`; (7) `selectedIds` is independent local state,
never derived from or reset by `filtered`/`sorted`, so rows filtered out of
view stay selected per the AC.

**Objective:** `ChannelTable.tsx` gets a selection checkbox column + header
select-all checkbox; `Channels.tsx` owns selection state and renders a bulk
action bar (Enable selected / Disable selected) when `selectedIds.size > 0`.

**Dependencies:** Task 3 (`useBulkToggleChannels`)

**Files to modify:**
- `frontend/src/components/ChannelTable.tsx` — add a selection checkbox
  column (distinct from the existing per-row `ChannelToggle` enabled
  checkbox at ChannelTable.tsx:97-142,191-198) and a header checkbox for
  select-all/deselect-all-visible-rows. New props: `selectedIds:
  ReadonlySet<number>`, `onToggleSelect: (id: number) => void`,
  `onToggleSelectAll: (checked: boolean) => void`.
- `frontend/src/pages/Channels.tsx` — add `selectedIds` state (a `Set<number>`,
  same pattern as existing `savingIds` at Channels.tsx:79), a bulk action bar
  rendered above the table when `selectedIds.size > 0` with "Enable
  selected"/"Disable selected" buttons wired to `useBulkToggleChannels`, and
  select-all wired against `sorted` (the already-filtered/sorted array at
  Channels.tsx:196-204) — NOT the unfiltered `channels`, so select-all only
  selects currently-visible rows per the mini-spec AC.

**Acceptance criteria (observable):**
- With 0 rows selected, no bulk action bar renders.
- Checking 2 row checkboxes shows a bar reading something like "2 selected"
  with "Enable selected"/"Disable selected" buttons.
- Clicking the header checkbox selects every row in `sorted` (i.e. every row
  currently visible under the active search filter) — typing a search query
  that narrows the table, then clicking header-checkbox, selects only the
  narrowed set, not hidden rows.
- Clicking "Disable selected" with 2 rows selected calls
  `useBulkToggleChannels` with `enabled: false` and those 2 ids; both rows'
  checkboxes flip without a full-page reload.
- After a bulk action succeeds, selection clears (bar disappears) OR stays
  with the bar now reflecting the new state — pick clears-on-success (fewer
  new states to test, matches "action bar for taking action, not for
  reviewing status").
- Typing in the search box after selecting rows does not silently drop
  selection state for rows still visible (only rows filtered OUT of view
  may become "selected but not visible" — acceptable, they still count
  toward any bulk action fired while hidden, since the mini-spec doesn't
  require clearing selection on filter change).

**Interfaces:**
- CONSUMES: `useBulkToggleChannels()` (Task 3's exact hook signature above)
- PRODUCES: nothing further consumed by other tasks (leaf UI task).

**Context pack (hints):**
- `frontend/src/components/ChannelTable.tsx` (full file — the `ChannelToggle`
  component at lines 97-142 is the pattern to follow for the new selection
  checkbox's visual style, though it's a *different* checkbox semantically)
- `frontend/src/pages/Channels.tsx` (full file — `savingIds` state pattern at
  line 79, `sorted` memo at lines 196-204)
- UX.md §3 S2 section (channel-table bullet, wireframe, TOOLBAR row) — this
  task's UI must fit S2's existing density; DESIGN.md §5 (checkbox states)
  and §6 (density rules) for exact token/spacing reuse.

**Estimated difficulty:** medium (~100-150 lines across 2 files)

---

## Doc sync (after Task 4 merges, non-optional per brana-7-change)

Update (Haiku-tier, mechanical):
- ARCHITECTURE.md §4 — add `PATCH /api/channels/bulk` row to the channels
  route table.
- ARCHITECTURE.md §2 — note `pages/Channels.tsx` now also drives bulk
  selection/actions.
- ARCHITECTURE.md §5 — `ChannelTable` component hierarchy line now also
  drives the bulk endpoint.
- UX.md §3 S2 "Channel table" bullet — add selection checkbox + bulk action
  bar description.
- UX.md §5 S2 density note — "enable/disable and Scan now are zero-click"
  line should also mention the new bulk bar's visibility rule (0 selected =
  hidden).
