"""Pure functions: channel text/base64 blobs -> normalized `ParsedConfig`s
(ARCHITECTURE.md §2 — `parser/extract.py` is a leaf/pure module: no
network, no DB, no subprocess, no filesystem, deterministic only).

Public surface: `extract_configs`. Everything else here is an
implementation detail (per-protocol parsers, base64/subscription
detection) kept in this one file per CONVENTIONS ("keep the public
surface in extract.py" if a per-protocol split were needed — it isn't,
this stays under the ~250 line guideline).

Robustness contract (FR-8/9/10/11):
- A malformed/undecodable link is skipped silently (logged at debug) —
  never raised out of `extract_configs`, so one bad link in a channel
  dump can't kill a scan.
- An unclassifiable-but-valid config (recognized protocol + syntactically
  valid endpoint, but an unrecognized transport/security combination) is
  still kept, with `raw_uri` preserved verbatim — this module never
  validates transport/security against a fixed enum, it just carries
  whatever the link says (FR-10).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from urllib.parse import parse_qs, unquote, urlsplit

from app.parser.models import ParsedConfig, compute_identity

logger = logging.getLogger(__name__)

# Matches a config link token starting at one of the four schemes, up to
# the next whitespace or an obvious delimiter a chat client/HTML would
# wrap it in. Used both to find links embedded in noisy plain text and to
# re-scan a decoded subscription blob.
_LINK_RE = re.compile(r"(?:vmess|vless|trojan|ss)://[^\s<>\"]+")


def extract_configs(text: str) -> list[ParsedConfig]:
    """Parse every vmess/vless/trojan/ss link found in `text`.

    `text` may be: plain multi-line text with links interspersed with
    noise, or a single base64-encoded subscription blob (a newline-joined
    list of links) — both are detected and handled. Malformed links are
    skipped; see module docstring.
    """
    working_text = text if _LINK_RE.search(text) else (_try_decode_subscription(text) or text)
    configs: list[ParsedConfig] = []
    for link in _LINK_RE.findall(working_text):
        cfg = _parse_link(link)
        if cfg is not None:
            configs.append(cfg)
    return configs


def _try_decode_subscription(text: str) -> str | None:
    """If `text` is (as a whole) a base64 subscription blob that decodes to
    text containing at least one recognized link, return the decoded text.
    Otherwise return None (caller falls back to scanning `text` directly).
    """
    stripped = text.strip()
    if not stripped:
        return None
    try:
        decoded = _b64decode(stripped).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return decoded if _LINK_RE.search(decoded) else None


def _b64decode(data: str) -> bytes:
    """Strict base64 decode tolerant of the variations seen in the wild:
    stray whitespace/newlines, missing `=` padding, and the urlsafe
    alphabet (`-`/`_` instead of `+`/`/`). `validate=True` so genuinely
    invalid input raises rather than being silently mangled (needed to
    tell "this is base64" from "this is plain text") apart.
    """
    stripped = "".join(data.split())
    translated = stripped.translate(str.maketrans("-_", "+/"))
    padded = translated + "=" * (-len(translated) % 4)
    return base64.b64decode(padded, validate=True)


def _parse_link(uri: str) -> ParsedConfig | None:
    """Dispatch by scheme; never raises — a malformed link is logged at
    debug and skipped (ARCH §7 boundary rule applied to this leaf module).
    """
    uri = uri.strip()
    try:
        if uri.startswith("vmess://"):
            return _parse_vmess(uri)
        if uri.startswith("vless://"):
            return _parse_vless(uri)
        if uri.startswith("trojan://"):
            return _parse_trojan(uri)
        if uri.startswith("ss://"):
            return _parse_ss(uri)
    except Exception:  # noqa: BLE001 - a bad link must never abort a scan
        logger.debug("parser.skip_malformed uri=%s", uri, exc_info=True)
        return None
    return None


def _parse_vmess(uri: str) -> ParsedConfig | None:
    """`vmess://BASE64(JSON)` — the common format (FR-8)."""
    body = uri[len("vmess://") :].split("#", 1)[0].split("?", 1)[0]
    payload = json.loads(_b64decode(body).decode("utf-8"))

    address = str(payload["add"]).strip()
    port = int(payload["port"])
    auth = str(payload["id"]).strip().lower()
    if not address or not auth:
        return None

    remark_raw = payload.get("ps")
    remark = str(remark_raw).strip() or None if remark_raw is not None else None
    transport = str(payload.get("net") or "tcp").lower()
    security = str(payload.get("tls") or "none").lower()
    skip_keys = {"add", "port", "id", "ps", "net", "tls", "v"}
    params = {k: str(v) for k, v in payload.items() if k not in skip_keys and v not in (None, "")}

    identity = compute_identity("vmess", address, port, auth, transport, security)
    return ParsedConfig(
        protocol="vmess",
        address=address,
        port=port,
        remark=remark,
        auth=auth,
        transport=transport,
        security=security,
        raw_uri=uri,
        identity=identity,
        params=params,
    )


def _parse_vless(uri: str) -> ParsedConfig | None:
    """`vless://uuid@host:port?params#remark` (FR-8)."""
    split = urlsplit(uri)
    address = split.hostname
    port = split.port
    uuid = unquote(split.username or "")
    if not address or not port or not uuid:
        return None

    query = {k: v[0] for k, v in parse_qs(split.query).items() if v}
    remark = unquote(split.fragment) or None
    transport = query.pop("type", "tcp").lower()
    security = query.pop("security", "none").lower()
    auth = uuid.lower()

    identity = compute_identity("vless", address, port, auth, transport, security)
    return ParsedConfig(
        protocol="vless",
        address=address.lower(),
        port=port,
        remark=remark,
        auth=auth,
        transport=transport,
        security=security,
        raw_uri=uri,
        identity=identity,
        params=query,
    )


def _parse_trojan(uri: str) -> ParsedConfig | None:
    """`trojan://password@host:port?params#remark` (FR-8)."""
    split = urlsplit(uri)
    address = split.hostname
    port = split.port
    password = unquote(split.username or "")
    if not address or not port or not password:
        return None

    query = {k: v[0] for k, v in parse_qs(split.query).items() if v}
    remark = unquote(split.fragment) or None
    transport = query.pop("type", "tcp").lower()
    # Trojan implies TLS by protocol convention when the link omits `security`.
    security = query.pop("security", "tls").lower()

    identity = compute_identity("trojan", address, port, password, transport, security)
    return ParsedConfig(
        protocol="trojan",
        address=address.lower(),
        port=port,
        remark=remark,
        auth=password,
        transport=transport,
        security=security,
        raw_uri=uri,
        identity=identity,
        params=query,
    )


def _parse_ss(uri: str) -> ParsedConfig | None:
    """`ss://` — both legacy (`BASE64(method:password@host:port)`) and
    SIP002 (`BASE64(method:password)@host:port`, or an unencoded
    `method:password@host:port` userinfo some generators emit) (FR-8).

    Parsed by hand rather than via `urlsplit`: legacy's base64 blob can
    contain `/`, which `urlsplit` would otherwise read as a path separator.
    """
    body = uri[len("ss://") :]
    body, _, fragment = body.partition("#")
    remark = unquote(fragment) or None
    body, _, query_str = body.partition("?")
    params = {k: v[0] for k, v in parse_qs(query_str).items() if v}

    if "@" in body:
        cred_part, _, hostport = body.rpartition("@")
        try:
            decoded_cred = _b64decode(cred_part).decode("utf-8")
            method, _, password = decoded_cred.partition(":")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            method, _, password = unquote(cred_part).partition(":")
    else:
        decoded_all = _b64decode(body).decode("utf-8")
        cred_part, _, hostport = decoded_all.partition("@")
        method, _, password = cred_part.partition(":")

    if not method or not password or ":" not in hostport:
        return None
    address, _, port_str = hostport.rpartition(":")
    if not address or not port_str.isdigit():
        return None
    port = int(port_str)
    method = method.strip().lower()
    password = password.strip()
    auth = f"{method}:{password}"
    # Plain ss has no TLS/transport layer of its own (its AEAD cipher is
    # already part of `auth`); a v2ray-plugin obfs/ws layer, if present,
    # lives in `params["plugin"]` for a later task (T9) to interpret.
    transport = "tcp"
    security = "none"

    identity = compute_identity("ss", address, port, auth, transport, security)
    return ParsedConfig(
        protocol="ss",
        address=address.lower(),
        port=port,
        remark=remark,
        auth=auth,
        transport=transport,
        security=security,
        raw_uri=uri,
        identity=identity,
        params=params,
    )
