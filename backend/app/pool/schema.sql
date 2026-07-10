-- SQLite schema for the proxy pool dashboard (ARCHITECTURE.md §3).
-- All statements are idempotent: CREATE TABLE/INDEX IF NOT EXISTS only.
-- Additive-only changes from here on (ARCH §9 — no migration framework).

-- Telegram channels/groups seeded from dialogs, then user-managed.
CREATE TABLE IF NOT EXISTS channels (
  id            INTEGER PRIMARY KEY,      -- Telegram peer id
  username      TEXT,                     -- @handle, nullable
  title         TEXT NOT NULL,
  type          TEXT NOT NULL CHECK (type IN ('channel','group')),
  member_count  INTEGER,
  enabled       INTEGER NOT NULL DEFAULT 0,  -- 0/1
  last_scanned  INTEGER,                  -- unix seconds, nullable
  configs_found INTEGER NOT NULL DEFAULT 0,
  created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_channels_enabled ON channels(enabled);

-- Deduplicated proxies. identity = normalized fingerprint (FR-11, ECg-1).
CREATE TABLE IF NOT EXISTS proxies (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  identity      TEXT NOT NULL UNIQUE,     -- sha256 of normalized (proto+host+port+auth+transport+security)
  raw_uri       TEXT NOT NULL,            -- original config link, re-served in /sub
  protocol      TEXT NOT NULL CHECK (protocol IN ('vmess','vless','trojan','ss')),
  address       TEXT NOT NULL,
  port          INTEGER NOT NULL,
  remark        TEXT,
  transport     TEXT,                     -- ws|grpc|tcp|http…
  security      TEXT,                     -- tls|reality|xtls|none…
  status        TEXT NOT NULL DEFAULT 'untested'
                  CHECK (status IN ('untested','working','dead','blacklisted')),
  latency_ms    INTEGER,                  -- last stage-a result, nullable
  speed_kbps    INTEGER,                  -- stage-c result, nullable (FR-17)
  country_code  TEXT,                     -- ISO-2 or NULL on geo-miss (EC-10)
  pinned        INTEGER NOT NULL DEFAULT 0,
  first_channel INTEGER REFERENCES channels(id) ON DELETE SET NULL,  -- first-seen source (ECg-1)
  first_seen    INTEGER NOT NULL,
  last_tested   INTEGER,                  -- unix seconds, nullable
  fail_count    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_proxies_status  ON proxies(status);
CREATE INDEX IF NOT EXISTS idx_proxies_working ON proxies(status, pinned DESC, latency_ms ASC);
CREATE INDEX IF NOT EXISTS idx_proxies_country ON proxies(country_code);

-- Key/value settings (FR-31). One row per knob; typed on read.
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
