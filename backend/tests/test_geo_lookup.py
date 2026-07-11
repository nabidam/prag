"""Tests for `app.geo.lookup` (T19).

Pure/leaf module (CONVENTIONS: "geo stays a pure/leaf module") — no DB, no
scheduler, no real mmdb file needed. The AC this task cares about:
- a geo-miss (no ip, no db file, private/unresolvable ip, or any other
  reader failure) returns `None`, never raises;
- a real lookup returns the ISO-2 code from the mmdb response.

There is no bundled GeoLite2-Country.mmdb yet (that's T28's job, see
TASKS.md T19/T28) so the positive path here fakes the `geoip2.database.
Reader` seam directly (CONVENTIONS "thin tests with the subprocess/seam
faked" — the equivalent seam for this module is the mmdb reader) rather
than reading a real database file. The miss path is exercised against a
genuinely absent file on disk, which is the real, demonstrable T19
behavior (no db bundled yet).
"""

from __future__ import annotations

from pathlib import Path

import geoip2.database
import geoip2.errors
import pytest

from app.geo import lookup


@pytest.fixture(autouse=True)
def _clear_reader_cache() -> None:
    """`lookup._get_reader` caches by db path (ARCH §2 "cached") — clear it
    before each test so one test's cached `Reader`/`None` never leaks into
    another's assertions, even though distinct tests already mostly use
    distinct paths.
    """
    lookup._readers.clear()


class _FakeCountry:
    def __init__(self, iso_code: str | None) -> None:
        self.iso_code = iso_code


class _FakeCountryResponse:
    def __init__(self, iso_code: str | None) -> None:
        self.country = _FakeCountry(iso_code)


class _FakeReader:
    """Stand-in for `geoip2.database.Reader` — the real reader's `.country`
    is what `country_for_ip` calls; this fake never touches a real mmdb.
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def country(self, ip: str) -> _FakeCountryResponse:
        if ip == "203.0.113.5":
            return _FakeCountryResponse("DE")
        if ip == "203.0.113.6":
            return _FakeCountryResponse(None)  # db has a record with no iso_code
        raise geoip2.errors.AddressNotFoundError("not in the db")


# --- geo-miss paths (ARCH §7 EC-10: never raises, always None) -----------


def test_country_for_ip_returns_none_for_none_ip(tmp_path: Path) -> None:
    assert lookup.country_for_ip(None, tmp_path / "GeoLite2-Country.mmdb") is None


def test_country_for_ip_returns_none_when_db_file_missing(tmp_path: Path) -> None:
    # This is the actual T19 runtime state (no real mmdb bundled yet).
    missing_db = tmp_path / "does-not-exist.mmdb"
    assert not missing_db.exists()
    assert lookup.country_for_ip("203.0.113.5", missing_db) is None


def test_country_for_ip_returns_none_when_db_file_is_corrupt(tmp_path: Path) -> None:
    corrupt_db = tmp_path / "corrupt.mmdb"
    corrupt_db.write_bytes(b"not a real mmdb")
    assert lookup.country_for_ip("203.0.113.5", corrupt_db) is None


def test_country_for_ip_returns_none_for_address_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(geoip2.database, "Reader", _FakeReader)
    db_path = tmp_path / "fake.mmdb"
    assert lookup.country_for_ip("198.51.100.1", db_path) is None


def test_country_for_ip_returns_none_when_response_has_no_iso_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(geoip2.database, "Reader", _FakeReader)
    db_path = tmp_path / "fake.mmdb"
    assert lookup.country_for_ip("203.0.113.6", db_path) is None


def test_country_for_ip_missing_db_does_not_retry_open_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_attempts = 0
    real_reader = geoip2.database.Reader

    def counting_reader(path: str) -> geoip2.database.Reader:
        nonlocal open_attempts
        open_attempts += 1
        return real_reader(path)

    monkeypatch.setattr(geoip2.database, "Reader", counting_reader)
    missing_db = tmp_path / "does-not-exist.mmdb"
    assert lookup.country_for_ip("203.0.113.5", missing_db) is None
    assert lookup.country_for_ip("203.0.113.5", missing_db) is None
    assert open_attempts == 1


# --- positive path (reader seam faked — real mmdb deferred to T28) -------


def test_country_for_ip_returns_iso_code_from_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(geoip2.database, "Reader", _FakeReader)
    db_path = tmp_path / "fake.mmdb"
    assert lookup.country_for_ip("203.0.113.5", db_path) == "DE"


def test_country_for_ip_caches_reader_across_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    constructions: list[str] = []

    class _CountingFakeReader(_FakeReader):
        def __init__(self, path: str) -> None:
            constructions.append(path)
            super().__init__(path)

    monkeypatch.setattr(geoip2.database, "Reader", _CountingFakeReader)
    db_path = tmp_path / "fake.mmdb"
    assert lookup.country_for_ip("203.0.113.5", db_path) == "DE"
    assert lookup.country_for_ip("203.0.113.5", db_path) == "DE"
    assert len(constructions) == 1
