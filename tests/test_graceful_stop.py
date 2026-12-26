"""Stop lets Chrome exit on its own after ``Browser.close`` (#248).

Chrome writes cookies and session state while it shuts down, so a signal sent
straight after ``Browser.close`` loses them. ``stop`` now waits up to
``stop_budget.CLOSE_EXIT_WAIT`` seconds for the process to exit before the SIGTERM then
SIGKILL ladder, and runs the ladder at once when the close was never sent.

The browser here is a fake process on a fake clock, reached through the same
seams the stop path uses: the process scans, ``os.kill`` and the CDP client.
"""

from __future__ import annotations

import inspect
import json
import os
import signal
import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
from idle_fixtures import owner_gone
from websockets.sync.server import ServerConnection, serve

from browser_tools import browser_close, lifecycle, process_utils, stop_budget, task_lease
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
    profile: Path,
    *,
    cdp_reachable: bool = True,
    connect_seconds: float = 0.0,
    reply_seconds: float | None = 0.0,
) -> None:
    """Put the fake process behind every seam the stop path reads.

    Args:
        monkeypatch: Replaces the seams.
        chrome: The fake browser.
        profile: Its user-data directory.
        cdp_reachable: Whether a CDP connection to the browser succeeds.
        connect_seconds: How long finding the browser's WebSocket takes, and
            again how long its handshake takes: each is a step a stop that
            stamped the request too early would count against the exit wait.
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
    command = f"chrome --user-data-dir={profile} --remote-debugging-port={PORT}"
    monkeypatch.setattr(
        process_utils, "read_process_command", lambda pid, **kw: command if state(pid) else None
    )
    monkeypatch.setattr(STOP, "read_process_command", process_utils.read_process_command)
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
            chrome.sleep(connect_seconds)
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
    install(monkeypatch, chrome, tmp_path / "profile")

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
    install(monkeypatch, chrome, tmp_path / "profile")

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert [sig for sig, _ in chrome.signals] == [signal.SIGTERM]
    assert chrome.close_sent_at is not None
    assert chrome.signals[0][1] - chrome.close_sent_at >= stop_budget.CLOSE_EXIT_WAIT == 15.0


def test_a_slow_connection_takes_nothing_from_the_exit_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit wait runs from the written request, not from the connection.

    Finding the WebSocket and its handshake take 1.4 s each, inside the
    connect bound together, and the browser exits 14.5 s after the request.
    A deadline started before the lookup would signal it at 12.2 s, and one
    started before the handshake at 13.6 s.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Installs the fake browser.
    """
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=14.5, ends_on=(signal.SIGTERM, signal.SIGKILL))
    install(monkeypatch, chrome, tmp_path / "profile", connect_seconds=1.4)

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
    install(monkeypatch, chrome, tmp_path / "profile", reply_seconds=None)

    STOP.stop("owned-01", registry_path=registry)

    assert chrome.close_sent_at is not None
    waited = chrome.signals[0][1] - chrome.close_sent_at
    assert stop_budget.CLOSE_EXIT_WAIT <= waited < stop_budget.CLOSE_EXIT_WAIT + 1.0


def test_a_browser_that_ignores_sigterm_is_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=(signal.SIGKILL,))
    install(monkeypatch, chrome, tmp_path / "profile")

    outcome = STOP.stop("owned-01", registry_path=registry)

    assert outcome.startswith("Stopped owned-01")
    assert [sig for sig, _ in chrome.signals] == [signal.SIGTERM, signal.SIGKILL]
    assert lifecycle.read_instances(registry) == []


def test_a_browser_that_survives_every_signal_is_reported_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=())
    install(monkeypatch, chrome, tmp_path / "profile")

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
    install(monkeypatch, chrome, tmp_path / "profile", cdp_reachable=cdp_reachable)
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
    install(monkeypatch, chrome, tmp_path / "profile")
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


def mute_listener() -> int:
    """Accept loopback connections and never answer them.

    Returns:
        The port it listens on.
    """
    server = socket.create_server(("127.0.0.1", 0))
    held: list[socket.socket] = []

    def accept() -> None:
        with server:
            while True:
                held.append(server.accept()[0])

    threading.Thread(target=accept, daemon=True).start()
    return server.getsockname()[1]


