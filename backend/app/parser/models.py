"""Domain shapes for the parser (ARCHITECTURE.md §2 — leaf/pure module).

`ParsedConfig` is the normalized, protocol-agnostic view of one proxy
config link that `extract.py` produces. Its fields line up with
`pool/schema.sql`'s `proxies` columns so a later chunk (scheduler, T11)
can persist one of these without re-deriving anything: `raw_uri` is stored
and re-served verbatim (ARCH §9) and `identity` is the dedup key enforced
by `UNIQUE(identity)` (ARCH §3).

Pure data + one pure function (`compute_identity`). No I/O.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Literal

Protocol = Literal["vmess", "vless", "trojan", "ss"]


def compute_identity(
    protocol: str,
    address: str,
    port: int,
    auth: str,
    transport: str,
    security: str,
) -> str:
    """The dedup identity (ARCH §3): sha256 hex of a normalized tuple of the
    endpoint-defining fields (protocol, host, port, auth material,
    transport, security) — deliberately excludes remark/name, so two links
    to the same endpoint with different display names collapse to one.

    Callers are responsible for normalizing each field before calling this
    (lower-cased host, canonical uuid/method casing, default fallbacks for
    absent transport/security) so that textually-different-but-equivalent
    links produce the same string here.
    """
    normalized = "|".join(
        [
            protocol.lower(),
            address.lower(),
            str(port),
            auth,
            (transport or "tcp").lower(),
            (security or "none").lower(),
        ]
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ParsedConfig:
    """One normalized proxy config, ready to test/display/persist.

    - `auth`: protocol-specific auth material used in the identity — uuid
      (vmess/vless), password (trojan), or `method:password` (ss).
    - `transport`/`security`: the network/TLS combo (ws|grpc|tcp|http…,
      tls|reality|xtls|none…) — stored as given, never validated against a
      fixed enum here (FR-10: an unrecognized combo is kept, not dropped).
    - `params`: catch-all for the remaining protocol-specific query
      params (path, host header, sni, alpn, fp, plugin, …) that a later
      task (T9, xray config render) needs but this task does not interpret.
    - `raw_uri`: the original link, byte-for-byte, never rewritten (ARCH §9).
    - `identity`: the dedup key, see `compute_identity`.
    """

    protocol: Protocol
    address: str
    port: int
    remark: str | None
    auth: str
    transport: str
    security: str
    raw_uri: str
    identity: str
    params: dict[str, str] = field(default_factory=dict)
