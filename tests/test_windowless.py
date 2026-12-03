"""Windowless Close (#249): the page-count watch and the keeper tick that uses it.

The watch is driven with a fake clock and a fake DevTools read, so nothing
here waits ten seconds. The keeper tick runs in-process through
``task_lease.watch_once`` with the browser and the stop replaced, as the
idle-expiry tests do.
"""

from __future__ import annotations

from typing import Any

import pytest
from idle_fixtures import (
    Clock,
    Launches,
    Owner,
    Patch,
    Stops,
    lease_value,
    owner_gone,
    write_lease,
)
from idle_fixtures import browser_double as browser_double
from idle_fixtures import clean_activity_state as clean_activity_state
from idle_fixtures import clock as clock
from idle_fixtures import owner as owner
from idle_fixtures import registry as registry
from idle_fixtures import stops as stops

from browser_tools import lifecycle, task_lease
from browser_tools.windowless import WindowlessWatch


class FakeBrowser:
    """A DevTools target list and a monotonic clock the test moves by hand."""

    def __init__(self, pages: int = 0) -> None:
        self.now = 100.0
        self.pages = pages
        self.failing = False
        self.reads = 0

    def clock(self) -> float:
        return self.now

    def fetch(self, host: str, port: int, path: str, *, timeout: float) -> Any:
        """Answer ``/json/list`` with the current pages, or fail to connect.

        Args:
            host: The loopback host the watch dials.
            port: The instance's DevTools port.
            path: The DevTools path; always ``/json/list``.
            timeout: Seconds the read may take.

        Returns:
            One ``page`` target per open page, plus a service worker that
            never counts.

        Raises:
            OSError: The browser is set to refuse the connection.
        """
        assert (host, path, timeout) == ("127.0.0.1", "/json/list", 1.0)
        self.reads += 1
        if self.failing:
            raise ConnectionRefusedError("refused")
        return [{"type": "page"}] * self.pages + [{"type": "service_worker"}]

    def watch(self) -> WindowlessWatch:
        return WindowlessWatch(9222, fetch=self.fetch, clock=self.clock)


def run(browser: FakeBrowser, watch: WindowlessWatch, seconds: float) -> list[bool]:
    """Call the watch every quarter second, as the keeper ticks.

    Args:
        browser: The fake browser whose clock advances.
        watch: The watch under test.
        seconds: How long to keep ticking.

    Returns:
        Each call's answer, in order.
    """
    answers: list[bool] = []
    end = browser.now + seconds
    while browser.now < end:
        answers.append(watch.due())
        browser.now += 0.25
    return answers


# --------------------------------------------------------------------------- #
# The watch
# --------------------------------------------------------------------------- #


def test_a_browser_that_never_showed_a_page_is_never_due() -> None:
    browser = FakeBrowser(pages=0)
    assert not any(run(browser, browser.watch(), 20))


def test_ten_seconds_of_zero_reads_after_a_page_is_due() -> None:
    browser = FakeBrowser(pages=1)
    watch = browser.watch()
    assert not any(run(browser, watch, 2))
    browser.pages = 0
    assert not any(run(browser, watch, 10))
    assert watch.due()


def test_a_page_that_reappears_starts_the_ten_seconds_again() -> None:
    browser = FakeBrowser(pages=1)
    watch = browser.watch()
    run(browser, watch, 2)
    browser.pages = 0
    assert not any(run(browser, watch, 8))
    browser.pages = 1
    assert not any(run(browser, watch, 2))
    browser.pages = 0
    assert not any(run(browser, watch, 10))
    assert watch.due()


def test_a_failed_read_neither_starts_nor_completes_the_ten_seconds() -> None:
    browser = FakeBrowser(pages=1)
    watch = browser.watch()
    run(browser, watch, 2)
    browser.failing = True
    browser.pages = 0
    # Twenty seconds of refused reads start nothing.
    assert not any(run(browser, watch, 20))
    browser.failing = False
    # The first successful zero read starts the run here, not twenty seconds ago.
    assert not any(run(browser, watch, 10))
    browser.failing = True
    # Refused reads after the run started do not complete it: only a successful
    # zero read can.
    assert not any(run(browser, watch, 20))
    browser.failing = False
    assert watch.due()


def test_a_failed_read_does_not_arm_the_watch() -> None:
    browser = FakeBrowser(pages=0)
    watch = browser.watch()
    browser.failing = True
    run(browser, watch, 4)
    browser.failing = False
    assert not any(run(browser, watch, 20))