def test_a_handshake_nobody_answers_is_bounded_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A browser that takes the TCP connection but never answers the upgrade (#276).

    The WebSocket library waits 10 seconds for a handshake by default, all of
    it under the registry lock. The connect bound ends it, and no close was
    written, so the stop goes straight to the signals.

    Args:
        monkeypatch: Points the browser URL at the mute peer and shortens the bound.
    """
    port = mute_listener()

    async def ws_url(**_: Any) -> str:
        return f"ws://127.0.0.1:{port}"

    monkeypatch.setattr(cdp_client, "get_ws_url_async", ws_url)
    monkeypatch.setattr(browser_close, "CONNECT_TIMEOUT", 0.5)
    started = time.monotonic()
    sent = browser_close.try_cdp_browser_close(port)
    assert sent is None
    assert time.monotonic() - started < 2.0


def test_a_lookup_nobody_answers_is_bounded_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding the WebSocket URL counts toward the same connect bound (#276).

    The lookup runs on a worker thread that cannot be cancelled. The stop
    returns at the bound and leaves that thread to finish on its own.

    Args:
        monkeypatch: Slows the URL lookup and shortens the bound.
    """

    def slow_lookup(**_: Any) -> str:
        time.sleep(3.0)
        return "ws://127.0.0.1:1"

    monkeypatch.setattr(cdp_client, "get_ws_url", slow_lookup)
    monkeypatch.setattr(browser_close, "CONNECT_TIMEOUT", 0.5)
    started = time.monotonic()
    sent = browser_close.try_cdp_browser_close(PORT)
    assert sent is None
    assert time.monotonic() - started < 2.0


#: Seconds of the registry lock's waiter timeout left over after the longest
#: stop: the process scans and identity reads the stop also makes under the
#: lock are bounded but not counted above.
LOCK_MARGIN = 10.0

#: The longest stop's lock hold, in seconds, written out rather than derived:
#: a wait added, dropped or changed in the sum below fails the test, so
#: whoever changes it also decides whether the waiter timeout still fits.
LONGEST_STOP = 5.0 + 2.0 + 3.0 + 15.0 + 5.0 + 2.0


def test_the_longest_stop_fits_under_the_registry_lock_wait() -> None:
    """A command waiting behind the slowest stop gets the lock before it gives up (#276).

    ``stop`` holds the registry lock from start to finish. Its longest run is
    one browser process that ignores everything until SIGKILL: the supervisor
    waits, the connect bound, the exit wait (the ``Browser.close`` reply wait
    runs inside it) and the signal waits. Chrome's helper processes exit with
    the browser, so the stop's later per-process passes find them gone.
    Changing any of these waits fails here until :data:`LONGEST_STOP` is
    updated and the waiter timeout is checked against it again.
    """
    hold = (
        stop_budget.SUPERVISOR_TERM_WAIT
        + stop_budget.SUPERVISOR_KILL_WAIT
        + browser_close.CONNECT_TIMEOUT
        + stop_budget.CLOSE_EXIT_WAIT
        + stop_budget.SIGTERM_WAIT
        + stop_budget.SIGKILL_WAIT
    )
    assert browser_close.CLOSE_REQUEST_TIMEOUT <= stop_budget.CLOSE_EXIT_WAIT
    assert hold == LONGEST_STOP, (
        f"the stop's waits now add up to {hold:g}s, not {LONGEST_STOP:g}s: update "
        "LONGEST_STOP and check REGISTRY_LOCK_TIMEOUT still clears it by LOCK_MARGIN"
    )
    assert hold + LOCK_MARGIN <= stop_budget.REGISTRY_LOCK_TIMEOUT, (
        f"the longest stop holds the registry lock {hold:g}s; a waiter gives up after "
        f"{stop_budget.REGISTRY_LOCK_TIMEOUT:g}s, less than {LOCK_MARGIN:g}s above it"
    )


def test_the_stop_and_the_lock_use_the_budgeted_waits() -> None:
    """The defaults the stop path runs with are the ones the budget adds up."""
    lock_wait = inspect.signature(lifecycle.registry_lock).parameters["timeout"].default
    assert lock_wait == stop_budget.REGISTRY_LOCK_TIMEOUT
    for function in (lifecycle.stop, lifecycle._stop_impl):  # pyright: ignore[reportPrivateUsage]
        parameters = inspect.signature(function).parameters
        assert parameters["_supervisor_term_wait"].default == stop_budget.SUPERVISOR_TERM_WAIT
        assert parameters["_supervisor_kill_wait"].default == stop_budget.SUPERVISOR_KILL_WAIT


def test_the_signal_ladder_waits_the_budgeted_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A browser that survives every signal is given exactly the budgeted waits.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Installs the fake browser.
    """
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=None, ends_on=())
    install(monkeypatch, chrome, tmp_path / "profile", cdp_reachable=False)

    with pytest.raises(lifecycle.LifecycleError):
        STOP.stop("owned-01", registry_path=registry)

    (_, term_at), (_, kill_at) = chrome.signals
    assert kill_at - term_at == pytest.approx(stop_budget.SIGTERM_WAIT, abs=0.2)


def test_a_helper_that_exited_with_the_browser_costs_no_port_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chrome's helpers are found with the browser, and gone once it exits (#276).

    The stop terminates every process the directory scan found. Looking up
    the port's listeners is an ``lsof`` of about 66 ms, and a Windowless
    Close spent half a second of its retire time on one per helper that had
    already exited. A process already gone needs no lookup.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Installs the fake browser and its helpers.
    """
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=0.2, ends_on=(signal.SIGTERM, signal.SIGKILL))
    install(monkeypatch, chrome, tmp_path / "profile")
    helpers = [PID + 1, PID + 2, PID + 3]
    monkeypatch.setattr(
        STOP, "find_user_data_dir_processes", lambda d: [PID, *helpers] if chrome.running else []
    )
    lookups: list[int] = []

    def listeners(port: int) -> list[int]:
        lookups.append(port)
        return [PID] if chrome.running else []

    monkeypatch.setattr(STOP, "find_listeners_on_port", listeners)

    assert STOP.stop("owned-01", registry_path=registry).startswith("Stopped owned-01")
    assert lookups == [PORT]
    assert chrome.signals == []


