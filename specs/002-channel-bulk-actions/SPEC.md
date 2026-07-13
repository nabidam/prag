---
status: gate-passed
---

# 002 — Channel bulk actions

**What:** Channels page (S2, `ChannelTable.tsx`) gets row checkboxes + a bulk
action bar: enable selected, disable selected, select all, deselect all.
Backend gets one new endpoint, `PATCH /api/channels/bulk`, taking
`{channel_ids: int[], enabled: bool}`, applying the existing per-channel
toggle logic (`repo.set_channel_enabled`, same `executemany`+commit pattern
as `repo.set_settings`) to N rows in one request/one DB transaction instead
of N round-trips.

**Why:** Users with many imported channels (accounts commonly have 50+
dialogs) currently must enable/disable one row at a time.

**Acceptance criteria (falsifiable):**
- Selecting 0 rows hides/disables the bulk action bar.
- "Select all" checks every row currently visible under the active
  search/filter (not rows hidden by filtering); "Deselect all" clears the
  selection.
- Selecting N rows + "Enable selected" flips all N to `enabled=true` in one
  request; table reflects it without a full page reload.
- Same for "Disable selected".
- A bulk request with one invalid channel_id fails the whole batch with a
  clear error (all-or-nothing — matches existing single-channel `404
  not_found` contract via `ChannelNotFound`, routes.py:132-139).
- Search/filter state on the table is preserved after a bulk action.

**Out of scope:** bulk actions on the Proxies page (separate idea, separate
spec); channel delete, bulk or single (no delete capability exists today —
raises schema/reappear-on-refresh questions, deferred to its own Route C
spec if wanted later); changing the single-channel PATCH endpoint's
contract; new channel properties beyond enabled.

**Impact analysis (2026-07-13):** fits existing architecture as-is, no
schema/API-boundary change beyond one additive route + one additive repo
function. Touches UX.md S2 (channel-table bullet, density note) and
ARCHITECTURE.md §2/§4/§5 (frontend module table, channels route table,
component hierarchy) — doc sync required after merge.
