# FILE_STRUCTURE — Proxy Pool Dashboard (v1)

Living doc. Every file that will exist at v1. Paths match ARCHITECTURE.md §2 module tables,
PLAN.md chunk file lists, and DESIGN.md's token source (`frontend/src/globals.css` +
`tailwind.config.ts`). Don't add a top-level dir without updating this file.

```
prag/
├─ README.md                         # run/setup: my.telegram.org creds, docker compose up
├─ ARCHITECTURE.md                   # system contract (living)
├─ UX.md                             # screens/flows (living)
├─ CONVENTIONS.md                    # how we write code (living)
├─ DESIGN.md                         # design-system contract / token source of truth (living)
├─ FILE_STRUCTURE.md                 # this file (living)
├─ docker-compose.yml                # one backend service, binds BIND_HOST (default 127.0.0.1), volumes (ARCH §8)
├─ Dockerfile                        # python + bundled xray-core + GeoLite2 + built frontend
├─ .env.example                      # TELEGRAM_API_ID/HASH, paths, BIND_HOST, PORT
├─ .gitignore                        # secrets/, *.session, data/, .env, node_modules, dist
├─ .dockerignore
│
├─ specs/
│  └─ 001-core/
│     ├─ SPEC.md
│     ├─ PRD.md
│     ├─ PLAN.md                      # implementation plan (this cycle)
│     └─ TASKS.md                     # Phase 4 output (not yet written)
│
├─ assets/                           # bundled binaries/data baked into the image
│  ├─ xray-core                       # xray-core binary (XRAY_BIN)
│  └─ GeoLite2-Country.mmdb           # offline geo DB (GEOLITE_DB)
│
├─ data/                             # runtime volume (git-ignored)
│  └─ app.db                          # SQLite (WAL) — created at startup
├─ secrets/                          # runtime volume (git-ignored, chmod 600)
│  └─ session.session                 # Telethon session (NFR-2)
│
├─ backend/
│  ├─ pyproject.toml                  # deps (fastapi, uvicorn, telethon, pydantic, geoip2), ruff+mypy cfg
│  ├─ app/
│  │  ├─ __init__.py
│  │  ├─ main.py                      # FastAPI app, lifespan (db init, services, scheduler start), StaticFiles mount
│  │  ├─ config.py                    # env tier + settings-table tier (ARCH §8)
│  │  ├─ db.py                        # SQLite connect, WAL/pragmas, run schema.sql, seed defaults
│  │  ├─ telegram/
│  │  │  ├─ __init__.py
│  │  │  └─ client.py                 # single Telethon client: login, dialogs, live-forward, backfill, FloodWait
│  │  ├─ parser/
│  │  │  ├─ __init__.py
│  │  │  ├─ extract.py                # pure: text/base64 → ParsedConfig[]; identity/dedup
│  │  │  └─ models.py                 # ParsedConfig dataclass
│  │  ├─ testing/
│  │  │  ├─ __init__.py
│  │  │  ├─ engine.py                 # bounded worker pool; stage a/b/c; TestResult
│  │  │  └─ xray.py                   # render xray json, spawn/kill, port alloc
│  │  ├─ scheduler/
│  │  │  ├─ __init__.py
│  │  │  └─ loop.py                   # single-scan lock, periodic scan, revalidation, backfill, live-forward glue
│  │  ├─ pool/
│  │  │  ├─ __init__.py
│  │  │  ├─ repo.py                   # ALL SQL: proxies/channels/settings; dedup upsert; working queries
│  │  │  └─ schema.sql                # CREATE TABLE IF NOT EXISTS ... (ARCH §3)
│  │  ├─ geo/
│  │  │  ├─ __init__.py
│  │  │  └─ lookup.py                 # ip → country_code via mmdb, cached, miss→None
│  │  └─ api/
│  │     ├─ __init__.py
│  │     ├─ routes.py                 # REST + /sub + /api/export (thin)
│  │     ├─ ws.py                     # single /ws, server-push broadcast hub
│  │     ├─ events.py                 # in-process asyncio.Queue pub/sub
│  │     └─ models.py                 # Pydantic request/response + VR-1..9 validation
│  └─ tests/
│     ├─ __init__.py
│     ├─ test_parser.py               # protocols, base64 blob, identity dedup, malformed skip
│     ├─ test_engine.py               # working/dead/timeout paths (subprocess faked at seam)
│     └─ conftest.py                  # fixtures (temp db, sample configs)
│
└─ frontend/
   ├─ package.json
   ├─ vite.config.ts                  # build → dist (served by backend)
   ├─ tsconfig.json
   ├─ tailwind.config.ts              # token → utility mapping (mirrors DESIGN.md §2–4)
   ├─ postcss.config.js
   ├─ components.json                 # shadcn/ui config
   ├─ index.html
   └─ src/
      ├─ main.tsx                     # React root, router, QueryClientProvider
      ├─ App.tsx                      # auth guard (GET /api/auth/status), route table
      ├─ globals.css                  # CSS custom properties = DESIGN.md token source of truth; font-face
      ├─ fonts/                       # self-hosted Geist / Geist Mono (woff2)
      ├─ pages/
      │  ├─ Proxies.tsx               # S1
      │  ├─ Channels.tsx              # S2
      │  ├─ Settings.tsx              # S3
      │  └─ Login.tsx                 # S4 (3-step wizard)
      ├─ components/
      │  ├─ AppShell.tsx              # sidebar + status strip slot + <Outlet>
      │  ├─ Sidebar.tsx               # Proxies/Channels/Settings nav
      │  ├─ StatusStrip.tsx           # live status + pulse dot + live-wire (DESIGN signature)
      │  ├─ SubscriptionBar.tsx       # sub URL + Copy + Export menu
      │  ├─ Toolbar.tsx               # search/filter/sort/columns (S1)
      │  ├─ ProxyTable.tsx            # virtualized dense table + latency heatbar
      │  ├─ RowActions.tsx            # copy / QR / pin / blacklist
      │  ├─ ChannelTable.tsx          # S2 table + toggle
      │  ├─ SettingsForm.tsx          # S3 form + inline validation
      │  ├─ QRModal.tsx               # M1
      │  ├─ BackfillModal.tsx         # M2
      │  ├─ Banner.tsx                # WS-lost / session-expired / FloodWait banners
      │  └─ ui/                       # shadcn primitives (button, input, dialog, dropdown, toast, checkbox, skeleton)
      └─ lib/
         ├─ api.ts                    # typed REST client (TanStack Query hooks)
         ├─ ws.ts                     # WebSocket connect/reconnect/dispatch
         ├─ types.ts                  # shared response types (mirror ARCH §4)
         └─ format.ts                 # relative time, latency tier, flag helpers
```

## Notes
- **Token source of truth:** `frontend/src/globals.css` holds the CSS custom properties; `tailwind.config.ts` maps them to utilities. Both mirror DESIGN.md §2–4 verbatim (SINGLE-SOURCE RULE). No other file defines a color/spacing value.
- **One backend service** serves API + built `frontend/dist` (ARCHITECTURE §9). No nginx.
- **`assets/`** contents are baked into the Docker image at build; **`data/` and `secrets/`** are host-mounted volumes, git-ignored.
- **`TASKS.md`** is produced in Phase 4 (a fresh session) once the consistency gate is clean — listed here as the file that will exist, not written yet.
- **Co-located components:** ARCHITECTURE §5's logical components with no file here (`ChannelActions`, `EmptyStates`, Login wizard `PhoneStep`/`CodeStep`/`PasswordStep`) live inside their page/parent files per CONVENTIONS co-location rule; promote to `components/` only when shared.
