"""The flipped native snapshot/UID backend on the CDP handler (ticket #41).

These prove that ``CDPHandler``'s native path -- the default backend for
``snapshot`` / ``click`` / ``fill`` after the RFC-01 Phase 2 flip -- drives
the #39 reader and #40 interactor over a CDP ``send``. ``snapshot`` returns the
tree as text, and ``click`` and ``fill`` return confirmation text.
No browser, no daemon: a fake async
``send`` serves recorded CDP results, exactly as the native modules' own unit
tests do.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

import pytest

from browser_tools.cdp_handler import CDPHandler
from browser_tools.lifecycle import LifecycleError


def _ax(
    node_id: str,
    role: str,
    name: str = "",
    *,
    children: list[str] | None = None,
    backend: int | None = None,
) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "nodeId": node_id,
        "role": {"type": "role", "value": role},
        "name": {"type": "computedString", "value": name},
        "childIds": children or [],
        "ignored": False,
    }
    if backend is not None:
        raw["backendDOMNodeId"] = backend
    return raw


LOADER_ID = "D0C0FFEE1234ABCDEF0123456789ABCD"

_FORM_TREE = {
    "nodes": [
        _ax("1", "RootWebArea", "Form", children=["2"], backend=1),
        _ax("2", "button", "Submit", backend=50),
    ]
}


class _FakeCdpClient:
    """An async CDP ``send`` serving recorded results for the native path."""

    connected = True

    def __init__(self) -> None:
        self.methods: list[str] = []

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.methods.append(method)
        if method == "Accessibility.getFullAXTree":
            return _FORM_TREE
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "TOP", "loaderId": LOADER_ID}}}
        if method == "DOM.describeNode":
            return {"node": {"nodeType": 1}}
        if method == "DOM.getBoxModel":
            return {"model": {"content": [10, 10, 20, 10, 20, 20, 10, 20]}}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-1"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"value": "typed-value"}}
        return {}


def _handler_with_fake_client() -> tuple[CDPHandler, _FakeCdpClient]:
    handler = CDPHandler(browser_url=None)
    fake = _FakeCdpClient()
    handler._rt._cdp_client = fake
    return handler, fake


@pytest.mark.asyncio
async def test_native_snapshot_returns_uid_tagged_tree() -> None:
    handler, fake = _handler_with_fake_client()
    text = await handler._snapshot_tree()
    assert "[uid=" in text
    assert 'button "Submit"' in text
    # The stitched read enabled Accessibility and probed frames.
    assert "Accessibility.enable" in fake.methods
    assert "Page.getFrameTree" in fake.methods


@pytest.mark.asyncio
async def test_native_click_resolves_snapshot_uid_and_dispatches_mouse() -> None:
    handler, fake = _handler_with_fake_client()
    await handler._snapshot_tree()
    # The button is the second node in document order: uid "<gen>-2".
    snapshot = handler._native_reader.current
    assert snapshot is not None
    button = next(n for n in snapshot.visible_nodes() if n.role == "button")
    text = await handler._interact("click", button.uid)
    assert "Input.dispatchMouseEvent" in fake.methods
    assert text == f"Clicked uid={button.uid} at (15, 15)."


@pytest.mark.asyncio
async def test_native_fill_sets_value_and_reports_it() -> None:
    handler, fake = _handler_with_fake_client()
    await handler._snapshot_tree()
    current = handler._native_reader.current
    assert current is not None
    button = next(n for n in current.visible_nodes() if n.role == "button")
    text = await handler._interact("fill", button.uid, "hello")
    assert "Runtime.callFunctionOn" in fake.methods
    assert text == f"Filled uid={button.uid} (value now 'typed-value')."


@pytest.mark.asyncio
async def test_native_interaction_without_uid_is_refused() -> None:
    handler, _ = _handler_with_fake_client()
    with pytest.raises(LifecycleError, match="E008: 'click' requires --uid UID"):
        await handler._interact("click", " ")


@pytest.mark.asyncio
async def test_a_uid_from_another_document_is_refused() -> None:
    handler, _ = _handler_with_fake_client()
    await handler._snapshot_tree()
    # A UID carrying another document's token is refused on its own evidence.
    with pytest.raises(LifecycleError, match="previous document"):
        await handler._interact("click", "0THERDOC5678-1")


@pytest.mark.asyncio
async def test_native_errors_when_cdp_unavailable() -> None:
    handler = CDPHandler(browser_url=None)
    with pytest.raises(LifecycleError, match="CDP client not connected"):
        await handler._interact("click", "AB-1")
    with pytest.raises(LifecycleError, match="CDP client not connected"):
        await handler._snapshot_tree()


def test_a_stalled_snapshot_names_the_tool_not_the_dispatcher(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A read cut off by a Step Run deadline says ``take_snapshot`` timed out.

    The failure is logged at debug level only: a warning would reach stderr
    through Python's last-resort handler, beside the CLI's own ``error:`` line.

    Args:
        caplog: Captures the handler's log records.
    """
    handler = CDPHandler(browser_url=None)
    loop = asyncio.new_event_loop()
    running = threading.Event()
    loop.call_soon(running.set)
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    handler._rt._loop = loop
    cancelled = threading.Event()

    async def never() -> str:
        try:
            await asyncio.sleep(3600)
        finally:
            cancelled.set()
        return ""

    handler._snapshot_tree = never  # type: ignore[method-assign]
    thread.start()
    try:
        # Inside the try, so a loop slow to start is still stopped and closed.
        assert running.wait(5), "the handler loop never started"
        handler.set_deadline(time.monotonic() + 0.05)
        with caplog.at_level(logging.DEBUG), pytest.raises(LifecycleError) as exc_info:
            handler.snapshot()
        # The timeout cancels the read; let that finish before the loop stops.
        assert cancelled.wait(5), "the stalled read was never cancelled"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        # A thread still alive never reached run_forever; the queued stop ends
        # it there. Closing the loop under it would raise in that thread.
        if not thread.is_alive():
            loop.close()

    assert str(exc_info.value) == "take_snapshot did not answer in time"
    assert "take_snapshot failed: " in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.asyncio
async def test_a_failed_action_logs_no_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A page that throws fails eval with an error and logs no warning.

    #316: the warning printed ``call_native(eval) error: ...`` to stderr
    before the CLI's ``error:`` line repeated the same message. This checks the
    handler's side, the log records; the CLI prints the error itself.

    Args:
        monkeypatch: Supplies the stand-in CDP client.
        caplog: Captures the handler's log records.
    """
    from unittest.mock import AsyncMock

    handler = CDPHandler(browser_url=None)
    cdp = AsyncMock()
    cdp.send.return_value = {
        "result": {"type": "object", "subtype": "error"},
        "exceptionDetails": {"text": "Uncaught", "exception": {"description": "Error: boom"}},
    }
    monkeypatch.setattr(handler, "_require_cdp", lambda: cdp)
    with caplog.at_level(logging.DEBUG), pytest.raises(LifecycleError, match="boom"):
        await handler._run_action(
            "eval", {"source": "throw new Error('boom')", "await_promise": False}
        )
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
