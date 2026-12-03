"""Stop lets Chrome exit on its own after ``Browser.close`` (#248).

Chrome writes cookies and session state while it shuts down, so a signal sent
straight after ``Browser.close`` loses them. ``stop`` now waits up to
``CLOSE_EXIT_WAIT`` seconds for the process to exit before the SIGTERM then
SIGKILL ladder, and runs the ladder at once when the close was never sent.

The browser here is a fake process on a fake clock, reached through the same
seams the stop path uses: the process scans, ``os.kill`` and the CDP client.
"""

from __future__ import annotations

import json
import os
import signal
import threading
from typing import TYPE_CHECKING, Any

import pytest
from idle_fixtures import owner_gone
from websockets.sync.server import ServerConnection, serve

from browser_tools import browser_close, lifecycle, task_lease
from browser_tools.core import cdp_client

if TYPE_CHECKING:
    from pathlib import Path

#: The module that holds the stop path.
STOP = lifecycle

PID = 2000000000
PORT = 19423
OWNER_PID = 2000000001


class FakeChrome:
    """One Chrome process: when it exits, and which signals end it."""

    def __init__(self, *, exits_after_close: float | None, ends_on: tuple[int, ...]) -> None:
        self.now = 0.0
        self.exit_at: float | None = None
        self.exits_after_close = exits_after_close
        self.ends_on = ends_on
        self.closes = 0
        self.close_sent_at: float | None = None
        self.signals: list[tuple[int, float]] = []

    @property
    def running(self) -> bool:
        return self.exit_at is None or self.now < self.exit_at

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def close(self) -> None:
        self.closes += 1
        self.close_sent_at = self.now
        if self.exits_after_close is not None and self.running:
            self.exit_at = self.now + self.exits_after_close

    def kill(self, pid: int, sig: int) -> None:
        if pid != PID:
            raise AssertionError(f"signal {sig} sent to unexpected pid {pid}")
        if not self.running:
            raise ProcessLookupError(pid)
        self.signals.append((sig, self.now))
        if sig in self.ends_on:
            self.exit_at = self.now + 0.2


def install(
    monkeypatch: pytest.MonkeyPatch,
    chrome: FakeChrome,
    *,
    cdp_reachable: bool = True,
    connect_seconds: float = 0.0,
    reply_seconds: float | None = 0.0,
) -> None:
    """Put the fake process behind every seam the stop path reads.

    Args:
        monkeypatch: Replaces the seams.
        chrome: The fake browser.
        cdp_reachable: Whether a CDP connection to the browser succeeds.
        connect_seconds: How long finding and opening the connection takes.
        reply_seconds: How long ``Browser.close`` waits for its answer; None
            means no answer comes, and the request times out after the bound.
    """

    def holders(user_data_dir: str) -> list[int]:
        return [PID] if chrome.running else []

    def state(pid: int) -> bool:
        return pid == PID and chrome.running

    monkeypatch.setattr(STOP, "find_user_data_dir_processes", holders)
    monkeypatch.setattr(STOP, "find_listeners_on_port", lambda port: holders(""))
    monkeypatch.setattr(STOP, "read_listener_pids", lambda port: holders(""))
    monkeypatch.setattr(STOP, "read_process_command", lambda pid: "chrome")
    monkeypatch.setattr(STOP, "pid_holds_user_data_dir", lambda pid, path, **kw: state(pid))
    monkeypatch.setattr(STOP, "find_chrome_debug_port", lambda pid: PORT)
    monkeypatch.setattr(STOP, "process_running_state", state)
    monkeypatch.setattr(STOP, "process_start_time", lambda pid: "original" if state(pid) else None)
    monkeypatch.setattr(os, "kill", chrome.kill)
    monkeypatch.setattr(STOP.time, "monotonic", chrome.monotonic)
    monkeypatch.setattr(STOP.time, "sleep", chrome.sleep)

    async def ws_url(**kwargs: Any) -> str:
        if not cdp_reachable:
            raise ConnectionError("browser endpoint unreachable")
        chrome.sleep(connect_seconds)
        return "ws://fake"

    class Client:
        def __init__(self, ws_url: str) -> None:
            pass

        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def send(self, method: str, **kwargs: Any) -> dict[str, Any]:
            assert method == "Browser.close"
            chrome.close()
            if reply_seconds is None:
                chrome.sleep(kwargs["timeout"])
                raise TimeoutError
            chrome.sleep(reply_seconds)
            return {}

    monkeypatch.setattr(cdp_client, "get_ws_url_async", ws_url)
    monkeypatch.setattr(cdp_client, "CDPClient", Client)


