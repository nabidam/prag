"""Render an xray-core JSON config for a `ParsedConfig` and spawn/kill the
xray-core subprocess that serves it on a local socks proxy (ARCHITECTURE.md
§2 — `testing/xray.py` row: rendering + process lifecycle only, no business
logic — no probing (`testing/engine.py`, T10), no persistence).

Two independent pieces:
- `render_xray_config`: pure, `(ParsedConfig, port) -> dict` — unit-testable
  without spawning anything.
- `XrayRunner` (+ `run_xray` context manager): spawns `XRAY_BIN run -c
  <tmpfile>` via `asyncio.create_subprocess_exec`, waits for the socks port
  to actually accept connections, and on stop hard-kills the process
  (terminate -> wait -> kill escalation, ARCH §7) and always frees the port
  + removes the temp config file — every exit path (normal, exception,
  timeout) goes through a `finally` (CONVENTIONS: "every subprocess release
  in a finally").

NFR-2: a rendered config carries the raw auth material (uuid/password) for
the target server — it is never logged here; only non-secret summary
fields (protocol/address/port/socks port) are logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.parser.models import ParsedConfig

logger = logging.getLogger(__name__)


class XraySpawnError(Exception):
    """The xray-core subprocess failed to start or never opened its socks
    port before the readiness deadline (ARCH §7 EC-6-style timeout)."""


def allocate_free_port() -> int:
    """Ask the OS for a free local TCP port: bind `("127.0.0.1", 0)`, read
    back the assigned port, close the socket. There is a small, accepted
    TOCTOU race between this close and the caller's subsequent bind (some
    other process could grab the port in between) — at v1's scale (a bounded
    worker pool of short-lived xray subprocesses on one host) this is not
    worth the complexity of a hold-open-until-exec dance; a bind failure
    surfaces as a normal `XraySpawnError` from `XrayRunner.start`.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --- pure render: ParsedConfig -> xray-core JSON --------------------------


def render_xray_config(cfg: ParsedConfig, socks_port: int) -> dict[str, Any]:
    """Render a full xray-core JSON config: a no-auth socks5 inbound bound to
    `socks_port` on loopback, plus an outbound built from `cfg` for its
    protocol. Pure function, no I/O — the seam `testing/xray.py`'s unit
    tests exercise directly.
    """
    outbound = _render_outbound(cfg)
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "tag": "socks-in",
                "listen": "127.0.0.1",
                "port": socks_port,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": False},
            }
        ],
        "outbounds": [outbound, {"tag": "direct", "protocol": "freedom"}],
    }


def _render_outbound(cfg: ParsedConfig) -> dict[str, Any]:
    if cfg.protocol == "vmess":
        return _render_vmess(cfg)
    if cfg.protocol == "vless":
        return _render_vless(cfg)
    if cfg.protocol == "trojan":
        return _render_trojan(cfg)
    if cfg.protocol == "ss":
        return _render_shadowsocks(cfg)
    # ParsedConfig.protocol is a 4-way Literal, so this is unreachable for
    # any value the parser actually produces; kept as a typed guard rather
    # than trusting that invariant silently (CONVENTIONS: never swallow).
    raise ValueError(f"unsupported protocol: {cfg.protocol!r}")


def _render_vmess(cfg: ParsedConfig) -> dict[str, Any]:
    alter_id_raw = cfg.params.get("aid", "0")
    alter_id = int(alter_id_raw) if alter_id_raw.isdigit() else 0
    return {
        "tag": "proxy",
        "protocol": "vmess",
        "settings": {
            "vnext": [
                {
                    "address": cfg.address,
                    "port": cfg.port,
                    "users": [
                        {
                            "id": cfg.auth,
                            "alterId": alter_id,
                            "security": cfg.params.get("scy", "auto"),
                        }
                    ],
                }
            ]
        },
        "streamSettings": _render_stream_settings(cfg),
    }


def _render_vless(cfg: ParsedConfig) -> dict[str, Any]:
    user: dict[str, Any] = {"id": cfg.auth, "encryption": "none"}
    flow = cfg.params.get("flow")
    if flow:
        user["flow"] = flow
    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": {"vnext": [{"address": cfg.address, "port": cfg.port, "users": [user]}]},
        "streamSettings": _render_stream_settings(cfg),
    }


def _render_trojan(cfg: ParsedConfig) -> dict[str, Any]:
    return {
        "tag": "proxy",
        "protocol": "trojan",
        "settings": {
            "servers": [{"address": cfg.address, "port": cfg.port, "password": cfg.auth}]
        },
        "streamSettings": _render_stream_settings(cfg),
    }


def _render_shadowsocks(cfg: ParsedConfig) -> dict[str, Any]:
    # `cfg.auth` is "method:password" (parser/models.py docstring). A
    # v2ray-plugin obfs layer in `params["plugin"]`, if present, would need
    # an external plugin binary xray shells out to — out of scope for v1
    # (not doing: only the two auth fields are rendered).
    method, _, password = cfg.auth.partition(":")
    return {
        "tag": "proxy",
        "protocol": "shadowsocks",
        "settings": {
            "servers": [
                {"address": cfg.address, "port": cfg.port, "method": method, "password": password}
            ]
        },
        "streamSettings": _render_stream_settings(cfg),
    }


