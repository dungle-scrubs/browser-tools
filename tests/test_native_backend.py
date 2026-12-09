"""The flipped native snapshot/UID backend on the CDP handler (ticket #41).

These prove that ``CDPHandler``'s native path -- the default backend for
``snapshot`` / ``click`` / ``fill`` after the RFC-01 Phase 2 flip -- drives
the #39 reader and #40 interactor over a CDP ``send``. ``snapshot`` returns the
tree as text; ``click`` and ``fill`` still return the bare envelope shape the
Node engine returned. No browser, no daemon: a fake async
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
from browser_tools.tool_response import extract_text_items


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
    # Shadow both CDP accessors so the native path drives the fake client.
    handler._cdp_or_error = lambda: (fake, None)  # type: ignore[method-assign]
    handler._require_cdp = lambda: fake  # type: ignore[method-assign]
    return handler, fake


def _bare_envelope(resp: dict[str, Any]) -> None:
    assert "result" in resp
    content = resp["result"]["content"]
    assert isinstance(content, list) and content
    assert all(item["type"] == "text" and isinstance(item["text"], str) for item in content)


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
    resp = await handler._dispatch_native("click", {"uid": button.uid})
    _bare_envelope(resp)
    assert "Input.dispatchMouseEvent" in fake.methods
    assert resp["result"].get("isError") is not True


@pytest.mark.asyncio
async def test_native_fill_sets_value_and_reports_it() -> None:
    handler, fake = _handler_with_fake_client()
    await handler._snapshot_tree()
    current = handler._native_reader.current
    assert current is not None
    button = next(n for n in current.visible_nodes() if n.role == "button")
    resp = await handler._dispatch_native("fill", {"uid": button.uid, "value": "hello"})
    _bare_envelope(resp)
    assert "Runtime.callFunctionOn" in fake.methods
    assert "typed-value" in "".join(extract_text_items(resp))


@pytest.mark.asyncio
async def test_native_interaction_without_uid_is_an_error_envelope() -> None:
    handler, _ = _handler_with_fake_client()
    resp = await handler._dispatch_native("click", {})
    assert resp["result"].get("isError") is True
    assert "uid" in "".join(extract_text_items(resp)).lower()


@pytest.mark.asyncio
async def test_a_uid_from_another_document_is_refused_as_an_error_envelope() -> None:
    handler, _ = _handler_with_fake_client()
    await handler._snapshot_tree()
    # A UID carrying another document's token is refused on its own evidence.
    resp = await handler._dispatch_native("click", {"uid": "0THERDOC5678-1"})
    assert resp["result"].get("isError") is True
    assert "previous document" in "".join(extract_text_items(resp))


@pytest.mark.asyncio
async def test_native_errors_when_cdp_unavailable() -> None:
    handler = CDPHandler(browser_url=None)
    down_error = {"result": {"content": [{"type": "text", "text": "down"}], "isError": True}}
    handler._cdp_or_error = lambda: (None, down_error)  # type: ignore[method-assign]
    resp = await handler._dispatch_native("click", {"uid": "AB-1"})
    assert resp["result"].get("isError") is True
    # A handler that never connected has no client, so the typed read refuses.
    with pytest.raises(LifecycleError, match="CDP client not connected"):
        await CDPHandler(browser_url=None)._snapshot_tree()


def test_a_stalled_snapshot_names_the_tool_not_the_dispatcher(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A read cut off by a Step Run deadline says ``take_snapshot`` timed out.

    The warning still names the dispatcher the envelope path logged under, so
    stderr and the message both read as they did before the typed path.

    Args:
        caplog: Captures the handler's warning.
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
        with caplog.at_level(logging.WARNING), pytest.raises(LifecycleError) as exc_info:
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
    assert "call_native(take_snapshot) error: " in caplog.text
