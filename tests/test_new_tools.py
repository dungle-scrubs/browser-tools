"""Unit tests for typed semantic waits and screencast capture."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_tools.cdp_handler import CDPHandler as BrowserCDPHandler
from browser_tools.lifecycle import LifecycleError
from browser_tools.screencast import ScreencastRecorder

if TYPE_CHECKING:
    from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_cdp_handler(mock_cdp: Any) -> BrowserCDPHandler:
    """Create a BrowserCDPHandler with a mocked CDPClient.

    Args:
        mock_cdp: Mocked CDPClient with connected=True.

    Returns:
        BrowserCDPHandler with the mock client injected into its CDPRuntime.
    """
    from browser_tools.cdp_handler import CDPRuntime

    handler = BrowserCDPHandler.__new__(BrowserCDPHandler)
    # The handlers reach the browser through the runtime seam, so the mock
    # client lives on a CDPRuntime the handler composes.
    rt = CDPRuntime.__new__(CDPRuntime)
    rt._cdp_client = mock_cdp
    rt._frame_manager = MagicMock()
    rt._loop = None
    rt._stop_event = None
    rt._mode = "full"
    rt._browser_url = None
    rt._ready = threading.Event()
    rt._screencast = ScreencastRecorder()
    handler._rt = rt
    return handler


def connected_cdp(send_return: dict | None = None) -> MagicMock:
    """Create a mock CDPClient that is connected with a configured send() response.

    Args:
        send_return: Value returned by cdp.send(). Defaults to empty dict.

    Returns:
        MagicMock with connected=True and async send().
    """
    cdp = MagicMock()
    cdp.connected = True
    cdp.send = AsyncMock(return_value=send_return or {})
    return cdp


def disconnected_cdp() -> MagicMock:
    """Create a mock CDPClient that is disconnected.

    Returns:
        MagicMock with connected=False.
    """
    cdp = MagicMock()
    cdp.connected = False
    return cdp


# ---------------------------------------------------------------------------
# wait_idle tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wait_idle_success() -> None:
    """wait_idle returns success message on resolve."""
    cdp = connected_cdp(
        {
            "result": {"type": "string", "value": "idle after 200ms"},
            "exceptionDetails": None,
        }
    )
    handler = make_cdp_handler(cdp)

    text = await handler._wait_idle(5000, 500)
    assert "idle" in text.lower()


@pytest.mark.asyncio
async def test_wait_idle_timeout() -> None:
    """wait_idle raises E008 on timeout."""
    cdp = connected_cdp(
        {
            "result": {"type": "string", "value": ""},
            "exceptionDetails": {
                "exception": {"description": "E008: wait_idle timed out after 5000ms"}
            },
        }
    )
    handler = make_cdp_handler(cdp)

    with pytest.raises(LifecycleError, match=r"^E008: wait_idle timed out after 5000ms$"):
        await handler._wait_idle(5000, 500)


@pytest.mark.asyncio
async def test_wait_idle_uses_custom_params() -> None:
    """wait_idle passes timeout_ms and idle_ms into the JS."""
    cdp = connected_cdp(
        {
            "result": {"type": "string", "value": "idle after 100ms"},
        }
    )
    handler = make_cdp_handler(cdp)

    await handler._wait_idle(3000, 200)

    call_args = cdp.send.call_args
    assert call_args[0][0] == "Runtime.evaluate"
    js = call_args[0][1]["expression"]
    assert "3000" in js
    assert "200" in js


# ---------------------------------------------------------------------------
# wait_stable tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wait_stable_success() -> None:
    """wait_stable returns success message on resolve."""
    cdp = connected_cdp(
        {
            "result": {"type": "string", "value": "stable after 300ms"},
        }
    )
    handler = make_cdp_handler(cdp)

    text = await handler._wait_stable(5000, 300)
    assert "stable" in text.lower()


@pytest.mark.asyncio
async def test_wait_stable_timeout() -> None:
    """wait_stable raises E008 on timeout."""
    cdp = connected_cdp(
        {
            "result": {"type": "string", "value": ""},
            "exceptionDetails": {
                "exception": {"description": "E008: wait_stable timed out after 5000ms"}
            },
        }
    )
    handler = make_cdp_handler(cdp)

    with pytest.raises(LifecycleError, match=r"^E008: wait_stable timed out after 5000ms$"):
        await handler._wait_stable(5000, 300)


@pytest.mark.asyncio
async def test_wait_stable_cleanup_called() -> None:
    """wait_stable JS includes cleanup in both success and timeout paths."""
    cdp = connected_cdp(
        {
            "result": {"type": "string", "value": "stable after 100ms"},
        }
    )
    handler = make_cdp_handler(cdp)

    await handler._wait_stable(5000, 100)
    js = cdp.send.call_args[0][1]["expression"]
    # Verify cleanup pattern is present
    assert "observer.disconnect" in js
    assert "MutationObserver" in js


# ---------------------------------------------------------------------------
# screencast tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_screencast_start_begins_recording() -> None:
    """start enables Page.startScreencast and subscribes to frames."""
    cdp = connected_cdp()
    recorder = ScreencastRecorder()

    result = await recorder.start(cdp, "jpeg", 600)

    assert "recording" in result.lower()
    assert recorder.active is True
    cdp.on.assert_called_once_with("Page.screencastFrame", recorder.on_frame)
    method, params = cdp.send.call_args[0]
    assert method == "Page.startScreencast"
    assert params["format"] == "jpeg"
    assert params["quality"] == 80


@pytest.mark.asyncio
async def test_screencast_start_requires_connection() -> None:
    """screencast_start errors when CDP is not connected (handler-level gate)."""
    handler = make_cdp_handler(disconnected_cdp())

    with pytest.raises(LifecycleError, match=r"^CDP client not connected$"):
        await handler._screencast_start("jpeg", 600)
    assert handler._screencast.active is False


@pytest.mark.asyncio
async def test_screencast_frame_buffers_and_acks() -> None:
    """Each frame is buffered and acked so the stream keeps flowing."""
    cdp = connected_cdp()
    recorder = ScreencastRecorder()
    await recorder.start(cdp, "jpeg", 600)

    recorder.on_frame({"data": "QUJD", "metadata": {"timestamp": 12.5}, "sessionId": 7})
    await asyncio.sleep(0)  # let the scheduled ack run

    assert recorder._frames == [{"data": "QUJD", "timestamp": 12.5}]
    cdp.send.assert_any_call("Page.screencastFrameAck", {"sessionId": 7})


def test_screencast_frame_ignored_when_inactive() -> None:
    """Frames arriving outside an active capture are dropped."""
    recorder = ScreencastRecorder()

    recorder.on_frame({"data": "QUJD", "sessionId": 1})

    assert recorder._frames == []


@pytest.mark.asyncio
async def test_screencast_respects_max_frames() -> None:
    """Buffer stops growing (and acking) once max_frames is reached."""
    cdp = connected_cdp()
    recorder = ScreencastRecorder()
    await recorder.start(cdp, "jpeg", 2)

    for _ in range(5):
        recorder.on_frame({"data": "QUJD", "sessionId": 1})
    await asyncio.sleep(0)  # drain any scheduled acks

    assert len(recorder._frames) == 2


@pytest.mark.asyncio
async def test_screencast_stop_writes_frames(tmp_path: Path) -> None:
    """Stop writes buffered frames and a manifest, then resets.

    Args:
        tmp_path: Directory for the capture output.
    """
    cdp = connected_cdp()
    recorder = ScreencastRecorder()
    recorder._active = True
    recorder._cdp = cdp
    recorder._frames = [
        {"data": "QUJD", "timestamp": 1.0},  # base64 for "ABC"
        {"data": "REVG", "timestamp": 2.0},  # base64 for "DEF"
    ]

    result = await recorder.stop(cdp, str(tmp_path))

    assert "Wrote 2 frames" in result
    cdp.send.assert_any_call("Page.stopScreencast")
    cdp.off.assert_called_once_with("Page.screencastFrame", recorder.on_frame)
    assert (tmp_path / "frame_00000.jpg").read_bytes() == b"ABC"
    assert (tmp_path / "frame_00001.jpg").read_bytes() == b"DEF"
    manifest = json.loads((tmp_path / "frames.json").read_text())
    assert [m["timestamp"] for m in manifest] == [1.0, 2.0]
    assert recorder.active is False


@pytest.mark.asyncio
async def test_screencast_stop_requires_active_capture() -> None:
    """stop errors when nothing is recording."""
    recorder = ScreencastRecorder()

    with pytest.raises(LifecycleError, match=r"^no screencast is recording") as caught:
        await recorder.stop(connected_cdp(), "/tmp/x")

    text = str(caught.value)
    # The remedy must not name screencast_start: RFC-01 removed the start/stop pair,
    # so there is no such verb to point at. See test_diagnostics_name_real_verbs.py.
    assert "screencast_start" not in text


class TestACallThatTimesOutSaysSomething:
    """A timed-out call still names the tool and its legacy warning route."""

    @pytest.mark.parametrize(
        ("failure", "message"),
        [(TimeoutError(), "screencast_stop did not answer in time"),
         (RuntimeError("unexpected"), "unexpected")],
    )
    def test_a_typed_cdp_call_reports_failures(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        failure: Exception,
        message: str,
    ) -> None:
        from unittest.mock import Mock

        from browser_tools.cdp_handler import CDPHandler

        handler = CDPHandler(browser_url=None)
        loop = asyncio.new_event_loop()
        handler._rt._loop = loop
        monkeypatch.setattr(loop, "is_running", lambda: True)
        future = Mock()
        future.result.side_effect = failure

        def fake(coro: Any, _loop: asyncio.AbstractEventLoop) -> Any:
            coro.close()
            return future

        monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", fake)
        try:
            with caplog.at_level(logging.DEBUG), pytest.raises(LifecycleError) as caught:
                handler.screencast_stop("")
        finally:
            monkeypatch.undo()
            loop.close()
        assert str(caught.value) == message
        assert f"screencast_stop failed: {failure}" in caplog.messages
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        future.cancel.assert_called_once()
