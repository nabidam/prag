"""Shared pytest fixtures: an isolated, initialized temp-db per test, plus
(T8) reusable real-world-shaped sample config links for the parser tests.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app import db


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """A fresh, not-yet-created sqlite file path inside pytest's tmp_path."""
    return tmp_path / "app.db"


@pytest.fixture
def db_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """An initialized (schema created + settings seeded) sqlite connection."""
    conn = db.open_db(db_path)
    try:
        yield conn
    finally:
        conn.close()


# --- T8 parser sample configs -----------------------------------------
#
# Built programmatically (base64/json) rather than hand-typed so the
# fixtures are guaranteed to be well-formed; the shapes (field names,
# query params, encodings) mirror what real subscription channels emit.


@pytest.fixture
def vmess_uri() -> str:
    """A common vmess:// link: base64-encoded JSON payload."""
    payload = {
        "v": "2",
        "ps": "US-Node-1",
        "add": "vmess.example.com",
        "port": "443",
        "id": "b831381d-6324-4d53-ad4f-8cda48b30811",
        "aid": "0",
        "scy": "auto",
        "net": "ws",
        "type": "none",
        "host": "vmess.example.com",
        "path": "/ray",
        "tls": "tls",
        "sni": "vmess.example.com",
    }
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    return f"vmess://{encoded}"


@pytest.fixture
def vless_uri() -> str:
    """A vless:// URI-form link with a ws+tls transport/security combo."""
    return (
        "vless://b831381d-6324-4d53-ad4f-8cda48b30811@vless.example.com:443"
        "?type=ws&security=tls&path=%2Fray&host=vless.example.com"
        "&sni=vless.example.com#US-Node-2"
    )


@pytest.fixture
def vless_uri_same_endpoint_reordered() -> str:
    """Same uuid/host/port/transport/security as `vless_uri` but a
    different remark and reordered query params — must dedup to the same
    identity as `vless_uri`.
    """
    return (
        "vless://b831381d-6324-4d53-ad4f-8cda48b30811@vless.example.com:443"
        "?security=tls&sni=vless.example.com&host=vless.example.com"
        "&path=%2Fray&type=ws#Renamed-Copy"
    )


@pytest.fixture
def trojan_uri() -> str:
    """A trojan:// URI-form link (password@host:port?params#remark)."""
    return (
        "trojan://Sup3rSecretPass@trojan.example.com:443"
        "?security=tls&type=tcp&sni=trojan.example.com#US-Node-3"
    )


@pytest.fixture
def ss_sip002_uri() -> str:
    """`ss://` SIP002 form: base64(method:password)@host:port#remark."""
    cred = base64.b64encode(b"aes-256-gcm:Sup3rSecret").decode("ascii")
    return f"ss://{cred}@ss1.example.com:8388#US-Node-4"


@pytest.fixture
def ss_legacy_uri() -> str:
    """`ss://` legacy form: base64(method:password@host:port)#remark, for
    the SAME endpoint (method/password/host/port) as `ss_sip002_uri` — the
    two must dedup to the same identity despite the different encoding.
    """
    whole = base64.b64encode(b"aes-256-gcm:Sup3rSecret@ss1.example.com:8388").decode("ascii")
    return f"ss://{whole}#Legacy-Copy"


@pytest.fixture
def ss_different_endpoint_uri() -> str:
    """A genuinely different ss endpoint (different port) — must NOT share
    an identity with `ss_sip002_uri`/`ss_legacy_uri`.
    """
    cred = base64.b64encode(b"aes-256-gcm:Sup3rSecret").decode("ascii")
    return f"ss://{cred}@ss1.example.com:9999#Different-Port"


@pytest.fixture
def malformed_vmess_uri() -> str:
    """Not valid base64 — must be skipped, not raised."""
    return "vmess://%%%not-base64-at-all%%%"


@pytest.fixture
def unclassified_vless_uri() -> str:
    """A syntactically valid vless link with an unrecognized/unusual
    transport+security combo (grpc + reality) — FR-10: must still be KEPT,
    not discarded, even though the parser doesn't specially interpret
    reality's extra params (pbk/sid/fp), which just pass through `params`.
    """
    return (
        "vless://b831381d-6324-4d53-ad4f-8cda48b30811@reality.example.com:8443"
        "?type=grpc&security=reality&pbk=abc123&sid=de&fp=chrome"
        "&serviceName=grpcsvc#Reality-Node"
    )


@pytest.fixture
def mixed_corpus_text(
    vmess_uri: str,
    vless_uri: str,
    trojan_uri: str,
    ss_sip002_uri: str,
    malformed_vmess_uri: str,
) -> str:
    """Plain multi-line channel-dump text: one link of each protocol, a
    malformed link, and noise lines interspersed — five parseable links.
    """
    return "\n".join(
        [
            "New free proxies dropped, enjoy:",
            vmess_uri,
            "",
            "-- also try this one --",
            vless_uri,
            trojan_uri,
            "join our channel @freeproxies for more",
            ss_sip002_uri,
            malformed_vmess_uri,
            "that's all for today, more tomorrow!",
        ]
    )


@pytest.fixture
def subscription_blob(
    vmess_uri: str,
    vless_uri: str,
    trojan_uri: str,
    ss_sip002_uri: str,
    ss_legacy_uri: str,
) -> str:
    """A base64 subscription blob: base64 of a newline-joined list of
    links (standard sub format, ARCH §4 `/sub`), five links total.
    """
    joined = "\n".join([vmess_uri, vless_uri, trojan_uri, ss_sip002_uri, ss_legacy_uri])
    return base64.b64encode(joined.encode("utf-8")).decode("ascii")