def _render_stream_settings(cfg: ParsedConfig) -> dict[str, Any]:
    """`cfg.transport`/`cfg.security` -> xray `streamSettings`. Unrecognized
    transport/security values (ARCH parser FR-10 lets them through) fall
    back to a bare `{"network": <value>}` / `{"security": <value>}` rather
    than raising — xray itself will reject an invalid config at spawn time,
    which surfaces as `XraySpawnError`, and that's an acceptable place for
    that failure to appear (T9 doesn't validate business meaning).
    """
    params = cfg.params
    network = cfg.transport or "tcp"
    stream: dict[str, Any] = {"network": network}

    if network == "ws":
        stream["wsSettings"] = {
            "path": params.get("path", "/"),
            "headers": {"Host": params.get("host", cfg.address)},
        }
    elif network in ("http", "h2"):
        stream["network"] = "http"
        stream["httpSettings"] = {
            "path": params.get("path", "/"),
            "host": [params.get("host", cfg.address)],
        }
    elif network == "grpc":
        stream["grpcSettings"] = {"serviceName": params.get("serviceName", "")}

    security = cfg.security or "none"
    stream["security"] = security
    if security == "tls":
        tls: dict[str, Any] = {
            "serverName": params.get("sni", cfg.address),
            # v1 tests reachability of whatever a channel posted, including
            # self-signed/expired certs on otherwise-live proxies — cert
            # trust is not part of what "working" means here.
            "allowInsecure": True,
        }
        if "alpn" in params:
            tls["alpn"] = params["alpn"].split(",")
        if "fp" in params:
            tls["fingerprint"] = params["fp"]
        stream["tlsSettings"] = tls
    elif security == "reality":
        stream["realitySettings"] = {
            "serverName": params.get("sni", cfg.address),
            "publicKey": params.get("pbk", ""),
            "shortId": params.get("sid", ""),
            "fingerprint": params.get("fp", "chrome"),
        }
    return stream


# --- subprocess lifecycle ---------------------------------------------


@dataclass
class XrayRunner:
    """A running xray-core subprocess bound to one local socks port. Build
    via `XrayRunner.start`; always release via `.stop()` (or use `run_xray`,
    which guarantees `.stop()` in a `finally`).
    """

    process: asyncio.subprocess.Process
    port: int
    config_path: Path

    @classmethod
    async def start(
        cls,
        cfg: ParsedConfig,
        xray_bin: Path,
        *,
        ready_timeout_s: float = 5.0,
    ) -> XrayRunner:
        """Allocate a free port, render+write the config, spawn `xray run`,
        and block until the socks port is accepting connections (or raise
        `XraySpawnError` at the timeout). Every failure path here kills any
        process it managed to start and removes the temp file before
        raising — nothing is left running/on-disk on a failed start.
        """
        port = allocate_free_port()
        config_path = _write_config_file(render_xray_config(cfg, port))
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                str(xray_bin),
                "run",
                "-c",
                str(config_path),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            logger.info(
                "xray.start protocol=%s address=%s port=%s socks_port=%s pid=%s",
                cfg.protocol,
                cfg.address,
                cfg.port,
                port,
                process.pid,
            )
            await _wait_until_listening(port, process, timeout_s=ready_timeout_s)
        except Exception:
            if process is not None:
                await _hard_kill(process)
            config_path.unlink(missing_ok=True)
            raise
        return cls(process=process, port=port, config_path=config_path)

    async def stop(self) -> None:
        """Hard-kill the subprocess (terminate -> wait -> kill escalation)
        and remove the temp config file. Safe to call more than once and
        safe to call if the process already exited on its own.
        """
        try:
            await _hard_kill(self.process)
        finally:
            self.config_path.unlink(missing_ok=True)
        logger.info("xray.stop socks_port=%s pid=%s", self.port, self.process.pid)


@asynccontextmanager
async def run_xray(
    cfg: ParsedConfig,
    xray_bin: Path,
    *,
    ready_timeout_s: float = 5.0,
) -> AsyncIterator[XrayRunner]:
    """`async with run_xray(cfg, xray_bin) as runner:` — start on entry,
    guaranteed `.stop()` in a `finally` on exit (normal, exception, or
    cancellation), so callers (T10's engine) never need to remember the
    stop call themselves.
    """
    runner = await XrayRunner.start(cfg, xray_bin, ready_timeout_s=ready_timeout_s)
    try:
        yield runner
    finally:
        await runner.stop()


def _write_config_file(rendered: dict[str, Any]) -> Path:
    fd, path_str = tempfile.mkstemp(prefix="xray-config-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rendered, f)
    return Path(path_str)


async def _wait_until_listening(
    port: int,
    process: asyncio.subprocess.Process,
    *,
    timeout_s: float,
    poll_interval_s: float = 0.05,
) -> None:
    """Poll `127.0.0.1:port` until a TCP connect succeeds, the process dies
    first (raise immediately, no point waiting out the timeout), or
    `timeout_s` elapses (raise `XraySpawnError`)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        if process.returncode is not None:
            raise XraySpawnError(
                f"xray exited before its socks port opened (code={process.returncode})"
            )
        if await _can_connect(port):
            return
        if loop.time() >= deadline:
            raise XraySpawnError(f"xray socks port {port} did not open within {timeout_s}s")
        await asyncio.sleep(poll_interval_s)


async def _can_connect(port: int, *, connect_timeout_s: float = 0.5) -> bool:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port), timeout=connect_timeout_s
        )
    except (OSError, TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True


async def _hard_kill(
    process: asyncio.subprocess.Process, *, terminate_timeout_s: float = 3.0
) -> None:
    """ARCH §7 isolation: terminate -> wait -> kill escalation. A no-op if
    the process already exited."""
    if process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=terminate_timeout_s)
    except TimeoutError:
        process.kill()
        await process.wait()
