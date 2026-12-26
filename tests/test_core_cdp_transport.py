"""The core CDP client's transport: direct dialing and the connected flag."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from browser_tools.core.cdp_client import CDPClient as CoreCDPClient


class TestDirectTransport:
    """The client reaches only the address it was given, and knows a closing socket."""

    @pytest.mark.asyncio
    async def test_a_handshake_redirect_is_not_followed(self) -> None:
        from websockets.asyncio.server import serve
        from websockets.exceptions import InvalidStatus

        asked: list[str] = []
        accepted: list[str] = []

        def redirect(connection: Any, request: Any) -> Any:
            asked.append(request.path)
            response = connection.respond(302, "redirect refused")
            response.headers["Location"] = f"ws://127.0.0.1:{other_port}/elsewhere"
            return response

        async def other(ws: Any) -> None:
            accepted.append("other")

        async def unused(ws: Any) -> None:
            accepted.append("first")

        async with (
            serve(other, "127.0.0.1", 0) as elsewhere,
            serve(unused, "127.0.0.1", 0, process_request=redirect) as server,
        ):
            other_port = elsewhere.sockets[0].getsockname()[1]
            port = server.sockets[0].getsockname()[1]
            client = CoreCDPClient(ws_url=f"ws://127.0.0.1:{port}/devtools/browser/x")
            with pytest.raises(InvalidStatus):
                await client.connect()
        assert asked == ["/devtools/browser/x"]
        assert accepted == []
        assert client.connected is False

    def test_a_proxy_from_the_environment_is_not_used(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from browser_tools.core import cdp_client

        seen: dict[str, Any] = {}

        class Recording:
            def __init__(self, uri: str, **kwargs: Any) -> None:
                seen.update(kwargs, uri=uri)

            def __await__(self) -> Any:
                async def nothing() -> None:
                    raise ConnectionRefusedError

                return nothing().__await__()

        monkeypatch.setattr(cdp_client, "DirectConnect", Recording)
        client = CoreCDPClient(ws_url="ws://127.0.0.1:9/devtools/browser/x")
        with pytest.raises(ConnectionRefusedError):
            asyncio.run(client.connect())
        assert seen["proxy"] is None

    def test_a_closing_socket_is_not_connected(self) -> None:
        from types import SimpleNamespace

        from websockets.protocol import State

        client = CoreCDPClient(ws_url="ws://127.0.0.1:9/devtools/browser/x")
        client._connected = True  # pyright: ignore[reportPrivateUsage]
        client._ws = SimpleNamespace(state=State.OPEN)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
        assert client.connected is True
        client._ws = SimpleNamespace(state=State.CLOSING)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
        assert client.connected is False
