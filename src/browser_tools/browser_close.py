"""Ask a browser to close itself over CDP, the first step of every graceful stop.

A leaf: it imports nothing above ``core``, so ``lifecycle`` can import it at
the top. Chrome writes its cookie store only on a clean exit (#248), so every
stop asks for one before any signal.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

#: Seconds to wait for Chrome to answer ``Browser.close`` once it is written.
#: The bound keeps a wedged browser from holding the stop forever. A written
#: request that got no answer still counts as sent, so the stop gives the
#: browser its full exit wait before any signal (#248).
CLOSE_REQUEST_TIMEOUT = 5.0

#: Seconds to find the browser's DevTools WebSocket and open it. The stop
#: holds the registry lock throughout, and the WebSocket library's own
#: handshake default is 10 seconds, so connecting gets a bound of its own
#: (#276). A connect that runs out sends nothing, and the stop goes straight
#: to the signals.
CONNECT_TIMEOUT = 3.0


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
        takes none of that wait. None when no connection was made within
        :data:`CONNECT_TIMEOUT` seconds, the write failed, or Chrome refused
        the command.
    """

    async def _close() -> float | None:
        from .core.cdp_client import CDPClient, get_ws_url_async

        async with contextlib.AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    browser_ws = await get_ws_url_async(port=port, target_type="browser")
                    cdp = await stack.enter_async_context(CDPClient(ws_url=browser_ws))
            except TimeoutError:
                return None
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

    # Not asyncio.run: it joins the worker thread the URL lookup runs on, and
    # a lookup that ran out of time would hold the stop until urllib gives up.
    # Closing the loop leaves that thread to finish on its own.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_close())
    except Exception:
        return None
    finally:
        loop.close()
