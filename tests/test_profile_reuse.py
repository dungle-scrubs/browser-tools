"""A second launch into a held profile reuses the running browser (#251).

The launches run through the CLI entry point with the vendored launcher
replaced (``browser_double``): an entry is registered, no browser starts.
Liveness is forced on for registered instances, and ``Target.createTarget``
is replaced at its one call site, so each test reads what the reuse decided
and what it would have opened.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from call_counter import CallCounter
from idle_fixtures import Launches, write_lease
from idle_fixtures import browser_double as browser_double
from idle_fixtures import live as live
from idle_fixtures import registry as registry
from omniwm_fake import FakeOmniWM

from browser_tools import cli, lifecycle, profile_reuse, task_lease, user_settings, workspace
from browser_tools.lifecycle import LifecycleError

#: The target id the replaced ``Target.createTarget`` returns.
NEW_TARGET = "B1C2D3E4F5A6B7C8D9E0F1A2B3C4D5E6"

Opened = list[dict[str, Any]]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Opened:
    """Replace ``Target.createTarget`` and record each window it would open.

    Args:
        monkeypatch: Replaces the window opener.

    Returns:
        One record per window: the port and the URL.
    """
    calls: Opened = []

    def open_window(port: int, url: str) -> str:
        calls.append({"port": port, "url": url})
        return NEW_TARGET

    monkeypatch.setattr(profile_reuse, "_open_window", open_window)
    return calls


def launch(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any], str]:
    """Run ``bt launch`` and read what it printed.

    Args:
        capsys: Reads stdout and stderr.
        *argv: The arguments after ``launch``.

    Returns:
        The exit code, the parsed launch document (empty when none was
        printed) and stderr.
    """
    capsys.readouterr()
    code = cli.main(["launch", *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else {}), captured.err


def entry(registry: str, name: str) -> dict[str, Any]:
    return json.loads(Path(registry).read_text())[name]


def holder(capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, Any]:
    """Launch the instance that will hold the profile.

    Args:
        capsys: Captures the launch document.
        *argv: Extra ``bt launch`` arguments.

    Returns:
        The holder's launch document.
    """
    code, document, err = launch(capsys, "--name", "first", *argv)
    assert code == cli.EXIT_OK, err
    return document


def test_a_second_visible_launch_reuses_the_holder(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    assert first["profile"] == "main"
    assert not entry(registry, first["name"]).get("shared")

    code, second, err = launch(capsys, "--name", "second")

    assert code == cli.EXIT_OK, err
    assert len(browser_double) == 1
    assert second["reused"] is True
    assert second["target"] == NEW_TARGET
    assert second["ignored_browser_args"] == []
    for field in ("name", "port", "pid", "engine", "profile", "user_data_dir", "idle_timeout"):
        assert second[field] == first[field]
    assert opened == [{"port": first["port"], "url": "about:blank"}]
    assert entry(registry, first["name"])["shared"] is True


def test_a_reuse_counts_as_activity(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    before = entry(registry, first["name"])["lease"]["last_activity"]
    code, _, err = launch(capsys)
    assert code == cli.EXIT_OK, err
    assert entry(registry, first["name"])["lease"]["last_activity"] >= before
    assert entry(registry, first["name"])["lease"]["operations"] == []


def test_a_reuse_opens_the_url_and_lists_ignored_browser_args(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    holder(capsys)
    code, second, err = launch(
        capsys, "--", "--disable-renderer-backgrounding", "https://example.test/", "--x=1"
    )
    assert code == cli.EXIT_OK, err
    assert opened[0]["url"] == "https://example.test/"
    assert second["ignored_browser_args"] == ["--disable-renderer-backgrounding", "--x=1"]


def test_two_urls_on_a_reuse_are_a_usage_error(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    code, _, err = launch(capsys, "--", "https://a.test/", "https://b.test/")
    assert code == cli.EXIT_USAGE
    assert "one URL" in err
    assert opened == []
    assert not entry(registry, first["name"]).get("shared")


@pytest.mark.parametrize(
    "options",
    [
        ["--port", "9555"],
        ["--channel", "beta"],
        ["--fingerprint", "fingerprint.json"],
        ["--owner", str(os.getpid())],
        ["--idle-timeout", "2h"],
        ["--1password"],
        ["--no-window-border"],
        ["--background-throttling"],
    ],
    ids=lambda options: options[0].lstrip("-"),
)
def test_launch_options_refuse_a_reuse_naming_the_holder(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
) -> None:
    # --1password is macOS only; pin the platform so the reuse refusal, not
    # the platform refusal, is what every case reaches.
    monkeypatch.setattr(sys, "platform", "darwin")
    first = holder(capsys)
    code, _, err = launch(capsys, *options)
    assert code == cli.EXIT_OPERATIONAL
    assert f"'{first['name']}'" in err
    assert "cannot change a running browser" in err
    assert options[0] in err
    assert opened == []
    assert len(browser_double) == 1


def test_a_holder_that_closes_while_the_window_opens_fails_the_launch(
    registry: str,
    browser_double: Launches,
    live: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)

    def open_then_vanish(port: int, url: str) -> str:
        lifecycle.retire_instance(instance_name=first["name"], registry_path=registry)
        return NEW_TARGET

    monkeypatch.setattr(profile_reuse, "_open_window", open_then_vanish)
    code, document, err = launch(capsys)
    assert code == cli.EXIT_OPERATIONAL
    assert document == {}
    assert "closed while this launch opened its window" in err
    assert len(browser_double) == 1


def test_a_holder_whose_lease_changed_while_the_window_opens_fails_the_launch(
    registry: str,
    browser_double: Launches,
    live: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)

    def open_while_closing(port: int, url: str) -> str:
        set_state(registry, first["name"], "closing")
        return NEW_TARGET

    monkeypatch.setattr(profile_reuse, "_open_window", open_while_closing)
    code, _, err = launch(capsys)
    assert code == cli.EXIT_OPERATIONAL
    assert "closed while this launch opened its window" in err
    assert not entry(registry, first["name"]).get("shared")


def test_a_reuse_counts_as_activity_before_its_window_opens(
    registry: str,
    browser_double: Launches,
    live: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The holder shows the reuse as a running operation while its window opens.

    A keeper tick skips the idle close while any operation runs, so a holder
    whose idle deadline passes during the window round trip stays open.

    Args:
        registry: The isolated registry.
        browser_double: Records launches instead of starting Chrome.
        live: Treats registered instances as live.
        monkeypatch: Replaces the window opener with one that reads the lease.
        capsys: Captures the launch documents.
    """
    first = holder(capsys)
    operations: list[list[Any]] = []

    def open_and_read_the_lease(port: int, url: str) -> str:
        operations.append(entry(registry, first["name"])["lease"]["operations"])
        return NEW_TARGET

    monkeypatch.setattr(profile_reuse, "_open_window", open_and_read_the_lease)
    code, document, err = launch(capsys)
    assert code == cli.EXIT_OK, err
    assert document["reused"] is True
    assert len(operations) == 1
    assert operations[0], "the reuse opened its window with no activity recorded"


