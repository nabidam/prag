---
status: gate-passed
---

# 003 — Manual proxy test (selected)

**What:** Proxies page (S1, `Proxies.tsx`) gets row checkboxes + an inline bulk
action bar (same pattern as S2's, 002): select all / deselect all, plus two
action buttons — **Test latency** and **Speed test**. Backend gets one new
endpoint, `POST /api/proxies/test`, taking `{proxy_ids: int[], mode:
"latency"|"speed"}`. It drives the existing test engine (`testing/engine.py`)
on the chosen proxies: reparse each `raw_uri` → `ParsedConfig` → engine, then
persist the fresh `latency_ms`/`speed_kbps`/`status`/`last_tested` via
`pool/repo.py`. Orchestration goes through the scheduler (the boundary owner),
which **acquires the single-scan lock** — so a manual test queues behind a
running scan/revalidation (FR-20), same queue behavior as `POST /api/scan`.
`mode:"speed"` forces stage-c speed on every selected proxy, ignoring the
`speedtest_top_n` gate; `mode:"latency"` runs stage-a + stage-b only. Progress
and results reuse existing WS `status` + `proxy_upsert`/`proxy_remove` events —
no new WS message types.

**Why:** Today proxies are only tested on the scheduler's cadence. A user who
just imported configs, or suspects a specific row is stale, has no way to
re-check chosen proxies on demand — they must wait for the next scan.

**Acceptance criteria (falsifiable):**
- Selecting 0 rows hides the bulk action bar; ≥1 shows it with a count.
- "Select all" checks every row currently visible under the active
  filter/search/sort (not rows hidden by filtering); "Deselect all" clears it.
- "Test latency" on N selected → one `POST /api/proxies/test {mode:"latency"}`;
  each row's `latency_ms` + `last_tested` refresh and `status` updates
  (working/dead) live via WS, no full page reload.
- "Speed test" on N selected → each selected row gets a `speed_kbps` value
  even if it is outside the scheduler's top-N.
- A proxy that fails the manual test flips to `dead` and leaves the working
  view (WS `proxy_remove` / `proxy_upsert` with new status).
- Firing a manual test while a scan/revalidation is running → `202 queued`;
  it runs after the scan releases the lock; status strip reflects it.
- A batch containing one invalid `proxy_id` fails whole-batch with `404
  not_found` (all-or-nothing, matches `PATCH /api/proxies/{id}` contract).
- Filter/search/sort/selection state on the table survives a manual test.

**Out of scope:** changing the scheduler's automatic cadence or
`speedtest_top_n` semantics for scheduled runs; testing blacklisted proxies
(excluded from selection actions — restore via the Blacklisted filter first);
new WS message types; bulk pin/blacklist on S1 (separate idea); proxy delete;
any schema change (`latency_ms`/`speed_kbps` already exist).

**Impact analysis (2026-07-13, gate-passed):** FITS existing architecture —
additive only, no schema/boundary/contract change. Ground-checked against code:

- **Orchestration:** new `Scheduler.run_manual_test(proxy_ids, mode)` copies
  `run_backfill`'s **blocking-lock-acquire** shape (`async with self._lock:` +
  pre-fire `is_scanning` snapshot for `202 started`/`queued`) — NOT `run_scan`'s
  drop-when-busy shape. A manual test is a scoped `revalidate_working_set`:
  `extract_configs(raw_uri)` → `ParsedConfig` → `test_configs` /
  `speed_test_configs`. API→scheduler boundary preserved (route calls scheduler,
  never the engine).
- **Speed gate:** top-N gate lives in scheduler `_speed_test_top_n`, NOT the
  engine — `mode:"speed"` calls `speed_test_configs` directly on all selected,
  no engine change.
- **WS:** existing `status`/`proxy_upsert`/`proxy_remove` suffice — no new type.
- **Two additive repo gotchas (inside `pool/repo.py`, no schema change):**
  (a) no `list_proxies_by_ids` today — add an id-based read for `raw_uri`/
  existence, all-or-nothing 404 computed off the read like `patch_channels_bulk`;
  (b) `mark_proxy_dead` guards `WHERE status='working'` — relax/sibling helper so
  a selected non-`working` row that fails also flips to `dead` (AC).

**Files (confirmed):** backend `api/routes.py`, `api/models.py`,
`scheduler/loop.py`, `pool/repo.py` (engine untouched); frontend
`pages/Proxies.tsx`, `components/ProxyTable.tsx`, `lib/api.ts`.

**Doc sync targets (after merge):** ARCHITECTURE §2 (scheduler row + Proxies.tsx
row), §4 (new `POST /api/proxies/test` row in Proxies/pool table), §5 (S1
hierarchy: selection + bulk bar); UX.md §3 S1 (selection column + bulk bar), §1
S1 inventory, §5 S1 density note, §4 F4 (manual-test step).
