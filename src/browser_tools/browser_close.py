"""Ask a browser to close itself over CDP, the first step of every graceful stop.

A leaf: it imports nothing above ``core``, so ``lifecycle`` can import it at
the top. Chrome writes its cookie store only on a clean exit (#248), so every
stop asks for one before any signal.
"""

from __future__ import annotations

import asyncio

#: Seconds to wait for Chrome to answer ``Browser.close``. Chrome answers
#: before it starts shutting down, so a browser silent this long is wedged:
#: the stop moves on to signals rather than wait on it forever.
CLOSE_REQUEST_TIMEOUT = 5.0


def try_cdp_browser_close(port: int) -> bool:
    """Best-effort graceful ``Browser.close`` over CDP (never raises).

    Args:
        port: The browser's debugging port.

    Returns:
        True when the command reached the browser: it answered, or the
        connection closed while the answer was pending, which is how Chrome
        acknowledges a close it is carrying out. False when no connection was
        made, the write failed, Chrome refused the command, or no answer came
        within :data:`CLOSE_REQUEST_TIMEOUT` seconds.
    """

    async def _close() -> bool:
        from .core.cdp_client import CDPClient, get_ws_url_async

        browser_ws = await get_ws_url_async(port=port, target_type="browser")
        async with CDPClient(ws_url=browser_ws) as cdp:
            try:
                await cdp.send(method="Browser.close", timeout=CLOSE_REQUEST_TIMEOUT)
            except ConnectionError as exc:
                # A failed write carries its cause; a socket that closed
                # after the write does not.
                return exc.__cause__ is None
            return True

    try:
        return asyncio.run(_close())
    except Exception:
        return False
