"""A stopped browser keeps its logins (#248).

``stop`` sends ``Browser.close`` and then waits for Chrome to exit on its own.
Chrome writes its cookie store while it shuts down, so a signal sent straight
after the close used to kill it mid-write and the login was gone on the next
launch. This test drives a real headless Chrome on a named profile.

Whether the cookie is lost depends on how soon the signal lands, so the cookie
alone can pass on the old code when the stop happens to be slow. The test also
records every signal ``stop`` sends to the browser's processes: a browser that
exits after ``Browser.close`` gets none, and the old code always sent SIGTERM.
"""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest
from browser_teardown import stop_or_kill
from idle_fixtures import registry as registry
from live_cookies import persistent_cookie, saved_cookies, set_cookie

from browser_tools import lifecycle, process_utils

#: A persistent cookie: it has an expiry, so Chrome keeps it across restarts.
COOKIE = persistent_cookie("bt-graceful-stop", "graceful-stop.test")


@pytest.mark.live
def test_a_cookie_set_just_before_stop_survives_a_relaunch(
    registry: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    launched: list[lifecycle.ExtendedInstance] = []
    try:
        first = lifecycle.launch(
            name="graceful-first",
            profile="graceful",
            headless=True,
            registry_path=registry,
            browser_args=["about:blank"],
        )
        launched.append(first)
        set_cookie(first.port, COOKIE)
        browser_pids = process_utils.find_user_data_dir_processes(first.user_data_dir)
        assert isinstance(browser_pids, list) and first.pid in browser_pids
        real_kill = os.kill
        signalled: list[tuple[int, int]] = []

        def recording_kill(pid: int, sig: int) -> None:
            if pid in browser_pids and sig in (signal.SIGTERM, signal.SIGKILL):
                signalled.append((pid, sig))
            real_kill(pid, sig)

        with monkeypatch.context() as patches:
            patches.setattr(os, "kill", recording_kill)
            lifecycle.stop(first.name, registry_path=registry)

        assert signalled == []

        assert lifecycle.process_running_state(first.pid) is False
        assert not os.path.lexists(Path(first.user_data_dir) / "SingletonLock")

        second = lifecycle.launch(
            name="graceful-second",
            profile="graceful",
            headless=True,
            registry_path=registry,
            browser_args=["about:blank"],
        )
        launched.append(second)
        assert saved_cookies(second.port, COOKIE["domain"]) == [(COOKIE["name"], COOKIE["value"])]
    finally:
        for instance in launched:
            if lifecycle.instance_is_registered(instance.name, registry):
                stop_or_kill(instance, registry)