def test_the_watch_reads_at_most_once_every_two_seconds() -> None:
    browser = FakeBrowser(pages=1)
    run(browser, browser.watch(), 20)
    assert browser.reads == 10


# --------------------------------------------------------------------------- #
# The keeper tick
# --------------------------------------------------------------------------- #


def due_watch() -> WindowlessWatch:
    """A watch whose next call reads zero pages ten seconds after the last page.

    Returns:
        The watch, armed and ten seconds into a run of zero reads.
    """
    browser = FakeBrowser(pages=1)
    watch = browser.watch()
    watch.due()
    browser.pages = 0
    browser.now += 2
    watch.due()
    browser.now += 10
    return watch


def quiet_watch() -> WindowlessWatch:
    """A watch that keeps seeing a page, so Windowless Close is never due.

    Returns:
        The watch.
    """
    return FakeBrowser(pages=1).watch()


def test_a_retained_instance_with_no_page_is_claimed_windowless_and_closed(
    registry: str, browser_double: Launches, stops: Stops
) -> None:
    instance = lifecycle.launch(name="kept", headless=True, registry_path=registry)
    generation = lease_value(registry, instance.name)["generation"]
    lifecycle.retain(instance.name, registry_path=registry)
    assert not task_lease.watch_once(
        instance.name, generation, registry, windowless_watch=due_watch()
    )
    lease = lease_value(registry, instance.name)
    assert (lease["state"], lease["close_reason"]) == ("closing", "windowless")
    assert [(call["name"], call["generation"]) for call in stops] == [(instance.name, generation)]
    reported = lifecycle.status(instance.name, registry)[0]["lease"]
    assert reported["close_reason"] == "windowless"


def test_an_auto_instance_with_no_page_is_claimed_windowless_and_closed(
    registry: str, browser_double: Launches, stops: Stops
) -> None:
    instance = lifecycle.launch(name="plain", headless=True, registry_path=registry)
    generation = lease_value(registry, instance.name)["generation"]
    assert not task_lease.watch_once(
        instance.name, generation, registry, windowless_watch=due_watch()
    )
    assert lease_value(registry, instance.name)["close_reason"] == "windowless"
    assert [call["name"] for call in stops] == [instance.name]


def test_a_retained_instance_never_idle_closes_or_owner_closes(
    registry: str,
    owner: Owner,
    browser_double: Launches,
    stops: Stops,
    clock: Clock,
    monkeypatch: Patch,
) -> None:
    instance = lifecycle.launch(name="kept", headless=True, owner=owner.pid, registry_path=registry)
    generation = lease_value(registry, instance.name)["generation"]
    lifecycle.retain(instance.name, registry_path=registry)
    owner_gone(monkeypatch, owner.pid)
    clock.advance(10**6)
    watch = quiet_watch()
    assert task_lease.watch_once(instance.name, generation, registry, windowless_watch=watch)
    assert task_lease.watch_once(instance.name, generation, registry)
    assert stops == []
    lease = lease_value(registry, instance.name)
    assert lease["state"] == "retained"
    assert "close_reason" not in lease
    reported = lifecycle.status(instance.name, registry)[0]["lease"]
    assert (reported["keeper"], reported["idle_deadline"]) == ("running", None)


def test_a_running_operation_protects_an_auto_instance_from_windowless_close(
    registry: str, browser_double: Launches, stops: Stops
) -> None:
    instance = lifecycle.launch(name="busy", headless=True, registry_path=registry)
    generation = lease_value(registry, instance.name)["generation"]
    running = task_lease.process_identity()
    assert running is not None
    lease = lease_value(registry, instance.name)
    lease["operations"] = [running.record()]
    write_lease(registry, instance.name, lease)
    assert task_lease.watch_once(instance.name, generation, registry, windowless_watch=due_watch())
    assert stops == []
    assert lease_value(registry, instance.name)["state"] == "auto"


def test_configure_still_refuses_a_retained_instance(
    registry: str, browser_double: Launches
) -> None:
    instance = lifecycle.launch(name="kept", headless=True, registry_path=registry)
    lifecycle.retain(instance.name, registry_path=registry)
    with pytest.raises(lifecycle.LifecycleError, match="retained and does not idle-expire"):
        task_lease.configure(instance.name, 60, registry)
