"""Ask a browser to close itself over CDP, the first step of every graceful stop.

A leaf: it imports nothing above ``core``, so ``lifecycle`` can import it at
the top. Chrome writes its cookie store only on a clean exit (#248), so every
stop asks for one before any signal.
"""

from __future__ import annotations

import asyncio
import time

#: Seconds to wait for Chrome to answer ``Browser.close`` once it is written.
#: The bound keeps a wedged browser from holding the stop forever. A written
#: request that got no answer still counts as sent, so the stop gives the
#: browser its full exit wait before any signal (#248).
CLOSE_REQUEST_TIMEOUT = 5.0


def try_cdp_browser_close(port: int) -> float | None:
    """Best-effort graceful ``Browser.close`` over CDP (never raises).

    Args:
        port: The browser's debugging port.

    Returns:
        The ``time.monotonic()`` reading taken as the request was written,
        when it reached the browser: Chrome answered, the connection closed
        while the answer was pending (how Chrome acknowledges a close it is
        carrying out), or no answer came within :data:`CLOSE_REQUEST_TIMEOUT`
        seconds. The caller measures the exit wait from it, so connecting
        takes none of that wait. None when no connection was made, the write
        failed, or Chrome refused the command.
    """

    async def _close() -> float | None:
        from .core.cdp_client import CDPClient, get_ws_url_async

        browser_ws = await get_ws_url_async(port=port, target_type="browser")
        async with CDPClient(ws_url=browser_ws) as cdp:
            written = time.monotonic()
            try:
                await cdp.send(method="Browser.close", timeout=CLOSE_REQUEST_TIMEOUT)
            except TimeoutError:
                # Written but unanswered: the exit wait still applies.
                return written
            except ConnectionError as exc:
                # A failed write carries its cause; a socket that closed
                # after the write does not.
                return written if exc.__cause__ is None else None
            return written

    try:
        return asyncio.run(_close())
    except Exception:
        return None
