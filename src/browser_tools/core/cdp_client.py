# Vendored from chrome-agent v0.5.7 (https://github.com/captivus/chrome-agent).
# Copyright (c) 2026 Corey Gallon.
# SPDX-License-Identifier: MIT
# See /NOTICE for the full vendoring notice.

"""Async CDP client over WebSocket.

Provides direct Chrome DevTools Protocol access without Playwright.
Connects to Chrome's CDP WebSocket endpoint, sends commands with
message ID correlation, dispatches events to registered callbacks,
and supports CDP session multiplexing.
"""

import asyncio
import contextlib
import json
import logging
import urllib.request
from collections import defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from .errors import CDPError

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection

logger = logging.getLogger(__name__)

# 50 MB -- screenshots and screencast frames can be multi-megabyte base64
_MAX_MESSAGE_SIZE = 50 * 1024 * 1024


class DirectConnect(connect):
    """A WebSocket connect that reaches only the address it was given.

    No proxy from the environment is used and no handshake redirect is
    followed; neither is the caller's to remember.
    """

    def __init__(self, uri: str, **kwargs: Any) -> None:
        """Dial ``uri`` directly.

        Args:
            uri: The WebSocket address.
            **kwargs: Passed to ``websockets`` unchanged, except ``proxy``,
                which is always off.

        Raises:
            InvalidURI: ``uri`` is not a WebSocket address.
            ValueError: Part of the address or an option's value is invalid,
                or the options contradict each other or the address, as
                ``websockets`` reports it.
        """
        kwargs["proxy"] = None
        super().__init__(uri, **kwargs)

    def process_redirect(self, exc: Exception) -> Exception:
        """Refuse a handshake redirect.

        A redirect must not turn a validated loopback address into another one.

        Args:
            exc: The handshake failure that carries the redirect.

        Returns:
            The same failure, so the connect ends instead of following it.
        """
        return exc