def test_a_headless_launch_into_a_visible_holder_names_its_mode(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    code, _, err = launch(capsys, "--headless", "--profile", "main")
    assert code == cli.EXIT_OPERATIONAL
    assert f"'{first['name']}'" in err
    assert "headed" in err
    assert opened == []


def test_a_visible_launch_into_a_headless_holder_names_its_mode(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys, "--headless", "--profile", "work")
    code, _, err = launch(capsys, "--profile", "work")
    assert code == cli.EXIT_OPERATIONAL
    assert f"'{first['name']}'" in err
    assert "headless" in err


def test_a_headless_launch_into_a_headless_holder_reuses_it(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys, "--headless", "--profile", "work")
    code, second, err = launch(capsys, "--headless", "--profile", "work")
    assert code == cli.EXIT_OK, err
    assert second["reused"] is True
    assert second["name"] == first["name"]


def test_a_throwaway_launch_never_reuses(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    holder(capsys)
    code, second, err = launch(capsys, "--temp")
    assert code == cli.EXIT_OK, err
    assert "reused" not in second
    assert len(browser_double) == 2


class FakeTime:
    """A monotonic clock that only moves when the code sleeps."""

    def __init__(self, on_sleep: Any = None) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep is not None:
            self.on_sleep(self)


def reuse_call(registry: str, fake: FakeTime) -> dict[str, Any]:
    """Run a plain visible launch through ``launch_or_reuse`` on a fake clock.

    Args:
        registry: The isolated registry.
        fake: The fake clock.

    Returns:
        The launch or reuse document.
    """
    return profile_reuse.launch_or_reuse(
        profile_reuse.LaunchRequest(name="second"),
        registry_path=registry,
        clock=fake.clock,
        sleep=fake.sleep,
    )


def set_state(registry: str, name: str, state: str) -> None:
    lease = entry(registry, name)["lease"]
    write_lease(registry, name, {**lease, "state": state})


def test_a_closing_holder_is_waited_for_and_then_a_fresh_browser_launches(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    set_state(registry, first["name"], "closing")

    def retire_after_five_seconds(fake: FakeTime) -> None:
        if fake.now >= 5 and lifecycle.instance_is_registered(first["name"], registry):
            lifecycle.retire_instance(instance_name=first["name"], registry_path=registry)

    fake = FakeTime(retire_after_five_seconds)
    document = reuse_call(registry, fake)

    assert "reused" not in document
    assert document["name"] != first["name"]
    assert document["profile"] == "main"
    assert len(browser_double) == 2
    assert opened == []
    assert 5 <= fake.now < profile_reuse.CLOSING_WAIT


def test_a_holder_still_closing_after_twenty_seconds_refuses(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    set_state(registry, first["name"], "closing")
    fake = FakeTime()
    with pytest.raises(LifecycleError, match=f"already held by live instance '{first['name']}'"):
        reuse_call(registry, fake)
    assert fake.now >= profile_reuse.CLOSING_WAIT
    assert len(browser_double) == 1
    assert opened == []


def test_a_holder_whose_close_failed_refuses_at_once(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = holder(capsys)
    set_state(registry, first["name"], "close_failed")
    fake = FakeTime()
    with pytest.raises(LifecycleError, match=f"already held by live instance '{first['name']}'"):
        reuse_call(registry, fake)
    assert fake.sleeps == 0
    assert opened == []


def test_a_launch_that_loses_the_race_reuses_the_winner(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The decision sees a free profile; by the time the launch runs, another
    # process has registered a holder, and the launch refuses the held profile.
    real_launch = lifecycle.launch
    winners: list[str] = []

    def launch_after_a_winner(**kwargs: Any) -> lifecycle.ExtendedInstance:
        winner = real_launch(**{**kwargs, "name": "winner"})
        winners.append(winner.name)
        return real_launch(**kwargs)

    monkeypatch.setattr(lifecycle, "launch", launch_after_a_winner)
    document = reuse_call(registry, FakeTime())

    assert document["reused"] is True
    assert document["name"] == winners[0]
    assert document["target"] == NEW_TARGET
    assert len(browser_double) == 1
    assert entry(registry, winners[0])["shared"] is True


def test_a_launch_that_loses_the_race_to_a_closing_winner_launches_fresh(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second round waits out a winner that is closing, then launches.

    Args:
        registry: The isolated registry.
        browser_double: Records launches instead of starting Chrome.
        live: Treats registered instances as live.
        opened: Records windows opened in a holder.
        monkeypatch: Stages the race.
    """
    real_launch = lifecycle.launch
    winners: list[str] = []

    def launch_after_a_closing_winner(**kwargs: Any) -> lifecycle.ExtendedInstance:
        if not winners:
            winner = real_launch(**{**kwargs, "name": "winner"})
            winners.append(winner.name)
            set_state(registry, winner.name, "closing")
        return real_launch(**kwargs)

    def retire_the_winner(fake: FakeTime) -> None:
        if lifecycle.instance_is_registered(winners[0], registry):
            lifecycle.retire_instance(instance_name=winners[0], registry_path=registry)

    monkeypatch.setattr(lifecycle, "launch", launch_after_a_closing_winner)
    document = reuse_call(registry, FakeTime(retire_the_winner))

    assert "reused" not in document
    assert document["name"] != winners[0]
    assert document["profile"] == "main"
    assert opened == []


def test_a_launch_refused_by_a_winner_that_is_already_gone_launches_fresh(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second round runs even when the winner left no trace by then.

    Args:
        registry: The isolated registry.
        browser_double: Records launches instead of starting Chrome.
        live: Treats registered instances as live.
        opened: Records windows opened in a holder.
        monkeypatch: Stages the race.
    """
    real_launch = lifecycle.launch
    calls: list[str] = []

    def refused_then_free(**kwargs: Any) -> lifecycle.ExtendedInstance:
        calls.append(kwargs["profile"])
        if len(calls) == 1:
            # A winner held the profile at the launch's own check, then
            # exited and was retired before this launch could look again.
            raise lifecycle.ProfileHeldError(kwargs["profile"], "winner-01")
        return real_launch(**kwargs)

    monkeypatch.setattr(lifecycle, "launch", refused_then_free)
    document = reuse_call(registry, FakeTime())

    assert calls == ["main", "main"]
    assert "reused" not in document
    assert document["profile"] == "main"
    assert opened == []


def test_a_launch_failure_that_is_not_a_held_profile_is_not_retried(
    registry: str,
    browser_double: Launches,
    live: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the held-profile refusal earns a second round.

    Args:
        registry: The isolated registry.
        browser_double: Records launches instead of starting Chrome.
        live: Treats registered instances as live.
        monkeypatch: Makes the launch fail.
    """
    calls: list[str] = []

    def fails(**kwargs: Any) -> lifecycle.ExtendedInstance:
        calls.append(kwargs["profile"])
        raise LifecycleError("Chrome did not start")

    monkeypatch.setattr(lifecycle, "launch", fails)
    with pytest.raises(LifecycleError, match="Chrome did not start"):
        reuse_call(registry, FakeTime())
    assert calls == ["main"]


def test_a_reuse_enumerates_the_registry_only_to_find_the_holder(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The holder's entry is converted alone, not found again by a full read (#261).

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Makes every instance live.
        opened: Records the window.
        capsys: Captures the launch documents.
        monkeypatch: Counts registry enumerations and supervisor observations.
    """
    holder(capsys)
    for other in ("other-1", "other-2"):
        code, _, err = launch(capsys, "--temp", "--name", other)
        assert code == cli.EXIT_OK, err
    enumerations = CallCounter(lifecycle.read_instances)
    observations = CallCounter(lifecycle.supervisor_process.state)
    monkeypatch.setattr(lifecycle, "read_instances", enumerations)
    monkeypatch.setattr(lifecycle.supervisor_process, "state", observations)
    code, second, err = launch(capsys)
    assert code == cli.EXIT_OK, err
    assert second["reused"] is True
    # Two enumerations, each observing all three supervisors: the lookup
    # before the locks and the one under them. Then the holder's own entry.
    assert enumerations.calls == 2
    assert observations.calls == 2 * 3 + 1


def test_a_repeat_reuse_does_not_rewrite_the_registry_to_mark_it_shared(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: Opened,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A holder already shared is not saved again for the mark (#261).

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Makes every instance live.
        opened: Records the windows.
        capsys: Captures the launch documents.
        monkeypatch: Counts registry saves.
    """
    first = holder(capsys)
    saves = CallCounter(task_lease.save_registry)
    monkeypatch.setattr(task_lease, "save_registry", saves)
    counts: list[int] = []
    for _ in range(2):
        before = saves.calls
        code, document, err = launch(capsys)
        assert code == cli.EXIT_OK, err
        assert document["reused"] is True
        counts.append(saves.calls - before)
    assert entry(registry, first["name"])["shared"] is True
    # The first reuse writes the mark; the repeat makes every other save it
    # made (activity bookkeeping) and skips only that one.
    assert counts[0] - counts[1] == 1


@pytest.mark.parametrize(
    ("existing", "args", "expected_tab", "space", "raw"),
    [
        ("34", [], True, "X", "34"),
        ("34", ["--new-window"], False, "X", "34"),
        ("34", ["--workspace", "Y"], False, "Y", "35"),
        ("35", ["--workspace", "Y"], True, "Y", "35"),
        ("35", ["--workspace", "35"], True, "35", "35"),
    ],
)
def test_workspace_reuse(
    registry: str,
    browser_double: Launches,
    live: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    existing: str,
    args: list[str],
    expected_tab: bool,
    space: str,
    raw: str,
) -> None:
    """A reuse places its window on the requested OmniWM workspace.

    The settings name workspace X, whose raw name is 34. A background tab is
    used only when every window of the holder is already there; a new window
    is moved by its opaque id to the raw name, and the launch reports the name
    as requested.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Makes every instance live.
        monkeypatch: Replaces ``omniwmctl`` and the window opener.
        capsys: Captures the launch documents.
        existing: The raw workspace of the holder's window.
        args: Extra ``bt launch`` arguments.
        expected_tab: Whether the reuse opens a background tab.
        space: The workspace the launch reports.
        raw: The raw name the window must end on.
    """
    first = holder(capsys)
    wm = FakeOmniWM()
    kept = wm.add(first["pid"], existing)
    calls: list[bool] = []

    def open_page(port: int, url: str, *, tab: bool = False) -> str:
        calls.append(tab)
        if not tab:
            wm.add(first["pid"], "1")
        return NEW_TARGET

    monkeypatch.setattr(user_settings, "background_tabs_enabled", lambda: True)
    monkeypatch.setattr(user_settings, "launch_workspace", lambda: "X")
    monkeypatch.setattr(workspace.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(workspace, "_call", wm)
    monkeypatch.setattr(profile_reuse, "_open_window", open_page)
    code, document, err = launch(capsys, *args)
    assert code == cli.EXIT_OK, err
    assert document["workspace"] == space
    assert document["target"] == NEW_TARGET
    assert calls == [expected_tab]
    assert wm.raw_of(kept) == existing
    assert len(wm.windows) == (1 if expected_tab else 2)
    assert all(wm.raw_of(wid) == raw for wid in wm.windows if wid != kept)
    assert [move[1] for move in wm.moves] == ([] if expected_tab else [raw])
