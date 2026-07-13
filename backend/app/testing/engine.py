"""Bounded worker pool that stage-tests `ParsedConfig`s over a locally
spawned xray-core proxy (ARCHITECTURE.md §2 — `testing/engine.py` row:
bounded pool + staged connectivity/probe logic; it does NOT decide *what*
to test — the scheduler (T11) does that — and does NOT persist; it only
returns `TestResult`s for the caller to store).

Two stages per config (FR-13/14/15/16):
- stage-a (connectivity + latency): spawn the xray socks proxy for the
  config via `testing/xray.py`'s `run_xray` and time how long that takes
  to become ready. Also resolves the config's server hostname to an IP
  here — once — so a later geo lookup (NFR-9) never needs a second DNS
  query. A config that can't even get its local socks proxy up
  (`XraySpawnError`) is `dead` without needing stage-b.
- stage-b (HTTP probe): an async HTTP GET to `probe_url` routed through
  the just-started local socks proxy. 2xx => `working`, anything else
  (non-2xx, connect/read failure) => `dead` (EC-7: connects locally,
  won't actually route).

T24 adds an optional third stage, stage-c (FR-17), exposed as the
separate `speed_test_configs` entry point below rather than folded into
`test_configs`: the caller (scheduler) only ever invokes it on the
already-narrowed top-N lowest-latency batch from a `test_configs` run
that just completed, so it deliberately takes plain `ParsedConfig`s (not
`TestResult`s) and re-spawns xray per config rather than trying to keep
stage-a/b's socks proxy alive across the two calls. Stage-c downloads a
DEDICATED `speed_url` (its own settings knob), NOT the latency `probe_url`
— `probe_url` defaults to a 204-No-Content connectivity endpoint (empty
body) that would always measure 0 kbps. It streams `speed_url` through the
local socks proxy for a bounded window and converts the bytes received to
kbps (a slow proxy yields a real throughput number from the partial
download rather than a read-timeout); any hard failure (spawn, connect,
HTTP error) yields `speed_kbps=None` for that config rather than affecting
its already-decided `working` status — stage-c is purely additive metadata
(ARCH §7: a stage-c miss is not treated like a stage-a/b failure).

Isolation (ARCH §7, NFR-7): the whole per-config test (both stages) runs
under one `asyncio.wait_for` deadline in ADDITION to `run_xray`'s own
internal readiness timeout — this is the engine's own guard so a hang
anywhere in the seam (not just inside xray's readiness wait) still gets
hard-killed. `run_xray` is an async context manager whose `finally`
always calls `XrayRunner.stop()` (terminate -> kill escalation, ARCH §7);
because `asyncio.wait_for` cancels and *awaits* the inner coroutine before
raising `TimeoutError`, that cleanup has already run by the time this
module treats a timeout as `dead`. The `asyncio.Semaphore(N)` slot is
held via `async with semaphore:`, whose `__aexit__` releases it
unconditionally (normal return, exception, or cancellation) — so one
hung/failing config can never starve the pool (NFR-7's bounded
concurrency invariant).

Boundary: no SQL, no Telegram, no decision about which configs to test —
the scheduler (T11) reads settings + the config batch and calls
`test_configs` with them explicitly, which is also why this module reads
`connect_timeout_s`/`probe_timeout_s`/`probe_url`/`test_workers` as plain
parameters rather than touching `pool/repo.py` itself (only `repo.py`
writes/reads settings SQL, per CONVENTIONS).

NFR-2: never log auth material — only identity/address/port/status.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx

from app.parser.models import ParsedConfig
from app.testing.xray import XraySpawnError, run_xray

logger = logging.getLogger(__name__)


class TestTimeout(Exception):
    """A config's staged test (stage-a spawn+ready, stage-b probe) did not
    complete within its allotted budget (`connect_timeout_s +
    probe_timeout_s`). By the time this is raised the xray subprocess has
    already been hard-killed — `run_xray`'s `finally` runs as part of
    `asyncio.wait_for` cancelling and awaiting the inner coroutine.
    """


@dataclass(frozen=True)
class TestResult:
    """The outcome of stage-testing one `ParsedConfig` (CONVENTIONS:
    `@dataclass(frozen=True)` for domain shapes).

    - `identity`: ties this result back to the `ParsedConfig`/proxy row it
      belongs to (ARCH §3 dedup key) — the scheduler (T11) persists by
      matching on this, not by object identity.
    - `latency_ms`: stage-a's local socks-proxy-ready time, `None` when
      `status == "dead"` (a dead result has no meaningful latency to sort
      by, mirroring `proxies.latency_ms` being nullable).
    - `resolved_ip`: the config's server hostname resolved to an IP by
      this module (NFR-9) — populated whenever DNS resolution succeeded,
      independent of final status, so a later geo call never re-resolves.
    """

    identity: str
    status: Literal["working", "dead"]
    latency_ms: int | None
    resolved_ip: str | None


async def test_configs(
    configs: Sequence[ParsedConfig],
    *,
    xray_bin: Path,
    test_workers: int,
    connect_timeout_s: float,
    probe_timeout_s: float,
    probe_url: str,
) -> list[TestResult]:
    """Stage-test a batch of configs, never running more than
    `test_workers` concurrently (NFR-7). Returns one `TestResult` per input
    config, same order not guaranteed to matter (matched by `identity`) —
    order of the returned list follows `configs` because `asyncio.gather`
    preserves argument order.
    """
    semaphore = asyncio.Semaphore(test_workers)

    async def _bounded(cfg: ParsedConfig) -> TestResult:
        async with semaphore:
            return await _test_one_config_safe(
                cfg,
                xray_bin=xray_bin,
                connect_timeout_s=connect_timeout_s,
                probe_timeout_s=probe_timeout_s,
                probe_url=probe_url,
            )

    return list(await asyncio.gather(*(_bounded(cfg) for cfg in configs)))


async def _test_one_config_safe(
    cfg: ParsedConfig,
    *,
    xray_bin: Path,
    connect_timeout_s: float,
    probe_timeout_s: float,
    probe_url: str,
) -> TestResult:
    """Run `_test_one_config` and convert every expected-and-unexpected
    failure into a `dead` `TestResult` instead of letting it escape — one
    failing config must never blow up the whole `asyncio.gather` batch and
    take its siblings down with it (ARCH §7: "one failing config never
    blocks the pool"). `asyncio.CancelledError` is a `BaseException`, not
    `Exception`, so it is deliberately NOT caught here — cooperative
    cancellation of the whole batch (e.g. app shutdown) still propagates.
    """
    total_timeout_s = connect_timeout_s + probe_timeout_s
    try:
        return await _test_one_config_with_deadline(
            cfg,
            xray_bin=xray_bin,
            connect_timeout_s=connect_timeout_s,
            probe_timeout_s=probe_timeout_s,
            probe_url=probe_url,
            total_timeout_s=total_timeout_s,
        )
    except TestTimeout:
        logger.warning(
            "engine.dead identity=%s reason=timeout budget_s=%.1f",
            cfg.identity,
            total_timeout_s,
        )
        return TestResult(identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=None)
    except XraySpawnError as exc:
        logger.info("engine.dead identity=%s reason=spawn_failed error=%s", cfg.identity, exc)
        return TestResult(identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=None)
    except Exception:
        # Never swallow silently (CONVENTIONS) — log at this boundary, but
        # still return a `dead` result so the batch keeps going.
        logger.exception("engine.dead identity=%s reason=unexpected", cfg.identity)
        return TestResult(identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=None)


async def _test_one_config_with_deadline(
    cfg: ParsedConfig,
    *,
    xray_bin: Path,
    connect_timeout_s: float,
    probe_timeout_s: float,
    probe_url: str,
    total_timeout_s: float,
) -> TestResult:
    """Wrap `_test_one_config` in the engine's own deadline (ARCH §7: guard
    the timeout/cancel path even beyond what `run_xray` already does
    internally). `asyncio.wait_for` cancels and *awaits* the inner
    coroutine before raising, so `run_xray`'s `finally` (hard-kill +
    port/tempfile cleanup) has always completed by the time `TestTimeout`
    is raised here.
    """
    try:
        return await asyncio.wait_for(
            _test_one_config(
                cfg,
                xray_bin=xray_bin,
                connect_timeout_s=connect_timeout_s,
                probe_timeout_s=probe_timeout_s,
                probe_url=probe_url,
            ),
            timeout=total_timeout_s,
        )
    except TimeoutError as exc:
        raise TestTimeout(
            f"identity={cfg.identity} exceeded {total_timeout_s:.1f}s test budget"
        ) from exc


async def _test_one_config(
    cfg: ParsedConfig,
    *,
    xray_bin: Path,
    connect_timeout_s: float,
    probe_timeout_s: float,
    probe_url: str,
) -> TestResult:
    """Stage-a then stage-b for one config. Raises `XraySpawnError` on a
    stage-a failure; a hang anywhere here is cancelled from the outside by
    `_test_one_config_with_deadline`'s `asyncio.wait_for`.
    """
    resolved_ip = await _resolve_ip(cfg.address)
    loop = asyncio.get_running_loop()
    stage_a_start = loop.time()
    async with run_xray(cfg, xray_bin, ready_timeout_s=connect_timeout_s) as runner:
        latency_ms = int((loop.time() - stage_a_start) * 1000)
        probe_ok = await _probe_via_socks(runner.port, probe_url, probe_timeout_s)

    if not probe_ok:
        logger.info("engine.dead identity=%s reason=probe_failed", cfg.identity)
        return TestResult(
            identity=cfg.identity, status="dead", latency_ms=None, resolved_ip=resolved_ip
        )

    logger.info("engine.working identity=%s latency_ms=%s", cfg.identity, latency_ms)
    return TestResult(
        identity=cfg.identity, status="working", latency_ms=latency_ms, resolved_ip=resolved_ip
    )


async def _resolve_ip(address: str) -> str | None:
    """Resolve `address` (a proxy server hostname or IP literal) to an IP
    once, here, so geo (NFR-9) never needs a second DNS lookup. Non-blocking
    (`loop.getaddrinfo` defers to the loop's executor, not a direct
    blocking syscall in this coroutine). A resolution failure is not fatal
    on its own — stage-b decides reachability — so this returns `None`
    rather than raising (simplest interpretation: DNS failure isn't
    automatically "unroutable", xray's own resolver may still succeed).
    """
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            address, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM
        )
    except OSError:
        return None
    if not infos:
        return None
    return str(infos[0][4][0])


async def _probe_via_socks(socks_port: int, probe_url: str, timeout_s: float) -> bool:
    """Stage-b: GET `probe_url` through the local socks5 proxy on
    `socks_port`. `True` on a 2xx response, `False` on anything else
    (non-2xx status, connect refused/timeout, TLS failure, ...) — all
    collapse to the same `dead` outcome (EC-7), the caller doesn't need to
    distinguish *why* stage-b failed.
    """
    proxy_url = f"socks5://127.0.0.1:{socks_port}"
    # trust_env=False: probe MUST go through the proxy under test only, never
    # an ambient HTTP(S)_PROXY / ALL_PROXY env (same isolation rule stage-c
    # relies on) — otherwise "working" would reflect the ambient proxy, not
    # the config being tested.
    try:
        async with httpx.AsyncClient(proxy=proxy_url, timeout=timeout_s, trust_env=False) as client:
            response = await client.get(probe_url)
        return 200 <= response.status_code < 300
    except httpx.HTTPError:
        return False


# --- stage-c: optional speed test (T24, FR-17) --------------------------


@dataclass(frozen=True)
class SpeedResult:
    """The outcome of stage-c speed-testing one already-`working` config
    (T24). `speed_kbps` is `None` on any stage-c failure (spawn, timeout,
    HTTP error) — that never demotes the config's `working` status, which
    was already decided by stage-a/b before this ever runs.
    """

    identity: str
    speed_kbps: int | None


async def speed_test_configs(
    configs: Sequence[ParsedConfig],
    *,
    xray_bin: Path,
    test_workers: int,
    connect_timeout_s: float,
    probe_timeout_s: float,
    speed_url: str,
) -> list[SpeedResult]:
    """Stage-c (FR-17, VR-7): speed-test a batch of configs (the caller has
    already narrowed this to the top-N lowest-latency `working` configs
    from a `test_configs` run). Bounded by `test_workers`, same as stage-a/
    b, so a large top-N never exceeds the configured concurrency (NFR-7).

    `speed_url` is a dedicated download target with a real payload body —
    NOT the latency `probe_url`, which is a 204-No-Content connectivity
    endpoint (empty body) that would always measure 0 kbps.
    """
    semaphore = asyncio.Semaphore(test_workers)

    async def _bounded(cfg: ParsedConfig) -> SpeedResult:
        async with semaphore:
            return await _speed_test_one_config_safe(
                cfg,
                xray_bin=xray_bin,
                connect_timeout_s=connect_timeout_s,
                probe_timeout_s=probe_timeout_s,
                speed_url=speed_url,
            )

    return list(await asyncio.gather(*(_bounded(cfg) for cfg in configs)))


async def _speed_test_one_config_safe(
    cfg: ParsedConfig,
    *,
    xray_bin: Path,
    connect_timeout_s: float,
    probe_timeout_s: float,
    speed_url: str,
) -> SpeedResult:
    """Run one config's stage-c under the same total-budget deadline
    stage-a/b uses, converting every expected-and-unexpected failure into
    `speed_kbps=None` (ARCH §7 "never swallow silently" — logged at this
    boundary, but a stage-c miss must never blow up the batch or the scan).
    """
    # Generous outer cap: the measurement time-boxes itself to
    # `probe_timeout_s` of streaming (see `_measure_speed_via_socks`); the
    # slack keeps this belt-and-suspenders wait_for from preempting a
    # download that is still legitimately streaming inside its own budget.
    total_timeout_s = connect_timeout_s + probe_timeout_s + 5.0
    try:
        async with run_xray(cfg, xray_bin, ready_timeout_s=connect_timeout_s) as runner:
            speed_kbps = await asyncio.wait_for(
                _measure_speed_via_socks(
                    runner.port,
                    speed_url,
                    connect_timeout_s=connect_timeout_s,
                    read_budget_s=probe_timeout_s,
                ),
                timeout=total_timeout_s,
            )
    except XraySpawnError as exc:
        logger.info(
            "engine.speed_test_failed identity=%s reason=spawn_failed error=%s", cfg.identity, exc
        )
        return SpeedResult(identity=cfg.identity, speed_kbps=None)
    except TimeoutError:
        logger.warning(
            "engine.speed_test_failed identity=%s reason=timeout budget_s=%.1f",
            cfg.identity,
            total_timeout_s,
        )
        return SpeedResult(identity=cfg.identity, speed_kbps=None)
    except httpx.HTTPError as exc:
        logger.info(
            "engine.speed_test_failed identity=%s reason=http_error error=%s", cfg.identity, exc
        )
        return SpeedResult(identity=cfg.identity, speed_kbps=None)
    except Exception:
        logger.exception("engine.speed_test_failed identity=%s reason=unexpected", cfg.identity)
        return SpeedResult(identity=cfg.identity, speed_kbps=None)
    return SpeedResult(identity=cfg.identity, speed_kbps=speed_kbps)


async def _measure_speed_via_socks(
    socks_port: int,
    speed_url: str,
    *,
    connect_timeout_s: float,
    read_budget_s: float,
) -> int:
    """Stream `speed_url` through the local socks5 proxy on `socks_port` for
    up to `read_budget_s`, and convert the bytes actually received in that
    window to kbps (kilobits/sec = bytes * 8 / 1000 / elapsed_seconds).

    Time-boxed on purpose: a slow proxy that can't finish the whole file in
    the budget still yields a real throughput number from the partial
    download, instead of a read-timeout that collapses to `speed_kbps=None`.
    So `speed_url` should point at a payload at least as large as the budget
    can pull on a fast link (the default is a 10 MB Cloudflare download) —
    an empty-body URL (e.g. the latency `probe_url`, 204 No Content) still
    yields 0 kbps.

    `trust_env=False`: test traffic MUST egress only through the proxy under
    test (the explicit socks5), never through any ambient HTTP(S)_PROXY /
    ALL_PROXY env (e.g. a TELEGRAM_PROXY set for Telethon). Raises
    `httpx.HTTPError` only when the connection itself fails (connect refused/
    timeout, TLS, non-2xx) — the caller maps that to `speed_kbps=None`.
    """
    proxy_url = f"socks5://127.0.0.1:{socks_port}"
    # Read timeout > our own deadline so the time-box (not httpx) ends a
    # healthy-but-slow stream; httpx's read timeout only fires if a chunk
    # genuinely stalls past the budget.
    timeout = httpx.Timeout(
        connect=connect_timeout_s,
        read=read_budget_s + 2.0,
        write=connect_timeout_s,
        pool=connect_timeout_s,
    )
    total_bytes = 0
    async with httpx.AsyncClient(proxy=proxy_url, timeout=timeout, trust_env=False) as client:
        start = time.monotonic()
        deadline = start + read_budget_s
        async with client.stream("GET", speed_url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                total_bytes += len(chunk)
                if time.monotonic() >= deadline:
                    break
        elapsed_s = max(time.monotonic() - start, 1e-6)
    return int((total_bytes * 8 / 1000) / elapsed_s)
