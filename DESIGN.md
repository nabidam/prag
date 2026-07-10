# DESIGN — Proxy Pool Dashboard (v1)

Living doc. The design-system contract that styles the screens UX.md defines. Dark-first (v1 is
**dark only** — light theme is out of scope, SPEC §8). Built on shadcn/ui + Tailwind.

**SINGLE-SOURCE RULE.** Exact values (hex, px, ms, font names) appear **only** in the token tables
below. Everywhere else — this doc's prose, CONVENTIONS, components — refers to tokens **by name**.
The runtime source of truth is `frontend/src/globals.css` (CSS custom properties) mapped into
`tailwind.config.ts`; those files must mirror this table verbatim and never diverge. No raw
hex/px/font literals in components (hard rule).

---

## 1. Direction
- **Three adjectives:** precise · technical · dense.
- **Reference apps:** Linear (crisp keyboard-first table), Vercel/Observable (calm data density), Grafana (live-instrument status).
- **Deliberate visual signature — "the live wire":** a persistent instrument heartbeat. The StatusStrip carries a pulsing `--accent` activity dot, and while any scan/test runs a 1px hairline (`--accent`) sweeps the full content width beneath the strip. The whole app should feel like a running instrument, not a static page. Reinforced by tabular monospace data columns and an inline latency micro-heatbar (§6). Nothing else glows — restraint keeps the signal legible.

---

## 2. Color tokens (dark, exact values — the ONLY place values live)

Surfaces climb from near-black background up through elevated panels; one green accent; semantic status hues borrowed from Grafana's traffic-light vocabulary.

| Token | Value | Role |
|-------|-------|------|
| `--background` | `#0A0E14` | App canvas (near-black, low emission) |
| `--surface` | `#0F141B` | Base panel / table body |
| `--surface-raised` | `#151B24` | Cards, toolbar, subscription bar, modals |
| `--surface-overlay` | `#1B222D` | Popovers, dropdowns, hover row |
| `--border` | `#232B36` | Hairline dividers, table gridlines, input borders |
| `--border-strong` | `#333D4B` | Focus-adjacent borders, active dividers |
| `--foreground` | `#E6EAF0` | Primary text |
| `--muted-foreground` | `#8A94A6` | Secondary text, labels, metadata |
| `--faint-foreground` | `#5A6472` | Placeholders, disabled text, "—" cells |
| `--accent` | `#3DD68C` | Primary action, working status, live wire, focus ring |
| `--accent-hover` | `#34C07E` | Accent hover |
| `--accent-foreground` | `#04120B` | Text/icon on an `--accent` fill |
| `--accent-muted` | `#132A20` | Accent-tinted backgrounds (selected, success chip bg) |
| `--danger` | `#F0616D` | Dead status, destructive, error text |
| `--danger-muted` | `#2A1418` | Danger-tinted background (error banner) |
| `--warning` | `#E8B23A` | Untested/pending, FloodWait countdown |
| `--warning-muted` | `#2A2212` | Warning-tinted background |
| `--info` | `#4C9AFF` | Neutral info, links, backfilling state |
| `--neutral` | `#6E7A8C` | Blacklisted status, inert dots |
| `--focus-ring` | `#3DD68C` | Focus outline (= `--accent`; 2px, offset 2px) |
| `--scrim` | `rgba(6,9,13,0.66)` | Modal backdrop (M1/M2) |

**Latency heat** (inline micro-heatbar + value tint, §6):

| Token | Value | Applies |
|-------|-------|---------|
| `--lat-fast` | `#3DD68C` | ≤ 150 ms |
| `--lat-mid` | `#E8B23A` | 151–400 ms |
| `--lat-slow` | `#F0616D` | > 400 ms |

Contrast floor: all text/background pairs meet WCAG AA (`--foreground`/`--muted-foreground` on any surface ≥ 4.5:1; `--faint-foreground` used only for non-essential text). Status is never color-only — pair every status hue with a glyph/label (`color-not-only`).

