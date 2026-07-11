"""`ip -> country_code` via the bundled GeoLite2 mmdb (ARCHITECTURE.md §2
`geo/lookup.py` row: "ip -> country_code via GeoLite2 mmdb, cached (flag
glyph derived in frontend `lib/format.ts`). Network: -").

Pure/leaf module (CONVENTIONS.md "geo stays a pure/leaf module — only
geo/lookup.py touches the mmdb; scheduler orchestrates"): no SQL, no
Telegram, no network call of its own — the only I/O here is a local mmdb
file read, and even that degrades to a miss (`None`) rather than raising,
on every failure mode this task's AC names (ARCH §7 EC-10): a missing db
file, a corrupt/unopenable db, a private/reserved/unresolvable ip, or no
entry in the db for an otherwise-valid ip. Callers never need a
try/except around this module — it always returns, never raises.

No separate DNS lookup happens here (NFR-9): callers pass in the stage-a
resolved server ip `testing/engine.py` already recorded on `TestResult`,
this module only ever turns THAT ip into a country code.

The mmdb read is blocking file I/O; wrapping this module's public
function in `asyncio.to_thread` when called from an async path is the
CALLER's job (CONVENTIONS.md) — this module stays a plain sync leaf with
no asyncio of its own, mirroring `parser/extract.py`.
"""

from __future__ import annotations

import logging
from pathlib import Path

import geoip2.database
import geoip2.errors
import maxminddb

logger = logging.getLogger(__name__)

# One `Reader` per distinct db path, opened lazily on first lookup and
# reused after (ARCH §2 "cached") rather than re-opening/re-mmap'ing the
# mmdb file on every single proxy lookup in a scan batch. A `None` value
# means "already tried this path and it isn't openable" — cached too, so a
# process running without the real mmdb bundled (this task's demo-gate
# deferral, see TASKS.md T19/T28) doesn't retry the failing open on every
# lookup. Keyed by path (not a single bare global) purely so tests can
# point at their own fixture path without fighting a stale cache left by
# another test — a real process only ever configures one `GEOLITE_DB`.
_readers: dict[Path, geoip2.database.Reader | None] = {}


def _get_reader(db_path: Path) -> geoip2.database.Reader | None:
    """Return the cached `Reader` for `db_path`, opening it on first use.
    `None` on any open failure (file absent, not a valid mmdb, permission
    error, ...) — logged once here, never raised.
    """
    if db_path in _readers:
        return _readers[db_path]
    try:
        reader = geoip2.database.Reader(str(db_path))
    except (OSError, maxminddb.InvalidDatabaseError) as exc:
        logger.warning("geo.db_unavailable path=%s error=%s", db_path, exc)
        reader = None
    _readers[db_path] = reader
    return reader


def country_for_ip(ip: str | None, db_path: Path) -> str | None:
    """ISO-2 country code for `ip` via the GeoLite2 db at `db_path`, or
    `None` on any miss (ARCH §7 EC-10) — this task's AC: "a geo-miss row
    ... is STILL listed (never dropped, never raises)", which this
    function's callers rely on by never needing to catch anything here.

    Misses: `ip` is `None` (stage-a DNS resolution failed, NFR-9); the mmdb
    file is missing/unopenable; `ip` is private/reserved/otherwise absent
    from the db (`AddressNotFoundError`); `ip` isn't a syntactically valid
    address (`ValueError`, geoip2's own parse check). Any other geoip2/
    maxminddb failure is also swallowed defensively (never let one bad ip
    take down a scan) but logged, since that would be unexpected.
    """
    if not ip:
        return None
    reader = _get_reader(db_path)
    if reader is None:
        return None
    try:
        response = reader.country(ip)
    except (geoip2.errors.AddressNotFoundError, ValueError):
        return None
    except Exception:
        logger.exception("geo.lookup_failed ip=%s", ip)
        return None
    iso_code = response.country.iso_code
    return str(iso_code) if iso_code else None
