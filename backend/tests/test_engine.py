"""Tests for `app.testing.engine` (T10).

CONVENTIONS: "the engine gets thin tests with the subprocess faked at the
seam." Every test here fakes `engine.run_xray` (the `testing/xray.py`
seam) and `engine._probe_via_socks` (the stage-b HTTP-through-proxy seam)
so no real xray binary and no real network call is ever involved — the
engine's OWN logic (staging, timeout, hard-kill, slot release, bounded
concurrency) is what's under test, fully headless.

Deferred to DEMO GATE 1 (T14): a genuinely reachable proxy returning
`working` over real xray + real traffic, which needs a real config from a
real channel. That real known-good end-to-end is out of scope here.

`ParsedConfig`s are built directly (not via `parser.extract`) using
dotted-quad IP addresses as the server address, so the engine's own DNS
resolution step (`_resolve_ip`) resolves instantly and locally — no real
DNS query — without needing to fake that seam too.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from app.parser.models import ParsedConfig
from app.testing import engine

_XRAY_BIN = Path("/fake/xray-bin")


def _make_config(identity: str, address: str = "203.0.113.10") -> ParsedConfig:
    """A minimal, valid `ParsedConfig` for engine tests. Protocol/transport
    details don't matter here — `render_xray_config`/real xray are never
    invoked, `run_xray` itself is faked.
    """
    return ParsedConfig(
        protocol="vless",
        address=address,
        port=443,
        remark=None,
        auth="b831381d-6324-4d53-ad4f-8cda48b30811",
        transport="tcp",
        security="none",
        raw_uri=f"vless://uuid@{address}:443",
        identity=identity,
    )


class _FakeRunner:
    """Stand-in for `XrayRunner` — just enough surface (`.port`) for
    `engine._test_one_config` to use, plus a `.stopped` flag the tests
    inspect to prove hard-kill/cleanup ran.
    """

    def __init__(self, port: int) -> None:
        self.port = port
        self.stopped = False


def _build_fake_run_xray(
    runners: list[_FakeRunner],
) -> Callable[..., AsyncIterator[_FakeRunner]]:
    """A fake `run_xray`: starts instantly (no real subprocess), always
    releases (`stopped = True`) in a `finally` on exit — normal, exception,
    or cancellation — mirroring the real `run_xray`'s guarantee (ARCH §7)
    that T10 builds on and must not weaken.
    """

    @asynccontextmanager
    async def fake_run_xray(
        cfg: ParsedConfig, xray_bin: Path, *, ready_timeout_s: float
    ) -> AsyncIterator[_FakeRunner]:
        runner = _FakeRunner(port=1)
        runners.append(runner)
        try:
            yield runner
        finally:
            runner.stopped = True

    return fake_run_xray


def _build_fake_probe(
    *,
    ok: bool = True,
    hang: bool = False,
    delay_s: float = 0.0,
    in_flight: list[int] | None = None,
    max_in_flight: list[int] | None = None,
) -> Callable[[int, str, float], Awaitable[bool]]:
    """A fake stage-b probe. `hang=True` never returns (until cancelled) —
    used to drive the timeout/hard-kill test. `in_flight`/`max_in_flight`
    (shared single-element lists, used as mutable ints) let a test observe
    how many probes were concurrently in-flight, to verify the
    `Semaphore(N)` bound.
    """

    async def fake_probe(port: int, probe_url: str, timeout_s: float) -> bool:
        if in_flight is not None and max_in_flight is not None:
            in_flight[0] += 1
            max_in_flight[0] = max(max_in_flight[0], in_flight[0])
        try:
            if hang:
                await asyncio.Event().wait()  # never set: hangs until cancelled
            elif delay_s:
                await asyncio.sleep(delay_s)
            return ok
        finally:
            if in_flight is not None:
                in_flight[0] -= 1

    return fake_probe


# --- working ---------------------------------------------------------


async def test_working_status_on_known_good_config(monkeypatch: pytest.MonkeyPatch) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))
    monkeypatch.setattr(engine, "_probe_via_socks", _build_fake_probe(ok=True))
    cfg = _make_config("id-good", address="203.0.113.10")

    results = await engine.test_configs(
        [cfg],
        xray_bin=_XRAY_BIN,
        test_workers=5,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        probe_url="http://probe.invalid/generate_204",
    )

    assert len(results) == 1
    result = results[0]
    assert result.identity == "id-good"
    assert result.status == "working"
    assert isinstance(result.latency_ms, int)
    assert result.latency_ms is not None and result.latency_ms >= 0
    assert result.resolved_ip == "203.0.113.10"
    assert runners[0].stopped is True  # xray subprocess released, not leaked


# --- dead: unroutable (stage-b fail) ----------------------------------


async def test_dead_status_on_unroutable_host_stage_b_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))
    # Stage-a (local socks proxy) comes up fine; stage-b (probe through it
    # to the actual unroutable target) fails -- this is what EC-7 means by
    # "connects locally, won't actually route".
    monkeypatch.setattr(engine, "_probe_via_socks", _build_fake_probe(ok=False))
    cfg = _make_config("id-unroutable", address="203.0.113.20")

    results = await engine.test_configs(
        [cfg],
        xray_bin=_XRAY_BIN,
        test_workers=5,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        probe_url="http://probe.invalid/generate_204",
    )

    result = results[0]
    assert result.status == "dead"
    assert result.latency_ms is None
    # The engine's own DNS resolution still ran and is recorded even
    # though the config tested dead -- geo (NFR-9) can use it regardless
    # of status.
    assert result.resolved_ip == "203.0.113.20"
    assert runners[0].stopped is True


# --- hang -> hard-kill -> dead, slot released, siblings still complete --


async def test_hang_is_hard_killed_and_other_configs_still_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runners: list[_FakeRunner] = []

    hang_probe = _build_fake_probe(hang=True)
    fast_probe = _build_fake_probe(ok=True, delay_s=0.01)

    hang_cfg = _make_config("id-hang", address="203.0.113.30")
    fast_cfgs = [_make_config(f"id-fast-{i}", address="203.0.113.40") for i in range(4)]

    # `_probe_via_socks` doesn't receive the ParsedConfig/identity, so
    # dispatch is done at the `run_xray` seam instead: tag the runner with
    # which config it belongs to, and have the probe fake read that tag.
    tagged_runners: dict[int, str] = {}

    @asynccontextmanager
    async def fake_run_xray_tagging(
        cfg: ParsedConfig, xray_bin: Path, *, ready_timeout_s: float
    ) -> AsyncIterator[_FakeRunner]:
        runner = _FakeRunner(port=len(runners) + 1)
        runners.append(runner)
        tagged_runners[runner.port] = cfg.identity
        try:
            yield runner
        finally:
            runner.stopped = True

    async def probe_dispatch(port: int, probe_url: str, timeout_s: float) -> bool:
        identity = tagged_runners[port]
        if identity == "id-hang":
            return await hang_probe(port, probe_url, timeout_s)
        return await fast_probe(port, probe_url, timeout_s)

    monkeypatch.setattr(engine, "run_xray", fake_run_xray_tagging)
    monkeypatch.setattr(engine, "_probe_via_socks", probe_dispatch)

    connect_timeout_s = 0.1
    probe_timeout_s = 0.1  # total per-config budget = 0.2s

    start = time.monotonic()
    results = await engine.test_configs(
        [hang_cfg, *fast_cfgs],
        xray_bin=_XRAY_BIN,
        test_workers=3,  # < 5 configs, so the pool is genuinely bounded
        connect_timeout_s=connect_timeout_s,
        probe_timeout_s=probe_timeout_s,
        probe_url="http://probe.invalid/generate_204",
    )
    elapsed = time.monotonic() - start

    by_identity = {r.identity: r for r in results}

    # The hung config is hard-killed at its timeout and reported dead.
    assert by_identity["id-hang"].status == "dead"
    assert by_identity["id-hang"].latency_ms is None

    # The subprocess for the hung config was released (hard-killed), not
    # left running -- this is the slot-release/no-orphan guarantee.
    hang_runner = next(r for r in runners if tagged_runners[r.port] == "id-hang")
    assert hang_runner.stopped is True

    # Every OTHER concurrent config still completed successfully --
    # proof the semaphore slot held by the hung config was released and
    # did not starve the rest of the pool.
    for i in range(4):
        fast_result = by_identity[f"id-fast-{i}"]
        assert fast_result.status == "working"
        assert isinstance(fast_result.latency_ms, int)

    # Total wall time stays bounded by ~ a couple of the per-config
    # timeout budgets, not e.g. 5 configs run serially or the hang
    # blocking forever -- with test_workers=3, batch 1 (hang + 2 fast)
    # bounds on the 0.2s timeout, batch 2 (2 remaining fast) is fast.
    # Generous bound to keep this non-flaky under CI/test scheduling
    # jitter while still ruling out "the hang blocked everything".
    assert elapsed < (connect_timeout_s + probe_timeout_s) * 4


# --- bounded concurrency ------------------------------------------------


async def test_bounded_concurrency_never_exceeds_test_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))

    in_flight = [0]
    max_in_flight = [0]
    monkeypatch.setattr(
        engine,
        "_probe_via_socks",
        _build_fake_probe(ok=True, delay_s=0.05, in_flight=in_flight, max_in_flight=max_in_flight),
    )

    test_workers = 3
    configs = [_make_config(f"id-{i}", address="203.0.113.50") for i in range(10)]

    results = await engine.test_configs(
        configs,
        xray_bin=_XRAY_BIN,
        test_workers=test_workers,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        probe_url="http://probe.invalid/generate_204",
    )

    assert len(results) == 10
    assert all(r.status == "working" for r in results)
    # The pool saturates to exactly the configured bound (10 configs over
    # a 3-slot pool with overlapping delays) and never exceeds it.
    assert max_in_flight[0] == test_workers
    # Every slot was released by the end -- none left held open.
    assert in_flight[0] == 0


# --- TestResult shape -----------------------------------------------


def test_test_result_is_frozen_dataclass() -> None:
    result = engine.TestResult(identity="x", status="working", latency_ms=1, resolved_ip="1.2.3.4")

    with pytest.raises(AttributeError):
        result.status = "dead"  # type: ignore[misc]


# --- stage-c: speed_test_configs (T24, FR-17) --------------------------


def _build_fake_measure_speed(
    *,
    kbps: int = 1000,
    raise_error: Exception | None = None,
    hang: bool = False,
) -> Callable[..., Awaitable[int]]:
    """A fake `_measure_speed_via_socks` — mirrors `_build_fake_probe`'s
    shape but for stage-c: returns a fixed kbps, raises a given exception,
    or hangs (for the timeout test).
    """

    async def fake_measure(
        port: int, speed_url: str, *, connect_timeout_s: float, read_budget_s: float
    ) -> int:
        if hang:
            await asyncio.Event().wait()  # never set: hangs until cancelled/timed out
        if raise_error is not None:
            raise raise_error
        return kbps

    return fake_measure


async def test_speed_test_returns_kbps_for_successful_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))
    monkeypatch.setattr(engine, "_measure_speed_via_socks", _build_fake_measure_speed(kbps=2048))
    cfg = _make_config("id-fast", address="203.0.113.60")

    results = await engine.speed_test_configs(
        [cfg],
        xray_bin=_XRAY_BIN,
        test_workers=5,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        speed_url="http://probe.invalid/speed",
    )

    assert results == [engine.SpeedResult(identity="id-fast", speed_kbps=2048)]
    assert runners[0].stopped is True  # xray subprocess released, not leaked


async def test_speed_test_returns_none_on_spawn_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def failing_run_xray(
        cfg: ParsedConfig, xray_bin: Path, *, ready_timeout_s: float
    ) -> AsyncIterator[_FakeRunner]:
        raise engine.XraySpawnError("boom")
        yield  # pragma: no cover - unreachable, satisfies the generator shape

    monkeypatch.setattr(engine, "run_xray", failing_run_xray)
    cfg = _make_config("id-spawn-fail", address="203.0.113.61")

    results = await engine.speed_test_configs(
        [cfg],
        xray_bin=_XRAY_BIN,
        test_workers=5,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        speed_url="http://probe.invalid/speed",
    )

    assert results == [engine.SpeedResult(identity="id-spawn-fail", speed_kbps=None)]


async def test_speed_test_returns_none_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))
    monkeypatch.setattr(engine, "_measure_speed_via_socks", _build_fake_measure_speed(hang=True))
    cfg = _make_config("id-hang", address="203.0.113.62")

    results = await engine.speed_test_configs(
        [cfg],
        xray_bin=_XRAY_BIN,
        test_workers=5,
        connect_timeout_s=0.05,
        probe_timeout_s=0.05,
        speed_url="http://probe.invalid/speed",
    )

    assert results == [engine.SpeedResult(identity="id-hang", speed_kbps=None)]
    assert runners[0].stopped is True


async def test_speed_test_returns_none_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))
    monkeypatch.setattr(
        engine,
        "_measure_speed_via_socks",
        _build_fake_measure_speed(raise_error=httpx.HTTPError("connection refused")),
    )
    cfg = _make_config("id-http-fail", address="203.0.113.63")

    results = await engine.speed_test_configs(
        [cfg],
        xray_bin=_XRAY_BIN,
        test_workers=5,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        speed_url="http://probe.invalid/speed",
    )

    assert results == [engine.SpeedResult(identity="id-http-fail", speed_kbps=None)]


async def test_speed_test_bounded_concurrency_never_exceeds_test_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runners: list[_FakeRunner] = []
    monkeypatch.setattr(engine, "run_xray", _build_fake_run_xray(runners))

    in_flight = [0]
    max_in_flight = [0]

    async def fake_measure(
        port: int, speed_url: str, *, connect_timeout_s: float, read_budget_s: float
    ) -> int:
        in_flight[0] += 1
        max_in_flight[0] = max(max_in_flight[0], in_flight[0])
        try:
            await asyncio.sleep(0.02)
            return 500
        finally:
            in_flight[0] -= 1

    monkeypatch.setattr(engine, "_measure_speed_via_socks", fake_measure)

    test_workers = 2
    configs = [_make_config(f"id-{i}", address="203.0.113.70") for i in range(6)]

    results = await engine.speed_test_configs(
        configs,
        xray_bin=_XRAY_BIN,
        test_workers=test_workers,
        connect_timeout_s=2.0,
        probe_timeout_s=2.0,
        speed_url="http://probe.invalid/speed",
    )

    assert len(results) == 6
    assert all(r.speed_kbps == 500 for r in results)
    assert max_in_flight[0] == test_workers
    assert in_flight[0] == 0


def _build_fake_httpx_client(chunks: list[bytes]) -> type:
    """A stand-in for `httpx.AsyncClient` whose `.stream(...)` yields a
    response streaming `chunks` — lets us drive `_measure_speed_via_socks`'s
    time-boxed kbps math without a real socks proxy or network.
    """

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        async def aiter_bytes(self) -> AsyncIterator[bytes]:
            for chunk in chunks:
                yield chunk

    class _Stream:
        async def __aenter__(self) -> _Resp:
            return _Resp()

        async def __aexit__(self, *args: object) -> bool:
            return False

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        def stream(self, method: str, url: str) -> _Stream:
            return _Stream()

    return _FakeClient


async def test_measure_speed_is_zero_for_empty_body_and_positive_for_a_real_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression: the speed test used to download the latency `probe_url`
    # (https://www.gstatic.com/generate_204 — 204 No Content, empty body),
    # so every working proxy measured 0 kbps. kbps must be driven by the
    # streamed body size: an empty body → 0, a real payload → > 0.
    monkeypatch.setattr(engine.httpx, "AsyncClient", _build_fake_httpx_client([]))
    empty = await engine._measure_speed_via_socks(
        1080, "http://speed.invalid/empty", connect_timeout_s=5.0, read_budget_s=5.0
    )
    assert empty == 0

    monkeypatch.setattr(engine.httpx, "AsyncClient", _build_fake_httpx_client([b"x" * 1_000_000]))
    sized = await engine._measure_speed_via_socks(
        1080, "http://speed.invalid/10mb", connect_timeout_s=5.0, read_budget_s=5.0
    )
    assert sized > 0


def test_speed_result_is_frozen_dataclass() -> None:
    result = engine.SpeedResult(identity="x", speed_kbps=100)

    with pytest.raises(AttributeError):
        result.speed_kbps = 200  # type: ignore[misc]