## 3. Typography tokens
Two typefaces, self-hosted (no external fetch, `font-display: swap`).

| Token | Value | Use |
|-------|-------|-----|
| `--font-sans` | `Geist` | UI text, headings, labels, buttons |
| `--font-mono` | `Geist Mono` | All data columns, sub URL, config URIs, latency/port/counts (tabular figures) |

Type scale (`--text-*`, size / line-height / weight):

| Token | Size / LH | Weight | Use |
|-------|-----------|--------|-----|
| `--text-display` | 24 / 32 | 600 | Login title, empty-state headline |
| `--text-title` | 18 / 26 | 600 | Screen headers (S2/S3) |
| `--text-body` | 14 / 20 | 400 | Default UI + table cells |
| `--text-label` | 13 / 18 | 500 | Toolbar labels, form labels, buttons |
| `--text-mono` | 13 / 18 | 400 | Data cells, URIs (mono, `font-variant-numeric: tabular-nums`) |
| `--text-caption` | 12 / 16 | 400 | Status strip detail, timestamps, hints |

Body base is `--text-body` (14px — this is a dense operator console, not marketing; still ≥ minimum for desktop density). Never below `--text-caption`.

## 4. Spacing, radius, shadow, motion (exact values — ONLY here)
Spacing on a 4px grid (`--space-*`):

| Token | Value | | Token | Value |
|-------|-------|--|-------|-------|
| `--space-1` | 4px | | `--space-4` | 16px |
| `--space-2` | 8px | | `--space-5` | 24px |
| `--space-3` | 12px | | `--space-6` | 32px |
| | | | `--space-8` | 48px |

Table row height `--row-h: 36px` (dense). Toolbar/header height `--bar-h: 48px`. Sidebar width `--sidebar-w: 216px`. Hit area `--touch-target: 44px` (icon/row-action buttons). Pinned-row marker `--marker-pin: 2px`. Breakpoints `--bp-md: 768px`, `--bp-lg: 1024px`, `--bp-xl: 1440px`. Form/modal measure `--measure-form: 560px`.

Radius: `--radius-sm: 4px` (inputs, chips, dots-container), `--radius-md: 6px` (buttons, cards, table container), `--radius-lg: 10px` (modals). No fully-round except status dots and the QR corner marks.

Shadow (dark, restrained — depth via surface step + hairline, not heavy drop shadows): `--shadow-popover: 0 4px 16px rgba(0,0,0,0.45)`; `--shadow-modal: 0 16px 48px rgba(0,0,0,0.6)`. Tables/cards use surface elevation + `--border`, no shadow.

Motion: `--dur-fast: 120ms` (hover/press/focus), `--dur-base: 200ms` (dropdown/toast/row enter), `--dur-modal: 240ms` (M1/M2), `--dur-toast: 4000ms` (toast auto-dismiss hold). Easing `--ease-out: cubic-bezier(0.2,0.8,0.2,1)` (enter), `--ease-in: cubic-bezier(0.4,0,1,1)` (exit, ~70% of enter duration). Live-wire sweep `--dur-wire: 1400ms` linear loop. All motion respects `prefers-reduced-motion` (wire → static accent line, row-enter → instant).

## 5. Component states
Every interactive element defines: default · hover · focus-visible · active · disabled. Focus-visible is always a `--focus-ring` 2px outline at 2px offset (never removed).