def seed(tmp_path: Path, lease: dict[str, Any] | None = None) -> str:
    """Register one Chrome instance on a named profile.

    Args:
        tmp_path: The test's temporary directory.
        lease: The lease to record, if any.

    Returns:
        The registry path.
    """
    profile = tmp_path / "profile"
    profile.mkdir()
    entry: dict[str, Any] = {
        "port": PORT,
        "pid": PID,
        "pid_start": "original",
        "browser_version": "Chrome/1",
        "user_data_dir": str(profile),
        "launched": "2026-01-01",
        "engine": "chrome",
        "profile": "named",
    }
    if lease is not None:
        entry["lease"] = lease
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"owned-01": entry}))
    return str(registry)


def test_a_browser_that_exits_after_the_close_gets_no_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=3.0, ends_on=(signal.SIGTERM, signal.SIGKILL))
    install(monkeypatch, chrome)

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert chrome.closes == 1
    assert chrome.signals == []
    assert lifecycle.read_instances(registry) == []


def test_a_browser_that_ignores_the_close_is_terminated_after_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=(signal.SIGTERM,))
    install(monkeypatch, chrome)

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert [sig for sig, _ in chrome.signals] == [signal.SIGTERM]
    assert chrome.close_sent_at is not None
    assert chrome.signals[0][1] - chrome.close_sent_at >= STOP.CLOSE_EXIT_WAIT == 15.0


def test_a_slow_connection_takes_nothing_from_the_exit_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit wait runs from the written request, not from the connection.

    Connecting takes 8 s and the browser exits 10 s after the request: a
    deadline started before connecting would signal it at 7 s.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Installs the fake browser.
    """
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=10.0, ends_on=(signal.SIGTERM, signal.SIGKILL))
    install(monkeypatch, chrome, connect_seconds=8.0)

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert chrome.signals == []


def test_an_unanswered_close_counts_its_reply_wait_toward_the_exit_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first signal comes one exit wait after the request, not after the reply bound.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Installs the fake browser.
    """
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=(signal.SIGTERM,))
    install(monkeypatch, chrome, reply_seconds=None)

    STOP.stop("owned-01", registry_path=registry)

    assert chrome.close_sent_at is not None
    waited = chrome.signals[0][1] - chrome.close_sent_at
    assert STOP.CLOSE_EXIT_WAIT <= waited < STOP.CLOSE_EXIT_WAIT + 1.0


def test_a_browser_that_ignores_sigterm_is_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=(signal.SIGKILL,))
    install(monkeypatch, chrome)

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert [sig for sig, _ in chrome.signals] == [signal.SIGTERM, signal.SIGKILL]
    assert lifecycle.read_instances(registry) == []


def test_a_browser_that_survives_every_signal_is_reported_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=())
    install(monkeypatch, chrome)

    with pytest.raises(lifecycle.LifecycleError, match="Browser exit unknown for owned-01"):
        STOP.stop("owned-01", registry_path=registry)

    assert [sig for sig, _ in chrome.signals] == [signal.SIGTERM, signal.SIGKILL]
    assert [inst.name for inst in lifecycle.read_instances(registry)] == ["owned-01"]


