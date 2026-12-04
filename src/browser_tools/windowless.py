"""Windowless Close: notice a Chrome instance that has no page left.

A person who closes an agent's last browser window leaves Chrome running with
no window, in the Dock, until something stops it. The keeper closes such an
instance once it has shown a page and then had no page target for
:data:`CLOSE_AFTER` seconds.

The watch reads the instance's loopback DevTools target list. That read is
not Activity: it neither starts nor refreshes the idle countdown. This module
holds only the observation state; claiming the close and stopping the browser
stay with the keeper in ``task_lease``.
"""

from __future__ import annotations

import http.client
import time
from collections.abc import Callable
from typing import Any

from .devtools_http import fetch_devtools_json

#: Seconds between two reads of the target list. One second, not two: the
#: first zero read comes up to one interval after the last page closed, and
#: that delay is part of every Windowless Close (#276).
POLL_INTERVAL = 1.0

#: Seconds one read may take. The keeper ticks four times a second, so a
#: wedged browser must not hold a tick for long.
READ_TIMEOUT = 1.0

#: Seconds of reads that all counted zero pages before the close is due.
CLOSE_AFTER = 10.0

#: The DevTools read the watch makes: host, port, path and timeout.
Fetch = Callable[..., Any]


class WindowlessWatch:
    """Track whether one Chrome instance has been without a page long enough.

    The watch arms on the first read that counts a page, so a browser that
    has not opened its first window yet is never closed. A watch started
    armed is for a keeper restarted on a browser that is already running
    (#273): it is not waiting for a first window, so a browser with no page
    closes after :data:`CLOSE_AFTER` seconds. A read that fails counts as
    nothing: it neither starts nor extends the run of zero reads.
    """

    def __init__(
        self,
        port: int,
        *,
        fetch: Fetch = fetch_devtools_json,
        clock: Callable[[], float] = time.monotonic,
        armed: bool = False,
    ) -> None:
        """Watch the instance listening on ``port``.

        Args:
            port: The instance's DevTools port on ``127.0.0.1``.
            fetch: Reads one DevTools JSON document; a seam for tests.
            clock: A monotonic clock in seconds; a seam for tests.
            armed: Whether the watch is armed before it has counted a page.
        """
        self._port = port
        self._fetch = fetch
        self._clock = clock
        self._next_read: float | None = None
        self._armed = armed
        self._zero_since: float | None = None

    def due(self) -> bool:
        """Read the target list if a read is due, and say whether to close.

        Reads once every :data:`POLL_INTERVAL` seconds on a fixed schedule; a
        call before the next read is due reads nothing and returns False. The
        schedule restarts at the first zero read, and a late call does not
        move it, so a run of zero reads is due at the first call at least
        :data:`CLOSE_AFTER` seconds after it started, however late each call
        came (#276).

        Returns:
            True when this call's read counted zero pages, the watch is
            armed, and the run of zero reads has lasted at least
            :data:`CLOSE_AFTER` seconds.
        """
        now = self._clock()
        if self._next_read is not None and now < self._next_read:
            return False
        slot = self._next_read
        if slot is None or now - slot >= POLL_INTERVAL:
            slot = now  # more than a whole interval behind: restart the schedule
        self._next_read = slot + POLL_INTERVAL
        pages = self._count_pages()
        if pages is None:
            return False
        if pages:
            self._armed = True
            self._zero_since = None
            return False
        if not self._armed:
            return False
        if self._zero_since is None:
            self._zero_since = now
            self._next_read = now + POLL_INTERVAL
        return now - self._zero_since >= CLOSE_AFTER

    def _count_pages(self) -> int | None:
        """Count the page targets, or None when the read failed.

        Returns:
            The number of targets whose type is ``page``, or None when the
            browser did not answer with a target list.
        """
        try:
            targets = self._fetch("127.0.0.1", self._port, "/json/list", timeout=READ_TIMEOUT)
        except (OSError, ValueError, http.client.HTTPException):
            # HTTPException covers a body cut short (IncompleteRead) and a
            # reply that is not HTTP (BadStatusLine); neither is an OSError,
            # and letting one escape would end the keeper.
            return None
        if not isinstance(targets, list):
            return None
        return sum(
            1
            for target in targets  # pyright: ignore[reportUnknownVariableType]
            if isinstance(target, dict) and target.get("type") == "page"  # pyright: ignore[reportUnknownMemberType]
        )
