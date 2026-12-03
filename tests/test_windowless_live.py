"""Windowless Close against a real headless Chrome and a real keeper (#249).

Each test closes the instance's only page over CDP and watches what the keeper
does. Every browser a test launches is stopped, also when the test fails.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import pytest
from idle_fixtures import registry as registry

from browser_tools import lifecycle
from browser_tools.core.cdp_client import CDPClient, get_ws_url
from browser_tools.devtools_http import fetch_devtools_json

pytestmark = pytest.mark.live

#: Seconds the ticket allows from the last page closing to the instance being
#: gone: ten seconds of zero reads, the two-second read interval, and the
#: graceful stop.
GONE_WITHIN = 15.0


def require_chrome() -> None:
    # The live tests need a Chrome outside an application bundle.
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )


def pages(port: int) -> list[dict[str, Any]]:
    """Read the instance's page targets.

    Args:
        port: The instance's DevTools port.

    Returns:
        The ``/json/list`` entries whose type is ``page``.
    """
    targets = fetch_devtools_json("127.0.0.1", port, "/json/list")
    return [target for target in targets if target.get("type") == "page"]


def wait_for_a_page(port: int) -> str:
    """Wait until the instance shows a page, so the keeper's watch can arm.

    Args:
        port: The instance's DevTools port.

    Returns:
        The page's target ID.
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = pages(port)
        if found:
            # Two read intervals, so the keeper has seen the page.
            time.sleep(4.5)
            return found[0]["id"]
        time.sleep(0.2)
    raise AssertionError("the instance never showed a page")


def browser_call(port: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Send one browser-level CDP command.

    Args:
        port: The instance's DevTools port.
        method: The CDP method.
        params: Its parameters.

    Returns:
        The command's result.
    """

    async def call() -> dict[str, Any]:
        client = CDPClient(ws_url=get_ws_url(port=port, target_type="browser"))
        await client.connect()
        try:
            return await client.send(method, params=params, timeout=10)
        finally:
            await client.close()

    return asyncio.run(call())


def gone_within(instance: lifecycle.ExtendedInstance, registry: str, seconds: float) -> bool:
    """Wait for the instance to leave the registry.

    Args:
        instance: The instance to watch.
        registry: The registry that holds it.
        seconds: How long to wait.

    Returns:
        True when the instance was unregistered in time.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not lifecycle.instance_is_registered(instance.name, registry):
            return True
        time.sleep(0.2)
    return False


def launch(name: str, registry: str) -> lifecycle.ExtendedInstance:
    """Launch a headless Chrome with one page.

    Args:
        name: The instance name.
        registry: The isolated registry.

    Returns:
        The launched instance.
    """
    return lifecycle.launch(
        name=name, headless=True, registry_path=registry, browser_args=["about:blank"]
    )


def stop_if_registered(instance: lifecycle.ExtendedInstance, registry: str) -> None:
    # Cleanup for a test that failed before the keeper closed the instance.
    if lifecycle.instance_is_registered(instance.name, registry):
        lifecycle.stop(instance.name, registry_path=registry)


@pytest.mark.parametrize("retained", [False, True], ids=["auto", "retained"])
def test_closing_the_only_page_closes_the_instance(
    registry: str, real_keeper: None, retained: bool
) -> None:
    require_chrome()
    instance = launch("windowless-live", registry)
    try:
        if retained:
            lifecycle.retain(instance.name, registry_path=registry)
        target = wait_for_a_page(instance.port)
        browser_call(instance.port, "Target.closeTarget", {"targetId": target})
        assert gone_within(instance, registry, GONE_WITHIN)
        assert lifecycle.process_running_state(instance.pid) is False
    finally:
        stop_if_registered(instance, registry)


def test_a_page_reopened_within_five_seconds_keeps_the_instance(
    registry: str, real_keeper: None
) -> None:
    require_chrome()
    instance = launch("windowless-reopen", registry)
    try:
        target = wait_for_a_page(instance.port)
        browser_call(instance.port, "Target.closeTarget", {"targetId": target})
        time.sleep(3)
        browser_call(instance.port, "Target.createTarget", {"url": "about:blank"})
        assert not gone_within(instance, registry, GONE_WITHIN)
        assert lifecycle.instance_is_live(instance)
        assert lifecycle.status(instance.name, registry)[0]["lease"]["state"] == "auto"
    finally:
        stop_if_registered(instance, registry)
