"""``cdp_call`` maps every failure to one ``CdpToolError`` carrying the tool's label."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_tools.cdp_calls import CdpToolError, cdp_call
from browser_tools.cdp_client import CDPError


def _client_failing_with(error: Exception) -> MagicMock:
    """A connected CDP client whose every send raises ``error``.

    Args:
        error: What ``send`` raises.

    Returns:
        The client.
    """
    cdp = MagicMock()
    cdp.connected = True
    cdp.send = AsyncMock(side_effect=error)
    return cdp


@pytest.mark.asyncio
async def test_cdp_call_wraps_protocol_failure_with_label() -> None:
    """A CDP protocol error becomes CdpToolError('<label> failed: <cause>')."""
    cdp = _client_failing_with(CDPError("websocket closed"))

    with pytest.raises(CdpToolError) as exc_info:
        await cdp_call(cdp, "Runtime.evaluate", {"expression": "1"}, label="get_text")

    # str() is what call_tool feeds to make_error, so it must match the prior
    # hand-written "get_text failed: <cause>" wording exactly.
    assert str(exc_info.value) == "get_text failed: websocket closed"


@pytest.mark.asyncio
async def test_cdp_call_wraps_unexpected_failure_with_label() -> None:
    """An unexpected (non-CDP) error becomes CdpToolError('<label> failed')."""
    cdp = _client_failing_with(RuntimeError("kaboom"))

    with pytest.raises(CdpToolError) as exc_info:
        await cdp_call(cdp, "Runtime.evaluate", None, label="wait_idle")

    assert str(exc_info.value) == "wait_idle failed"