@pytest.mark.parametrize(
    ("cdp_reachable", "port_is_ours"),
    [(False, True), (True, False)],
    ids=["cdp-unreachable", "port-not-ours"],
)
def test_without_a_sent_close_the_ladder_starts_at_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cdp_reachable: bool,
    port_is_ours: bool,
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=0.1, ends_on=(signal.SIGTERM,))
    install(monkeypatch, chrome, cdp_reachable=cdp_reachable)
    if not port_is_ours:
        # Another process, not holding the profile, listens on the port.
        monkeypatch.setattr(STOP, "find_listeners_on_port", lambda port: [PID + 7])

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert chrome.closes == 0
    assert chrome.signals == [(signal.SIGTERM, 0.0)]


@pytest.mark.parametrize("reason", ["idle", "owner"])
def test_the_keepers_closes_wait_for_the_browser_to_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    registry = seed(
        tmp_path,
        lease={
            "state": "auto",
            "generation": "g1",
            "owner": {"pid": OWNER_PID, "start": "owner"} if reason == "owner" else None,
            "keeper": None,
            "mode": "headless",
            "idle_timeout": 60 if reason == "idle" else 3600,
            "last_activity": 0.0 if reason == "idle" else 4102444800.0,
            "operations": [],
        },
    )
    chrome = FakeChrome(exits_after_close=3.0, ends_on=(signal.SIGTERM, signal.SIGKILL))
    install(monkeypatch, chrome)
    monkeypatch.setattr(task_lease, "_browser_is_gone", lambda *args: False)
    if reason == "owner":
        owner_gone(monkeypatch, OWNER_PID)

    assert task_lease.watch_once("owned-01", "g1", registry) is False

    assert chrome.closes == 1
    assert chrome.signals == []
    assert lifecycle.read_instances(registry) == []


def test_a_close_request_nobody_answers_is_bounded_and_counts_as_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A browser that takes ``Browser.close`` but never answers cannot hold a stop.

    The peer is a real WebSocket that reads every message and answers none,
    and the client is the vendored one, so the bound under test is the real
    ``send`` timeout. The write went through, so the request counts as sent
    and the stop still gives the browser its exit wait before any signal.

    Args:
        monkeypatch: Points the browser URL at the mute peer and shortens the bound.
    """

    def mute(connection: ServerConnection) -> None:
        for _ in connection:
            pass

    with serve(mute, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.socket.getsockname()[1]

        async def ws_url(**_: Any) -> str:
            return f"ws://127.0.0.1:{port}"

        monkeypatch.setattr(cdp_client, "get_ws_url_async", ws_url)
        monkeypatch.setattr(browser_close, "CLOSE_REQUEST_TIMEOUT", 0.5, raising=False)
        answers: list[float | None] = []
        closing = threading.Thread(
            target=lambda: answers.append(browser_close.try_cdp_browser_close(port)),
            daemon=True,
        )
        closing.start()
        closing.join(timeout=10)
        server.shutdown()

    assert not closing.is_alive(), "Browser.close waited on a mute browser without a bound"
    assert len(answers) == 1 and answers[0] is not None


def test_a_browser_that_closes_the_socket_after_the_request_counts_as_closing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A socket that closes after ``Browser.close`` was written is Chrome closing.

    Chrome may drop the DevTools connection before it answers a close it is
    carrying out. That counts as sent, so the stop waits for the exit instead
    of signalling a browser that is saving its cookies.

    Args:
        monkeypatch: Points the browser URL at the peer.
    """

    def close_on_request(connection: ServerConnection) -> None:
        connection.recv()
        connection.close()

    with serve(close_on_request, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.socket.getsockname()[1]

        async def ws_url(**_: Any) -> str:
            return f"ws://127.0.0.1:{port}"

        monkeypatch.setattr(cdp_client, "get_ws_url_async", ws_url)
        sent = browser_close.try_cdp_browser_close(port)
        server.shutdown()

    assert sent is not None
