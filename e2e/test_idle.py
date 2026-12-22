"""E2E coverage for idle processes: no periodic wakeups, and nothing missed while asleep."""

from __future__ import annotations

import os
import re
import signal
import socket
import sys
import time

import pytest
from helpers import R2HProcess, build_config, find_free_port, http_get, write_temp_file

pytestmark = pytest.mark.slow

M3U = b"#EXTM3U\n#EXTINF:-1,Idle\nrtp://239.0.0.1:1234\n"


def _supervisor_pid(r2h: R2HProcess) -> int:
    assert r2h.process is not None
    return r2h.process.pid


def _worker_pids(r2h: R2HProcess) -> list[int]:
    return [int(pid) for pid in re.findall(r"Spawned worker \d+ with pid (\d+)", r2h.read_log())]


def _wait_log_count(r2h: R2HProcess, text: str, count: int, timeout: float) -> float:
    """Wait for `count` occurrences without touching the listener, which would wake the worker."""
    start = time.monotonic()
    while time.monotonic() < start + timeout:
        if r2h.read_log().count(text) >= count:
            return time.monotonic() - start
        time.sleep(0.02)
    raise AssertionError(f"Expected {count}x {text!r} within {timeout}s; log: {r2h.read_log()}")


def _switches(pid: int) -> int:
    with open(f"/proc/{pid}/status") as status:
        return sum(int(line.split()[1]) for line in status if "ctxt_switches" in line)


def _wakeups(pids: list[int], seconds: float) -> list[int]:
    before = [_switches(pid) for pid in pids]
    time.sleep(seconds)
    return [_switches(pid) - count for pid, count in zip(pids, before, strict=True)]


@pytest.fixture
def idle_r2h(r2h_binary):
    """One worker with an external playlist, already past its initial load."""
    playlist = write_temp_file(M3U, suffix=".m3u")
    port = find_free_port()
    config = build_config(port, global_lines=["workers = 1", f"external-m3u = file://{playlist}"])
    r2h = R2HProcess(r2h_binary, port, config_content=config)
    try:
        r2h.start()
        _wait_log_count(r2h, "Initial external M3U load", 1, 5)
        time.sleep(0.5)
        yield r2h
    finally:
        r2h.stop()
        os.unlink(playlist)


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
class TestWakeups:
    def test_idle_processes_do_not_wake_periodically(self, idle_r2h):
        pids = [_supervisor_pid(idle_r2h), *_worker_pids(idle_r2h)]
        assert len(pids) == 2
        # A 100 ms tick would add 30 to each process.
        assert max(_wakeups(pids, 3)) <= 2

    def test_worker_ticks_only_while_connected(self, idle_r2h):
        worker = _worker_pids(idle_r2h)
        with socket.create_connection(("127.0.0.1", idle_r2h.port), timeout=3):
            time.sleep(0.3)
            # Nominally 20; leave room for a loaded machine.
            assert _wakeups(worker, 2)[0] >= 8
        time.sleep(0.5)
        assert _wakeups(worker, 2)[0] <= 2


class TestNothingMissedWhileIdle:
    def test_request_after_idle(self, idle_r2h):
        time.sleep(1)
        status, _, body = http_get("127.0.0.1", idle_r2h.port, "/playlist.m3u")
        assert status == 200
        assert b"Idle" in body

    def test_sighup_reload(self, idle_r2h):
        for expected in range(2, 5):
            os.kill(_supervisor_pid(idle_r2h), signal.SIGHUP)
            _wait_log_count(idle_r2h, "Initial external M3U load", expected, 2)
            time.sleep(0.3)

    def test_sighup_burst_applies_last_request(self, idle_r2h):
        worker = _worker_pids(idle_r2h)[0]
        before = idle_r2h.read_log().count("Initial external M3U load")
        for _ in range(200):
            os.kill(worker, signal.SIGHUP)
        time.sleep(0.5)
        os.kill(worker, signal.SIGHUP)
        settled = idle_r2h.read_log().count("Initial external M3U load")
        assert settled > before
        _wait_log_count(idle_r2h, "Initial external M3U load", settled + 1, 2)

    def test_crashed_worker_is_restarted(self, idle_r2h):
        os.kill(_worker_pids(idle_r2h)[0], signal.SIGKILL)
        assert _wait_log_count(idle_r2h, "Spawned worker 0", 2, 2) < 1

    def test_rate_limited_worker_is_restarted_later(self, idle_r2h):
        for restarts in range(1, 5):
            os.kill(_worker_pids(idle_r2h)[-1], signal.SIGKILL)
            if restarts < 4:
                _wait_log_count(idle_r2h, "Spawned worker 0", restarts + 1, 2)
        _wait_log_count(idle_r2h, "restart rate limited", 1, 2)
        _wait_log_count(idle_r2h, "Rate limit expired", 1, 8)
        _wait_log_count(idle_r2h, "Spawned worker 0", 5, 2)

    @pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
    def test_stops_promptly(self, idle_r2h, signum):
        assert idle_r2h.process is not None
        start = time.monotonic()
        os.kill(idle_r2h.process.pid, signum)
        assert idle_r2h.process.wait(timeout=5) == 0
        assert time.monotonic() - start < 1

    def test_periodic_playlist_refresh(self, r2h_binary):
        playlist = write_temp_file(M3U, suffix=".m3u")
        port = find_free_port()
        config = build_config(
            port,
            global_lines=["workers = 1", f"external-m3u = file://{playlist}", "external-m3u-update-interval = 2"],
        )
        r2h = R2HProcess(r2h_binary, port, config_content=config)
        try:
            r2h.start()
            _wait_log_count(r2h, "Initial external M3U load", 1, 5)
            elapsed = _wait_log_count(r2h, "External M3U update interval reached", 3, 10)
            assert 5 <= elapsed <= 7.5
        finally:
            r2h.stop()
            os.unlink(playlist)

    def test_failed_playlist_fetch_is_retried(self, r2h_binary):
        port = find_free_port()
        config = build_config(
            port, global_lines=["workers = 1", f"external-m3u = http://127.0.0.1:{find_free_port()}/missing.m3u"]
        )
        r2h = R2HProcess(r2h_binary, port, config_content=config)
        try:
            r2h.start()
            # Retries follow after 2 s and then 4 s, long before the 7200 s refresh.
            elapsed = _wait_log_count(r2h, "M3U retry scheduled", 2, 12)
            assert elapsed >= 4
        finally:
            r2h.stop()
