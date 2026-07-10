"""Unit tests for `app.testing.xray` (T9).

`render_xray_config` is pure, so the per-protocol render shape is fully
unit-testable without a binary (CONVENTIONS: "pure logic gets unit tests").
The live spawn/listen/kill/free behavior is verified separately against the
real `/usr/bin/xray` per the T9 run-mode demo, not in this suite; the one
spawn test here is skipped whenever `XRAY_BIN` isn't set/executable so the
suite stays green on machines without xray installed.
"""

from __future__ import annotations

import os
import shutil
import socket
from pathlib import Path

import pytest

from app.parser.extract import extract_configs
from app.testing.xray import (
    XrayRunner,
    allocate_free_port,
    render_xray_config,
)

# --- allocate_free_port ---------------------------------------------------


def test_allocate_free_port_returns_bindable_port() -> None:
    port = allocate_free_port()

    assert 0 < port < 65536
    # The port must be free immediately after allocation (the whole point
    # of the trick) -- a fresh bind to it must succeed cleanly.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))


def test_allocate_free_port_returns_distinct_ports_across_calls() -> None:
    ports = {allocate_free_port() for _ in range(5)}

    assert len(ports) == 5


# --- render_xray_config: inbound shape (protocol-independent) ------------


def test_render_xray_config_socks_inbound_on_given_port(vless_uri: str) -> None:
    cfg = extract_configs(vless_uri)[0]

    rendered = render_xray_config(cfg, 40001)

    assert len(rendered["inbounds"]) == 1
    inbound = rendered["inbounds"][0]
    assert inbound["protocol"] == "socks"
    assert inbound["listen"] == "127.0.0.1"
    assert inbound["port"] == 40001
    assert inbound["settings"]["auth"] == "noauth"


# --- render_xray_config: per-protocol outbound shape ----------------------


def test_render_xray_config_vmess_outbound_shape(vmess_uri: str) -> None:
    cfg = extract_configs(vmess_uri)[0]

    rendered = render_xray_config(cfg, 40010)
    outbound = rendered["outbounds"][0]

    assert outbound["protocol"] == "vmess"
    vnext = outbound["settings"]["vnext"][0]
    assert vnext["address"] == "vmess.example.com"
    assert vnext["port"] == 443
    user = vnext["users"][0]
    assert user["id"] == "b831381d-6324-4d53-ad4f-8cda48b30811"
    assert user["security"] == "auto"
    stream = outbound["streamSettings"]
    assert stream["network"] == "ws"
    assert stream["wsSettings"]["path"] == "/ray"
    assert stream["security"] == "tls"
    assert stream["tlsSettings"]["serverName"] == "vmess.example.com"


def test_render_xray_config_vless_outbound_shape(vless_uri: str) -> None:
    cfg = extract_configs(vless_uri)[0]

    rendered = render_xray_config(cfg, 40011)
    outbound = rendered["outbounds"][0]

    assert outbound["protocol"] == "vless"
    vnext = outbound["settings"]["vnext"][0]
    assert vnext["address"] == "vless.example.com"
    user = vnext["users"][0]
    assert user["id"] == "b831381d-6324-4d53-ad4f-8cda48b30811"
    assert user["encryption"] == "none"
    stream = outbound["streamSettings"]
    assert stream["network"] == "ws"
    assert stream["wsSettings"]["headers"]["Host"] == "vless.example.com"
    assert stream["security"] == "tls"


def test_render_xray_config_vless_reality_outbound_shape(unclassified_vless_uri: str) -> None:
    """FR-10 unclassified-but-kept grpc+reality combo (T8) still renders a
    coherent xray config -- reality's extra params (pbk/sid/fp) map onto
    `realitySettings`.
    """
    cfg = extract_configs(unclassified_vless_uri)[0]

    rendered = render_xray_config(cfg, 40012)
    outbound = rendered["outbounds"][0]
    stream = outbound["streamSettings"]

    assert stream["network"] == "grpc"
    assert stream["grpcSettings"]["serviceName"] == "grpcsvc"
    assert stream["security"] == "reality"
    assert stream["realitySettings"]["publicKey"] == "abc123"
    assert stream["realitySettings"]["shortId"] == "de"
    assert stream["realitySettings"]["fingerprint"] == "chrome"


def test_render_xray_config_trojan_outbound_shape(trojan_uri: str) -> None:
    cfg = extract_configs(trojan_uri)[0]

    rendered = render_xray_config(cfg, 40013)
    outbound = rendered["outbounds"][0]

    assert outbound["protocol"] == "trojan"
    server = outbound["settings"]["servers"][0]
    assert server["address"] == "trojan.example.com"
    assert server["port"] == 443
    assert server["password"] == "Sup3rSecretPass"
    assert outbound["streamSettings"]["security"] == "tls"


def test_render_xray_config_shadowsocks_outbound_shape(ss_sip002_uri: str) -> None:
    cfg = extract_configs(ss_sip002_uri)[0]

    rendered = render_xray_config(cfg, 40014)
    outbound = rendered["outbounds"][0]

    assert outbound["protocol"] == "shadowsocks"
    server = outbound["settings"]["servers"][0]
    assert server["address"] == "ss1.example.com"
    assert server["port"] == 8388
    assert server["method"] == "aes-256-gcm"
    assert server["password"] == "Sup3rSecret"


def test_render_xray_config_has_direct_freedom_outbound(trojan_uri: str) -> None:
    """A `direct`/`freedom` outbound is always present alongside `proxy` so
    xray has a routable default even before T10 adds any routing rules.
    """
    cfg = extract_configs(trojan_uri)[0]

    rendered = render_xray_config(cfg, 40015)

    tags = [o["tag"] for o in rendered["outbounds"]]
    assert tags == ["proxy", "direct"]
    assert rendered["outbounds"][1]["protocol"] == "freedom"


# --- live spawn (skipped without a real XRAY_BIN) -------------------------

_XRAY_BIN = os.environ.get("XRAY_BIN", "")


@pytest.mark.skipif(
    not _XRAY_BIN or not shutil.which(_XRAY_BIN),
    reason="XRAY_BIN not set to an executable xray-core binary",
)
async def test_xray_runner_start_listens_and_stop_frees_port(trojan_uri: str) -> None:
    """Smoke-level live check that start() actually spawns a listening
    process and stop() actually kills it and frees the port -- the fuller
    demonstration (process count, cross-check via `pgrep`) is run manually
    per the T9 run-mode steps, not as part of the automated suite.
    """
    cfg = extract_configs(trojan_uri)[0]

    runner = await XrayRunner.start(cfg, Path(_XRAY_BIN))
    try:
        assert runner.process.returncode is None
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            sock.connect(("127.0.0.1", runner.port))
    finally:
        await runner.stop()

    assert runner.process.returncode is not None
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", runner.port))
