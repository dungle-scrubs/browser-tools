"""A missing keeper is restarted, so a pageless browser cannot run forever (#273).

A retained instance is exempt from the idle timeout, and its keeper still
closes it once it has no page. When that keeper is gone nothing closes the
browser. ``bt cleanup`` (always) and ``bt launch`` (best effort, after its own
work) start a new keeper for the instance's current lease, armed so that a
browser with no page closes after the usual ten seconds.

The browser is the idle-expiry suite's registry double, made live by
replacing ``lifecycle.instance_is_live``. The keeper that ``bt cleanup``
starts is the suite's sleeper double; its command line is then run in-process
through ``task_lease.main``, with the DevTools read, the clock and the stop
replaced, so nothing waits ten real seconds.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from idle_fixtures import Capture, Launches, Patch, Stops, lease_value, write_lease
from idle_fixtures import browser_double as browser_double
from idle_fixtures import clean_activity_state as clean_activity_state
from idle_fixtures import registry as registry
from idle_fixtures import stops as stops

from browser_tools import cli, identity, keeper_restart, lifecycle, task_lease, windowless
from browser_tools.core import registry as core_registry

#: The fixture the suite uses to replace every keeper with a sleeper.
Keepers = list[subprocess.Popen[str]]


class Browser:
    """The DevTools target list and monotonic clock the restarted keeper sees."""

    def __init__(self, pages: int) -> None:
        self.pages = pages
        self.now = 0.0

    def fetch(self, host: str, port: int, path: str, *, timeout: float) -> Any:
        """Answer ``/json/list`` with the current pages.

        Args:
            host: The loopback host.
            port: The instance's DevTools port.
            path: The DevTools path.
            timeout: Seconds the read may take.

        Returns:
            One ``page`` target per open page.
        """
        return [{"type": "page"}] * self.pages

    def clock(self) -> float:
        return self.now


class KeeperStillWatching(Exception):
    """Raised by the fake sleep once the keeper has watched long enough."""


@pytest.fixture
def live(monkeypatch: Patch) -> None:
    """Make every registered instance read as a live browser.

    Both liveness ladders are replaced: the lifecycle's, and the vendored
    registry's, which ``bt cleanup`` uses to retire dead entries.

    Args:
        monkeypatch: Replaces ``lifecycle.instance_is_live`` and the vendored check.
    """
    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
    monkeypatch.setattr(core_registry, "_instance_is_alive", lambda *args, **kwargs: True)


def kill_keeper(keepers: Keepers) -> None:
    """End every keeper started so far, so each instance's keeper is gone.

    Args:
        keepers: The keeper doubles the suite started.
    """
    for proc in keepers:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def launch_keeperless(
    name: str, registry: str, keepers: Keepers, *, retain: bool
) -> tuple[str, str]:
    """Launch an instance and kill its keeper.

    Args:
        name: The instance name.
        registry: The registry.
        keepers: The keeper doubles the suite started.
        retain: Whether to retain the instance first.

    Returns:
        The instance's registered name and its lease generation.
    """
    instance = lifecycle.launch(name=name, headless=True, registry_path=registry)
    if retain:
        lifecycle.retain(instance.name, registry_path=registry)
    kill_keeper(keepers)
    assert lifecycle.status(instance.name, registry)[0]["lease"]["keeper_observation"] == "gone"
    return instance.name, lease_value(registry, instance.name)["generation"]


def keeper_argv(proc: subprocess.Popen[str]) -> list[str]:
    """The keeper's own arguments, from the double's command line.

    Args:
        proc: A keeper double.

    Returns:
        Everything after ``browser_tools.task_lease``.
    """
    assert isinstance(proc.args, list)
    args = [str(arg) for arg in proc.args]  # pyright: ignore[reportUnknownVariableType]
    return args[args.index("browser_tools.task_lease") + 1 :]


def run_keeper(
    argv: list[str], browser: Browser, monkeypatch: Patch, seconds: float = 60.0
) -> None:
    """Run the keeper's main loop in-process on a fake clock.

    Args:
        argv: The keeper's arguments, as the restart started it.
        browser: The page list and clock the keeper's watch reads.
        monkeypatch: Replaces the watch's read, ``time.sleep`` and ``sys.argv``
            for the keeper's run only.
        seconds: Fake seconds after which a keeper still watching is stopped.

    Raises:
        KeeperStillWatching: The keeper was still watching after ``seconds``.
    """
    real_watch = windowless.WindowlessWatch

    def watch(port: int, *, armed: bool = False) -> windowless.WindowlessWatch:
        return real_watch(port, fetch=browser.fetch, clock=browser.clock, armed=armed)

    def sleep(interval: float) -> None:
        browser.now += interval
        if browser.now > seconds:
            raise KeeperStillWatching

    # Scoped: ``time.sleep`` is global, and subprocess waits through it on
    # Linux, so a patch left in place breaks the test's later status reads.
    with monkeypatch.context() as patch:
        patch.setattr(windowless, "WindowlessWatch", watch)
        patch.setattr(task_lease.time, "sleep", sleep)
        patch.setattr(sys, "argv", ["keeper", *argv])
        task_lease.main()


def test_cleanup_closes_a_retained_keeperless_pageless_browser(
    registry: str,
    browser_double: Launches,
    live: None,
    stops: Stops,
    keeper_double_by_default: Keepers,
    capsys: Capture,
    monkeypatch: Patch,
) -> None:
    name, generation = launch_keeperless("kept", registry, keeper_double_by_default, retain=True)
    launched = len(keeper_double_by_default)
    assert cli.main(["cleanup"]) == cli.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["keepers_restarted"] == [name]
    restarted = keeper_double_by_default[launched:]
    assert len(restarted) == 1
    lease = lease_value(registry, name)
    assert lease["keeper"]["pid"] == restarted[0].pid
    assert keeper_argv(restarted[0]) == [name, generation, registry, "--armed"]
    # The browser never shows a page to the restarted keeper: it is armed,
    # so it closes after ten seconds rather than waiting for a first window.
    browser = Browser(pages=0)
    run_keeper(keeper_argv(restarted[0]), browser, monkeypatch)
    assert 10 <= browser.now <= 13
    lease = lease_value(registry, name)
    assert (lease["state"], lease["close_reason"]) == ("closing", "windowless")
    assert [(call["name"], call["generation"]) for call in stops] == [(name, generation)]


def test_a_retained_keeperless_browser_with_a_page_gets_a_keeper_and_stays_open(
    registry: str,
    browser_double: Launches,
    live: None,
    stops: Stops,
    keeper_double_by_default: Keepers,
    monkeypatch: Patch,
) -> None:
    name, _ = launch_keeperless("busy", registry, keeper_double_by_default, retain=True)
    assert cli.main(["cleanup"]) == cli.EXIT_OK
    restarted = keeper_double_by_default[-1]
    assert lease_value(registry, name)["keeper"]["pid"] == restarted.pid
    with pytest.raises(KeeperStillWatching):
        run_keeper(keeper_argv(restarted), Browser(pages=1), monkeypatch)
    assert stops == []
    assert lease_value(registry, name)["state"] == "retained"
    assert "attention" not in lifecycle.status(name, registry)[0]


def test_an_auto_keeperless_browser_gets_a_keeper_too(
    registry: str, browser_double: Launches, live: None, keeper_double_by_default: Keepers
) -> None:
    name, generation = launch_keeperless("plain", registry, keeper_double_by_default, retain=False)
    launched = len(keeper_double_by_default)
    # The launch's own keeper is not armed: it waits for a first page.
    assert keeper_argv(keeper_double_by_default[-1]) == [name, generation, registry]
    assert keeper_restart.restart_missing(registry) == ([name], {})
    restarted = keeper_double_by_default[launched:]
    assert len(restarted) == 1
    assert keeper_argv(restarted[0]) == [name, generation, registry, "--armed"]
    assert lease_value(registry, name)["keeper"]["pid"] == restarted[0].pid


def test_a_running_keeper_gets_no_second_keeper(
    registry: str, browser_double: Launches, live: None, keeper_double_by_default: Keepers
) -> None:
    name = lifecycle.launch(name="watched", headless=True, registry_path=registry).name
    keeper = lease_value(registry, name)["keeper"]
    launched = len(keeper_double_by_default)
    assert keeper_restart.restart_missing(registry) == ([], {})
    assert len(keeper_double_by_default) == launched
    assert lease_value(registry, name)["keeper"] == keeper


def test_a_keeper_whose_state_is_unknown_gets_no_second_keeper(
    registry: str,
    browser_double: Launches,
    live: None,
    keeper_double_by_default: Keepers,
    monkeypatch: Patch,
) -> None:
    name = lifecycle.launch(name="unknown", headless=True, registry_path=registry).name
    keeper = lease_value(registry, name)["keeper"]
    kill_keeper(keeper_double_by_default)
    real_observe = identity.observe
    monkeypatch.setattr(
        identity,
        "observe",
        lambda watched: "unverified" if watched.pid == keeper["pid"] else real_observe(watched),
    )
    launched = len(keeper_double_by_default)
    assert keeper_restart.restart_missing(registry) == ([], {})
    assert len(keeper_double_by_default) == launched
    assert "attention" not in lifecycle.status(name, registry)[0]


def test_a_second_restart_finds_the_first_keeper_running(
    registry: str, browser_double: Launches, live: None, keeper_double_by_default: Keepers
) -> None:
    name, _ = launch_keeperless("once", registry, keeper_double_by_default, retain=True)
    assert keeper_restart.restart_missing(registry) == ([name], {})
    assert keeper_restart.restart_missing(registry) == ([], {})


@pytest.mark.parametrize("change", ["closing", "camoufox", "no-lease", "not-live"])
def test_out_of_scope_instances_get_no_keeper(
    change: str,
    registry: str,
    browser_double: Launches,
    keeper_double_by_default: Keepers,
    monkeypatch: Patch,
) -> None:
    """A closing lease, Camoufox, an entry with no lease and a dead browser.

    Args:
        change: What makes the keeperless instance out of scope.
        registry: The registry.
        browser_double: Registers launches without a browser.
        keeper_double_by_default: The keeper doubles.
        monkeypatch: Replaces liveness.
    """
    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: change != "not-live")
    name, _ = launch_keeperless("other", registry, keeper_double_by_default, retain=False)
    raw = json.loads(Path(registry).read_text())
    if change == "closing":
        lease = lease_value(registry, name)
        lease["state"] = "closing"
        write_lease(registry, name, lease)
    elif change == "camoufox":
        raw[name]["engine"] = "camoufox"
        Path(registry).write_text(json.dumps(raw))
    elif change == "no-lease":
        del raw[name]["lease"]
        Path(registry).write_text(json.dumps(raw))
    launched = len(keeper_double_by_default)
    assert keeper_restart.restart_missing(registry) == ([], {})
    assert len(keeper_double_by_default) == launched


def test_a_failed_restart_is_reported_and_leaves_the_browser_running(
    registry: str,
    browser_double: Launches,
    live: None,
    stops: Stops,
    keeper_double_by_default: Keepers,
    capsys: Capture,
    monkeypatch: Patch,
) -> None:
    name, _ = launch_keeperless("stuck", registry, keeper_double_by_default, retain=True)

    def refuse(argv: list[str], **kwargs: Any) -> subprocess.Popen[str]:
        raise OSError("no keeper today")

    monkeypatch.setattr(task_lease, "spawn_keeper", refuse)
    assert cli.main(["cleanup"]) == cli.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["keepers_failed"] == {name: "no keeper today"}
    assert stops == []
    assert lease_value(registry, name)["state"] == "retained"


def test_launch_restarts_a_missing_keeper(
    registry: str,
    browser_double: Launches,
    live: None,
    keeper_double_by_default: Keepers,
    capsys: Capture,
) -> None:
    old, _ = launch_keeperless("old", registry, keeper_double_by_default, retain=True)
    assert cli.main(["launch", "--headless", "--name", "new"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["name"].startswith("new")
    old_keeper = lease_value(registry, old)["keeper"]
    assert old_keeper["pid"] == keeper_double_by_default[-1].pid
    assert identity.observe(identity.ProcessIdentity.parse(old_keeper)) == "alive"


@pytest.mark.parametrize("failure", ["raises", "spawn-fails"])
def test_launch_housekeeping_failure_leaves_the_launch_result_alone(
    failure: str,
    registry: str,
    browser_double: Launches,
    live: None,
    keeper_double_by_default: Keepers,
    capsys: Capture,
    monkeypatch: Patch,
) -> None:
    """The launch prints its own document and exits 0 whatever the housekeeping does.

    Args:
        failure: Whether the whole housekeeping raises or one restart fails.
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Every instance reads as live.
        keeper_double_by_default: The keeper doubles.
        capsys: Captures the launch output.
        monkeypatch: Breaks the housekeeping.
    """
    old, _ = launch_keeperless("old", registry, keeper_double_by_default, retain=True)
    if failure == "raises":

        def broken(registry_path: str | None) -> tuple[list[str], dict[str, str]]:
            raise lifecycle.LifecycleError("Registry state unknown; lease operation refused")

        monkeypatch.setattr(keeper_restart, "restart_missing", broken)
    else:
        real_start = task_lease.start_keeper

        def start_keeper(name: str, *args: Any, **kwargs: Any) -> None:
            if name == old:
                raise RuntimeError("keeper did not become ready")
            real_start(name, *args, **kwargs)

        monkeypatch.setattr(task_lease, "start_keeper", start_keeper)
    assert cli.main(["launch", "--headless", "--name", "new"]) == cli.EXIT_OK
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["name"].startswith("new")
    assert "reused" not in document
    assert lease_value(registry, document["name"])["keeper"] is not None
    assert "bt: " in captured.err
    assert ("housekeeping failed" if failure == "raises" else f"keeper of {old}") in captured.err


class ClosedStderr:
    """A stderr whose reader has gone, as under ``bt launch 2>&1 | head``."""

    def write(self, text: str) -> int:
        """Refuse every write.

        Args:
            text: The text that cannot be written.

        Raises:
            BrokenPipeError: Always.
        """
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        """Do nothing."""


def test_launch_housekeeping_note_on_a_closed_stderr_leaves_the_launch_alone(
    registry: str,
    browser_double: Launches,
    live: None,
    keeper_double_by_default: Keepers,
    capsys: Capture,
    monkeypatch: Patch,
) -> None:
    def broken(registry_path: str | None) -> tuple[list[str], dict[str, str]]:
        raise lifecycle.LifecycleError("Registry state unknown; lease operation refused")

    monkeypatch.setattr(keeper_restart, "restart_missing", broken)
    monkeypatch.setattr(sys, "stderr", ClosedStderr())
    assert cli.main(["launch", "--headless", "--name", "new"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["name"].startswith("new")


def test_status_marks_a_live_keeperless_instance(
    registry: str,
    browser_double: Launches,
    live: None,
    keeper_double_by_default: Keepers,
    capsys: Capture,
) -> None:
    lost, _ = launch_keeperless("lost", registry, keeper_double_by_default, retain=True)
    fine = lifecycle.launch(name="fine", headless=True, registry_path=registry).name
    assert cli.main(["status"]) == cli.EXIT_OK
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)}
    assert "bt cleanup restarts its keeper" in rows[lost]["attention"]
    assert "attention" not in rows[fine]
    # Status is read-only: it marks the instance and restarts nothing.
    assert lease_value(registry, lost)["keeper"]["pid"] != keeper_double_by_default[-1].pid


def test_a_retained_camoufox_keeper_exits_and_is_neither_restarted_nor_flagged(
    registry: str,
    browser_double: Launches,
    live: None,
    stops: Stops,
    keeper_double_by_default: Keepers,
    capsys: Capture,
    monkeypatch: Patch,
) -> None:
    """A retained Camoufox instance has no close condition left (#261).

    Its keeper exits on its first tick without writing anything; ``bt
    status`` then reports keeper ``none`` with no ``attention``, and neither
    ``bt cleanup`` nor the launch housekeeping starts another keeper.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Makes every instance read as live.
        stops: Records stops instead of stopping.
        keeper_double_by_default: The keeper doubles.
        capsys: Captures the CLI output.
        monkeypatch: Replaces the keeper's sleep and arguments.
    """
    instance = lifecycle.launch(name="fox", headless=True, registry_path=registry)
    raw = json.loads(Path(registry).read_text())
    raw[instance.name]["engine"] = "camoufox"
    Path(registry).write_text(json.dumps(raw))
    lifecycle.retain(instance.name, registry_path=registry)
    generation = lease_value(registry, instance.name)["generation"]
    before = Path(registry).read_text()
    # The keeper's own loop returns at once: run_keeper raises if it is
    # still watching after sixty fake seconds.
    browser = Browser(pages=0)
    run_keeper([instance.name, generation, registry], browser, monkeypatch)
    assert browser.now == 0
    assert Path(registry).read_text() == before
    assert stops == []
    capsys.readouterr()  # the keeper's "ready"
    kill_keeper(keeper_double_by_default)
    launched = len(keeper_double_by_default)
    assert cli.main(["status"]) == cli.EXIT_OK
    (row,) = json.loads(capsys.readouterr().out)
    assert row["lease"]["state"] == "retained"
    assert row["lease"]["keeper"] == "none"
    assert "attention" not in row
    assert cli.main(["cleanup"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["keepers_restarted"] == []
    assert len(keeper_double_by_default) == launched
    assert lease_value(registry, instance.name)["state"] == "retained"


def test_a_retained_chrome_keeper_still_reports_missing_when_gone(
    registry: str,
    browser_double: Launches,
    keeper_double_by_default: Keepers,
) -> None:
    """Only a retained Camoufox keeper reads ``none``; Chrome's is missing.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        keeper_double_by_default: The keeper doubles.
    """
    name, _ = launch_keeperless("kept", registry, keeper_double_by_default, retain=True)
    assert lifecycle.status(name, registry)[0]["lease"]["keeper"] == "missing"
