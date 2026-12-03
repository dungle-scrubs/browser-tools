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

import asyncio
import os
import signal
from pathlib import Path
from typing import Any

import pytest
from idle_fixtures import registry as registry

from browser_tools import lifecycle, process_utils
from browser_tools.core.cdp_client import CDPClient, get_ws_url_async

#: A persistent cookie: it has an expiry, so Chrome keeps it across restarts.
COOKIE = {
    "name": "bt-graceful-stop",
    "value": "persisted",
    "domain": "graceful-stop.test",
    "path": "/",
    "expires": 2000000000,
}


async def _browser_call(port: int, method: str, params: dict[str, Any] | None = None) -> dict:
    """Send one command on the browser target.

    Args:
        port: The browser's debugging port.
        method: The CDP method.
        params: The method's parameters.

    Returns:
        The command's result.
    """
    browser_ws = await get_ws_url_async(port=port, target_type="browser")
    async with CDPClient(ws_url=browser_ws) as cdp:
        return await cdp.send(method=method, params=params, timeout=10.0)


def _saved_cookies(port: int) -> list[tuple[str, str]]:
    """The test cookie's name and value pairs the browser holds.

    Args:
        port: The browser's debugging port.

    Returns:
        Every cookie on the test domain, as name and value pairs.
    """
    result = asyncio.run(_browser_call(port, "Storage.getCookies"))
    return [
        (cookie["name"], cookie["value"])
        for cookie in result.get("cookies", [])
        if cookie.get("domain") == COOKIE["domain"]
    ]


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
        asyncio.run(_browser_call(first.port, "Storage.setCookies", {"cookies": [COOKIE]}))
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
        assert _saved_cookies(second.port) == [(COOKIE["name"], COOKIE["value"])]
    finally:
        for instance in launched:
            if lifecycle.instance_is_registered(instance.name, registry):
                lifecycle.stop(instance.name, registry_path=registry)