- **Button (primary):** default `--accent` fill / `--accent-foreground`; hover `--accent-hover`; focus-visible ring; active scale 0.98 + `--accent-hover`; disabled `--surface-raised` fill / `--faint-foreground`, no pointer. One primary CTA per screen (Scan now on S2, Send code on S4).
- **Button (secondary/ghost):** default transparent / `--foreground`, `--border`; hover `--surface-overlay`; rest as above; disabled `--faint-foreground`.
- **Icon button (row actions):** hidden until row hover/focus; `--touch-target` square hit area even when glyph is smaller; hover `--surface-overlay` bg; `aria-label` required. Destructive (blacklist ⊘) uses `--danger` on hover.
- **Input / number field (S3, S4, M2):** default `--surface` bg, `--border`; hover `--border-strong`; focus-visible `--focus-ring` + `--border-strong`; error `--danger` border + message; disabled `--faint-foreground`. Mono numeric fields use `--font-mono`.
- **Checkbox (channel toggle S2):** default `--border`; checked `--accent` fill + `--accent-foreground` check; focus-visible ring; saving → brief `--muted-foreground` pulse; disabled dimmed.
- **Dropdown/filter (toolbar):** trigger like ghost button; open panel `--surface-overlay` + `--shadow-popover`; selected item `--accent-muted` bg; keyboard-navigable.
- **Table row:** default `--surface`; hover `--surface-overlay` (reveals row actions); keyboard-focused row shows `--focus-ring` inset; pinned row carries a `--marker-pin` `--accent` left marker; selected/active none (rows aren't selectable in v1).
- **Toast:** enters bottom, `--surface-raised` + `--shadow-popover`, auto-dismiss after `--dur-toast`; `aria-live="polite"`, never steals focus.
- **Status dot:** working `--accent`, dead `--danger`, untested `--warning`, blacklisted `--neutral`; the StatusStrip activity dot pulses `--accent` while active (signature, §1).

Data-view states (every table/data region defines empty · loading · error):
- **Loading:** skeleton rows (`--surface-raised` shimmer) at `--row-h`; StatusStrip reads "Connecting…".
- **Empty:** ECg-2 "No channels enabled yet" + Manage channels CTA; ECg-3 "0 working / N tested" + Scan now; ECg-4 "No channels or groups found on this account." Centered, `--muted-foreground`, one CTA.
- **Error:** WS-lost thin banner (`--warning-muted`) under StatusStrip; session-expired prominent banner (`--danger-muted`, Re-login CTA); FloodWait banner (`--warning-muted`, live countdown). Errors near their cause; form errors inline under the field (never toast-only).

## 6. Layout & density
- **Shell:** fixed left Sidebar (`--sidebar-w`), StatusStrip pinned atop the content area (S1–S3), content fills the rest. S4/login is a centered single-column card, no shell.
- **Grid/breakpoints:** desktop-first operator tool. Breakpoints `--bp-md` / `--bp-lg` / `--bp-xl`. Below `--bp-lg` the sidebar collapses to an icon rail; the table is the priority region and always fills remaining height with virtualized scroll (NFR-5). No horizontal page scroll — overflow lives inside the table's own scroll container.
- **Max width:** content is fluid (a data table wants width); no artificial max on S1. Forms (S3) and modals cap at `--measure-form`.
- **Density rules:** table rows at `--row-h`, `--space-2` cell padding, `--border` gridlines. Data columns right-aligned when numeric (latency, port, speed) with tabular figures; text columns left-aligned, truncate-with-tooltip (never wrap in rows). Latency cell = tabular value tinted by `--lat-*` tier with a 2px heat underbar of the same token. Hover-reveal row actions keep rows uncluttered (UX.md density notes).

## 7. Hard rules (enforced in review)
1. **Tokens only in components** — no raw hex/px/font/ms literals. Reference tokens by name.
2. **WCAG AA** contrast on every text/background pair; verify, don't assume.
3. **Visible focus** on every interactive element — the `--focus-ring` is never removed.
4. **Status never color-only** — every status/latency hue pairs with a glyph, label, or shape.
5. **No template clichés** — no purple-on-white gradient, no generic Inter/Roboto, no drop-shadow cards; the aesthetic is dark instrument-panel, committed to fully.
6. **One primary CTA per screen**; secondary actions visually subordinate.
7. **`prefers-reduced-motion` honored** — the live wire and row-enter degrade to static.
8. **SINGLE-SOURCE** — if a value must change, change the token table + `globals.css`/`tailwind.config.ts` together; never fork a value into a component.
