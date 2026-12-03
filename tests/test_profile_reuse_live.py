"""Two visible launches into ``main`` share one real browser (#251).

Drives the CLI entry point against a real browser with the isolated registry
and profile root the suite gives every test, and a real keeper, so the last
step watches Windowless Close end the shared browser. The visible path runs
on the pinned headless shell, as ``test_main_profile_live.py`` does. Every
browser a test launches is stopped, also when the test fails.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import pytest
from idle_fixtures import registry as registry

from browser_tools import cli, lifecycle
from browser_tools.core.cdp_client import CDPClient, get_ws_url
from browser_tools.devtools_http import fetch_devtools_json
from browser_tools.process_utils import find_user_data_dir_processes, read_process_command

pytestmark = pytest.mark.live

#: Backgrounding flags the browser-tools skill passes on every headed launch.
BACKGROUNDING = [
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
]

#: Seconds the ticket allows from the last page closing to the browser ending.
GONE_WITHIN = 15.0


def run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    """Run one ``bt`` command through the CLI entry point.

    Args:
        capsys: Reads stdout and stderr.
        argv: The command line after ``bt``.

    Returns:
        The exit code, stdout and stderr.
    """
    capsys.readouterr()
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def launch(capsys: pytest.CaptureFixture[str], url: str) -> dict[str, Any]:
    """Run a visible ``bt launch`` with the backgrounding flags and one URL.

    Args:
        capsys: Captures the launch document.
        url: The page to open.

    Returns:
        The launch document.
    """
    code, out, err = run(capsys, ["launch", "--", *BACKGROUNDING, url])
    assert code == cli.EXIT_OK, err
    return json.loads(out)


def page_ids(port: int) -> set[str]:
    targets = fetch_devtools_json("127.0.0.1", port, "/json/list")
    return {target["id"] for target in targets if target.get("type") == "page"}


def window_of(port: int, target: str) -> int:
    """The id of the browser window that holds ``target``.

    Args:
        port: The browser's debugging port.
        target: The page's target id.

    Returns:
        The window id.
    """

    async def call() -> dict[str, Any]:
        client = CDPClient(ws_url=get_ws_url(port=port, target_type="browser"))
        await client.connect()
        try:
            return await client.send(
                "Browser.getWindowForTarget", params={"targetId": target}, timeout=10
            )
        finally:
            await client.close()

    return asyncio.run(call())["windowId"]


def browser_processes(user_data_dir: str) -> list[int]:
    """The browser processes (not helpers) that hold ``user_data_dir``.

    Args:
        user_data_dir: The profile directory.

    Returns:
        The browser process ids.
    """
    holders = find_user_data_dir_processes(user_data_dir)
    assert isinstance(holders, list), holders
    return [pid for pid in holders if "--type=" not in (read_process_command(pid) or "")]


def wait_for_pages(port: int, count: int) -> set[str]:
    """Wait until the browser shows ``count`` pages, and long enough for the keeper to see them.

    Args:
        port: The browser's debugging port.
        count: The number of pages to wait for.

    Returns:
        The page target ids.
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = page_ids(port)
        if len(found) == count:
            time.sleep(4.5)
            return found
        time.sleep(0.2)
    raise AssertionError(f"the browser never showed {count} pages")


def test_a_second_visible_launch_shares_the_first_browser(
    registry: str, real_keeper: None, capsys: pytest.CaptureFixture[str]
) -> None:
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    first: dict[str, Any] = {}
    try:
        first = launch(capsys, "about:blank")
        assert first["profile"] == "main"
        port = first["port"]
        (first_page,) = wait_for_pages(port, 1)

        second = launch(capsys, "about:blank#second")
        assert second["reused"] is True
        assert second["name"] == first["name"]
        assert second["pid"] == first["pid"]
        assert second["target"] in page_ids(port)
        assert second["target"] != first_page
        assert window_of(port, second["target"]) != window_of(port, first_page)
        assert [i.name for i in lifecycle.read_instances(registry)] == [first["name"]]
        assert browser_processes(first["user_data_dir"]) == [first["pid"]]
        wait_for_pages(port, 2)

        code, out, _ = run(capsys, ["status"])
        assert code == cli.EXIT_OK
        assert json.loads(out)[0]["shared"] is True

        code, _, err = run(capsys, ["stop", first["name"]])
        assert code == cli.EXIT_USAGE
        assert "--target" in err
        assert "--all" in err

        for page in (second["target"], first_page):
            code, _, err = run(capsys, ["stop", first["name"], "--target", page])
            assert code == cli.EXIT_OK, err

        deadline = time.monotonic() + GONE_WITHIN
        while lifecycle.instance_is_registered(first["name"], registry):
            assert time.monotonic() < deadline, "Windowless Close did not end the browser"
            time.sleep(0.2)
        assert lifecycle.process_running_state(first["pid"]) is False
    finally:
        if first and lifecycle.instance_is_registered(first["name"], registry):
            lifecycle.stop(first["name"], registry_path=registry)
