"""CDP cookie helpers the live login tests share (#248, #250).

A live test sets a persistent cookie on the browser target, stops the
browser, relaunches it on the same profile and reads the cookie back. Values
stay inside the test: the helpers return them for comparison, never print.
"""

from __future__ import annotations

import asyncio
from typing import Any

from browser_tools.core.cdp_client import CDPClient, get_ws_url_async


def persistent_cookie(name: str, domain: str) -> dict[str, Any]:
    """A cookie with an expiry, so Chrome keeps it across restarts.

    Args:
        name: The cookie's name.
        domain: The cookie's domain.

    Returns:
        The cookie, in ``Storage.setCookies`` form.
    """
    return {
        "name": name,
        "value": "persisted",
        "domain": domain,
        "path": "/",
        "expires": 2000000000,
    }


async def browser_call(port: int, method: str, params: dict[str, Any] | None = None) -> dict:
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


def set_cookie(port: int, cookie: dict[str, Any]) -> None:
    """Set one cookie in the browser's cookie store.

    Args:
        port: The browser's debugging port.
        cookie: The cookie, in ``Storage.setCookies`` form.
    """
    asyncio.run(browser_call(port, "Storage.setCookies", {"cookies": [cookie]}))


def saved_cookies(port: int, domain: str) -> list[tuple[str, str]]:
    """The name and value pairs of every cookie the browser holds on ``domain``.

    Args:
        port: The browser's debugging port.
        domain: The cookie domain to read.

    Returns:
        Every cookie on that domain, as name and value pairs.
    """
    result = asyncio.run(browser_call(port, "Storage.getCookies"))
    return [
        (cookie["name"], cookie["value"])
        for cookie in result.get("cookies", [])
        if cookie.get("domain") == domain
    ]