class CDPClient:
    """Async CDP client over WebSocket.

    Usage:
        async with CDPClient(ws_url="ws://localhost:9222/devtools/page/...") as cdp:
            result = await cdp.send(method="Page.navigate", params={"url": "https://example.com"})
            cdp.on(event="Page.loadEventFired", callback=my_handler)
    """

    def __init__(self, ws_url: str) -> None:
        self._ws_url = ws_url
        self._ws: ClientConnection | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._event_handlers: dict[
            str, list[tuple[Callable[[dict[str, Any]], None], str | None]]
        ] = defaultdict(list)
        self._recv_task: asyncio.Task[None] | None = None
        self._connected = False

    @property
    def ws_url(self) -> str:
        """The WebSocket address this client dials."""
        return self._ws_url

    @property
    def connected(self) -> bool:
        """Whether the connection is open: not dropped, and not closing."""
        return (
            self._connected
            and self._ws is not None
            and self._ws.state is State.OPEN
        )

    async def connect(self) -> None:
        """Establish WebSocket connection and start receive loop.

        The address is dialed directly: no proxy from the environment, and no
        redirect followed, so the peer is the address that was asked.
        """
        self._ws = await DirectConnect(
            self._ws_url,
            max_size=_MAX_MESSAGE_SIZE,
        )
        self._connected = True
        self._recv_task = asyncio.create_task(self._recv_loop())
        logger.info("Connected to %s", self._ws_url)

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a CDP command and await the response.

        ``timeout`` bounds the wait in seconds. It defaults to no bound, so a
        caller that does not ask for one blocks until Chrome answers or the
        socket closes. The bound belongs here rather than in a ``wait_for``
        around this call, because only this scope knows ``msg_id``: a caller
        that gives up outside has no way to retire the pending entry, and the
        stale entry is what a late response later trips over.

        Raises CDPError for protocol errors.
        Raises ConnectionError if not connected or connection lost.
        Raises TimeoutError when ``timeout`` elapses first.

        Args:
            method: The CDP method to call.
            params: The method's parameters, or None for none.
            session_id: The CDP session to address, or None for the browser.
            timeout: Seconds to wait for the response, or None for no bound.
        """
        if not self._connected:
            raise ConnectionError("Not connected to CDP WebSocket")

        self._next_id += 1
        msg_id = self._next_id
        message: dict[str, Any] = {"id": msg_id, "method": method}
        if params is not None:
            message["params"] = params
        if session_id is not None:
            message["sessionId"] = session_id

        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_event_loop().create_future()
        )
        self._pending[msg_id] = future

        try:
            ws = cast("ClientConnection", self._ws)
            await ws.send(json.dumps(message))
        except Exception as exc:
            self._pending.pop(msg_id, None)
            self._connected = False
            raise ConnectionError(f"Failed to send CDP command: {exc}") from exc

        try:
            if timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout=timeout)
        except (TimeoutError, asyncio.CancelledError):
            # Retire the entry so a late response is dropped in the receive
            # loop rather than found and delivered to a future nobody awaits.
            self._pending.pop(msg_id, None)
            raise

    def on(
        self,
        event: str,
        callback: Callable[[dict[str, Any]], None],
        session_id: str | None = None,
    ) -> None:
        """Register a callback for a CDP event.

        If session_id is provided, the callback fires only for events
        from that session. If None, fires for all sessions.

        Args:
            event: The CDP event name to listen for.
            callback: The handler invoked with the event's parameters.
            session_id: The session to filter on, or None for every session.
        """
        self._event_handlers[event].append((callback, session_id))

    def off(self, event: str, callback: Callable[[dict[str, Any]], None]) -> None:
        """Remove a previously registered event callback.

        Silent no-op if the callback is not registered.

        Args:
            event: The CDP event name to stop listening to.
            callback: The handler to remove.
        """
        self._event_handlers[event] = [
            (cb, sid) for (cb, sid) in self._event_handlers[event]
            if cb is not callback
        ]

    async def close(self) -> None:
        """Close the WebSocket connection and clean up."""
        self._connected = False
        if self._ws:
            await self._ws.close()
        if self._recv_task:
            with contextlib.suppress(Exception):
                await self._recv_task
        logger.info("Disconnected from %s", self._ws_url)

    async def __aenter__(self) -> "CDPClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def _recv_loop(self) -> None:
        """Background loop that receives and dispatches WebSocket messages."""
        ws = cast("ClientConnection", self._ws)
        try:
            async for raw in ws:
                msg = json.loads(raw)

                if "id" in msg and msg["id"] in self._pending:
                    future = self._pending.pop(msg["id"])
                    if future.done():
                        # The waiter was cancelled or timed out. Setting a
                        # result here raises InvalidStateError, which this
                        # loop's own handler would answer by exiting, taking
                        # the connection down with it.
                        continue
                    if "error" in msg:
                        err = msg["error"]
                        future.set_exception(
                            CDPError(
                                code=err.get("code", -1),
                                message=err.get("message", "Unknown CDP error"),
                            )
                        )
                    else:
                        future.set_result(msg.get("result", {}))

                elif "method" in msg:
                    event_name = msg["method"]
                    event_params = msg.get("params", {})
                    event_session = msg.get("sessionId")
                    for callback, filter_session in self._event_handlers.get(event_name, []):
                        if filter_session is None or filter_session == event_session:
                            callback(event_params)

        except ConnectionClosed:
            logger.info("WebSocket connection closed")
        except Exception as exc:
            logger.error("Unexpected error in receive loop: %s", exc)

        # Connection lost or closed -- fail all pending futures
        self._connected = False
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ConnectionError("WebSocket connection closed"))
        self._pending.clear()


def get_targets(port: int = 9222) -> list[dict[str, Any]]:
    """Query Chrome's /json endpoint for available targets.

    Returns a list of target dicts, each with 'type', 'url', 'title',
    'webSocketDebuggerUrl', etc.

    Uses stdlib urllib. Synchronous.
    Raises ConnectionError if no browser is listening on the port.

    Args:
        port: The CDP port of the browser to query.
    """
    try:
        req = urllib.request.Request(f"http://localhost:{port}/json")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return json.loads(resp.read())
    except Exception as exc:
        raise ConnectionError(
            f"No browser listening on port {port}. "
            f"Start one with: bt launch"
        ) from exc


def get_ws_url(port: int = 9222, target_type: str = "page") -> str:
    """Get the WebSocket debugger URL for the first target of the given type.

    For target_type="browser", queries /json/version for the browser-level
    WebSocket URL. For any other type (default "page"), queries /json and
    finds the first target matching that type.

    Raises ConnectionError if no browser is listening on the port.
    Raises RuntimeError if no matching target is found.

    Args:
        port: The CDP port of the browser to query.
        target_type: "browser" for the browser-level endpoint, or the
            ``/json`` target type to match, such as "page".
    """
    if target_type == "browser":
        try:
            req = urllib.request.Request(f"http://localhost:{port}/json/version")
            with urllib.request.urlopen(req, timeout=2) as resp:
                data = json.loads(resp.read())
                return data["webSocketDebuggerUrl"]
        except Exception as exc:
            raise ConnectionError(
                f"No browser listening on port {port}. "
                f"Start one with: bt launch"
            ) from exc

    targets = get_targets(port=port)
    for target in targets:
        if target.get("type") == target_type:
            ws_url = target.get("webSocketDebuggerUrl")
            if ws_url:
                return ws_url
    raise RuntimeError(f"No '{target_type}' target found on port {port}")


async def get_ws_url_async(port: int = 9222, target_type: str = "page") -> str:
    """Awaitable :func:`get_ws_url`, for callers on an event loop.

    Discovery is stdlib urllib over HTTP: synchronous, and as slow as Chrome
    is to answer. Called directly from a coroutine it parks the loop's only
    thread, stalling every other coroutine and timer for the duration. This
    runs it on a worker thread instead. Same arguments, same return, same
    exceptions.

    Args:
        port: The CDP port of the browser to query.
        target_type: "browser" for the browser-level endpoint, or the
            ``/json`` target type to match, such as "page".
    """
    return await asyncio.to_thread(get_ws_url, port=port, target_type=target_type)
