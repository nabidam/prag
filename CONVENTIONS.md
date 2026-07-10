# CONVENTIONS

Living doc. Under 2 pages on purpose — every line here is context each future task pays for.
Where ARCHITECTURE.md commits a decision, it wins; this covers the how-we-write day to day.

## Boundaries (load-bearing — see ARCHITECTURE §2)
- Cross-module calls go through the service objects on app state, never by reaching into another module's internals.
- `api/*` never imports Telethon or subprocess code. It calls `scheduler`, `telegram`, `pool` services.
- Only `scheduler/loop.py` orchestrates parse → test → persist. Parser and geo stay pure/leaf.
- All SQL lives in `pool/repo.py`. No other module writes SQL.

## Python (backend)
- **Version/tooling:** Python 3.12, `ruff` (lint+format), `mypy` (strict on `app/`). Line length 100.
- **Async:** one event loop. No blocking calls in async paths — wrap sync (mmdb lookup, sqlite) in `asyncio.to_thread` if it blocks. Subprocesses via `asyncio.create_subprocess_exec`.
- **Types:** annotate every function signature. Domain shapes are `@dataclass(frozen=True)` (e.g. `ParsedConfig`, `TestResult`) or Pydantic at the API boundary only.
- **Naming:** modules/functions `snake_case`; classes `PascalCase`; constants `UPPER_SNAKE`. Booleans read as predicates (`is_authenticated`, `enabled`). DB columns `snake_case` (match schema).
- **Errors:** validate untrusted input only at `api/routes.py` via Pydantic → `400 {field,message}`. Raise typed domain exceptions (`FloodWait`, `SessionExpired`, `TestTimeout`) in services; map to API errors / events at the edge. Never swallow silently — log at the boundary. Every subprocess/semaphore release in a `finally`.
- **Logging:** stdlib `logging`, module-level logger. Structured-ish (`logger.info("scan.start channel=%s", id)`). **Never log** `API_HASH`, session contents, or full config auth material (NFR-2).
- **SQLite:** parameterized queries only. Idempotent `CREATE TABLE IF NOT EXISTS`; additive schema changes only (no migration engine, ARCHITECTURE §9). Upserts idempotent (dedup-safe).

## TypeScript / React (frontend)
- **Stack:** React 18 + TS (strict) + Vite + Tailwind + shadcn/ui. TanStack Query for REST, one WebSocket for push.
- **Components:** function components + hooks. `PascalCase.tsx` files = one component; `camelCase.ts` = hooks/utils. Co-locate a component's small helpers; promote to `lib/` when shared.
- **Data:** all REST access through `lib/api.ts` hooks (typed). No `fetch` in components. Server state = TanStack Query; local UI state = `useState`/`useReducer`. WS events dispatched from `lib/ws.ts`, never opened in a component.
- **Styling:** Tailwind utilities + shadcn. **Tokens only** — no raw hex/px/font values in components (DESIGN.md hard rule). Use the semantic token classes; data columns use the mono/tabular utilities.
- **A11y:** every interactive element keyboard-reachable with a visible focus ring; icon-only buttons need `aria-label`; respect `prefers-reduced-motion`. WCAG AA (NFR-6).

## API & shared contracts
- REST paths, shapes, and error envelope are frozen in ARCHITECTURE §4 — match them exactly; changing one is a Phase-7 change, not an ad-hoc edit.
- Error envelope: `{ "error": { "code", "message", "retry_after"? } }` with the documented HTTP status.
- WS envelope: `{ type, payload }` with the documented `type`s only. Server→client push only.

## Testing
- Backend: `pytest`, tests in `backend/tests/`, mirror module path (`test_parser.py`, `test_engine.py`). Pure logic (parser, identity, config render) gets unit tests; the engine gets thin tests with the subprocess faked at the seam. Telegram client has no test file at v1 — covered by DEMO GATES. Name tests `test_<behavior>_<condition>`.
- Frontend: no heavy test suite at v1 — rely on DEMO GATES (PLAN.md) walked in the real app. Add Vitest only for non-trivial pure utils.
- A chunk is "done" only when its **falsifiable acceptance** (PLAN.md) is observed in the running app, not when code compiles.

## Files & structure
- Follow FILE_STRUCTURE.md exactly; don't invent new top-level dirs without updating it.
- One responsibility per file (ARCHITECTURE §2 table). Keep files small; if a file passes ~250 lines, question the split.
- No dead code, no commented-out blocks, no TODOs left in merged code (open a backlog note instead).

## Git & commits
- Conventional-ish: `type(scope): summary` — `feat(parser): decode SIP002 ss links`, `fix(engine): free port on timeout`. Types: `feat|fix|refactor|test|chore|docs`. Scope = module (`parser`, `engine`, `s1`, `api`).
- One chunk (PLAN.md) ≈ one focused branch/PR. Commit compiles and passes its acceptance. Reference FR/AC ids in the body when useful.
- Never commit secrets: `secrets/`, `*.session`, `.env`, `data/*.db` are git-ignored.
- Co-author trailer on commits per repo policy.