@pytest.mark.parametrize("port", [PORT, PORT + 1])
def test_stop_attributes_the_listener_from_one_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, port: int
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=0.1, ends_on=(signal.SIGTERM,))
    profile = tmp_path / "profile"
    install(monkeypatch, chrome, profile)
    listener = PID + 1
    reads: list[int] = []

    def command(pid: int, **kwargs: Any) -> str:
        if pid == PID:
            return f"chrome --user-data-dir={profile}"
        reads.append(pid)
        if len(reads) == 1:
            return f"chrome --user-data-dir={profile} --remote-debugging-port={port}"
        # A recycled listener PID now names another profile on the requested port.
        return f"chrome --user-data-dir={profile}-other --remote-debugging-port={PORT}"

    monkeypatch.setattr(process_utils, "read_process_command", command)
    monkeypatch.setattr(STOP, "find_listeners_on_port", lambda port: [listener])
    STOP.stop("owned-01", registry_path=registry)

    assert chrome.closes == int(port == PORT)
    assert reads == [listener]


@pytest.mark.parametrize("readable", [True, False])
def test_stop_keeps_recovery_for_a_remaining_or_unreadable_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    registry = seed(tmp_path)
    chrome = FakeChrome(exits_after_close=0.1, ends_on=(signal.SIGTERM,))
    profile = tmp_path / "profile"
    install(monkeypatch, chrome, profile)
    listener = PID + 1
    reads: list[int] = []

    def command(pid: int) -> str | None:
        reads.append(pid)
        return f"chrome --user-data-dir={profile}" if readable else None

    monkeypatch.setattr(STOP, "read_listener_pids", lambda port: [listener])
    monkeypatch.setattr(STOP, "read_process_command", command)
    reason = "still listens" if readable else "could not be read"
    with pytest.raises(lifecycle.LifecycleError, match=reason):
        STOP.stop("owned-01", registry_path=registry)

    assert reads == [listener]
    assert lifecycle.instance_is_registered("owned-01", registry)
