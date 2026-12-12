"""What a caller has on disk after a capture, and what a trace records.

Two contracts are checked here, both about the file the caller is left with
rather than about the code that wrote it:

- a capture is published only when it is complete. A capture that fails
  leaves an earlier good capture exactly as it was, leaves no empty file
  where no capture was, and touches no file beside the destination that is
  not its own;
- a trace records what answered a dialog, exactly as a plain run does.

Every failure below is controlled: a stream that fails on a chosen read, a
snapshot that fails halfway, a session that never opens. No browser is
started.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
from typing import TYPE_CHECKING, Any

import pytest
from doubles import HandlerSurface

from browser_tools import captures, curated, step_run
from browser_tools.core.errors import CDPError
from browser_tools.lifecycle import LifecycleError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

#: A complete trace, in two chunks, so a reader can fail on the second.
TRACE = b'{"traceEvents":[{"name":"one"},{"name":"two"}]}'

#: The bytes an earlier good capture left at a destination.
EARLIER = b'{"traceEvents":[]}'

#: A heap snapshot with the header the summary is read from.
HEAP = '{"snapshot":{"node_count":2,"edge_count":1},"nodes":[],"edges":[]}'

#: What the dialog policy answered during the run the doubles replay.
DIALOGS = {
    "dialogs": [
        {"type": "confirm", "message": "sample", "answer": "dismiss", "result": False},
    ]
}


class TraceCDP:
    """A CDP double that streams a trace and can fail on a chosen read."""

    def __init__(self, chunks: list[bytes], fail_at: int | None = None) -> None:
        self.chunks = chunks
        self.fail_at = fail_at
        self.reads = 0
        self.started = 0
        self.closed = 0
        self.callback: Callable[[dict[str, Any]], None] | None = None

    def on(self, event: str, callback: Callable[[dict[str, Any]], None], session_id: str) -> None:
        self.callback = callback

    def off(self, event: str, callback: Callable[[dict[str, Any]], None]) -> None:
        assert callback is self.callback
        self.callback = None

    async def send(self, method: str, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        if method == "Tracing.start":
            self.started += 1
            return {}
        if method == "Tracing.end":
            assert self.callback is not None
            self.callback({"stream": "42", "dataLossOccurred": False})
            return {}
        if method == "IO.read":
            self.reads += 1
            if self.reads == self.fail_at:
                raise CDPError(-32000, "stream read failed")
            index = self.reads - 1
            data = self.chunks[index] if index < len(self.chunks) else b""
            return {
                "data": base64.b64encode(data).decode(),
                "base64Encoded": True,
                "eof": self.reads >= len(self.chunks),
            }
        if method == "IO.close":
            self.closed += 1
            return {}
        return {}


class HeapCDP:
    """A CDP double that streams a heap snapshot and can fail while doing it."""

    def __init__(self, payload: str, fail: bool = False) -> None:
        self.payload = payload
        self.fail = fail
        self.callback: Callable[[dict[str, Any]], None] | None = None

    def on(self, event: str, callback: Callable[[dict[str, Any]], None], session_id: str) -> None:
        self.callback = callback

    def off(self, event: str, callback: Callable[[dict[str, Any]], None]) -> None:
        assert callback is self.callback
        self.callback = None

    async def send(self, method: str, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        if method == "HeapProfiler.takeHeapSnapshot":
            for part in (self.payload[:11], self.payload[11:]):
                assert self.callback is not None
                self.callback({"chunk": part})
            if self.fail:
                raise CDPError(-32000, "snapshot failed")
        return {}


class LoopHandler(HandlerSurface):
    """A handler double whose submissions share one event loop.

    The trace capture keeps a future across two submissions, so the loop has
    to be the same one for the start and the finish.

    Args:
        cdp: The CDP double the session hands out.
        dialogs: The dialog records the session reports.
    """

    def __init__(self, cdp: Any, dialogs: dict[str, Any] | None = None) -> None:
        self.session = (cdp, "session")
        self.dialogs = dict(dialogs or {})
        self.loop = asyncio.new_event_loop()

    def dialog_document(self) -> dict[str, Any]:
        return dict(self.dialogs)

    def submit(self, coro: Any, timeout: float | None = None) -> Any:
        return self.loop.run_until_complete(coro)


@contextlib.contextmanager
def _handler(cdp: Any, dialogs: dict[str, Any] | None = None) -> Iterator[LoopHandler]:
    """Yield a handler double for one test and close its loop afterwards.

    Args:
        cdp: The CDP double the session hands out.
        dialogs: The dialog records the session reports.

    Yields:
        The handler double.
    """
    handler = LoopHandler(cdp, dialogs)
    try:
        yield handler
    finally:
        handler.loop.close()


@contextlib.contextmanager
def _session(handler: Any) -> Iterator[Any]:
    """Yield one handler double as the session a capture verb asks for.

    Args:
        handler: The handler double to hand out.

    Yields:
        The handler double.
    """
    yield handler


def _patch_sessions(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    """Make the capture and run verbs share one handler double.

    Args:
        monkeypatch: The patcher to use.
        handler: The handler double to hand out.
    """
    monkeypatch.setattr(curated, "capture_session", lambda *a, **k: _session(handler))
    monkeypatch.setattr(curated, "run_session", lambda *a, **k: _session(handler))


def _staging_files(directory: Path) -> list[str]:
    """The staging files left in a directory.

    Args:
        directory: The directory to look in.

    Returns:
        The names of the staging files, sorted.
    """
    return sorted(item.name for item in directory.iterdir() if item.name.endswith(".partial"))


def _failing_step(step: Any, handler: Any, registry_path: str | None) -> Any:
    """A step that fails, so the run's outcome is a failure.

    Args:
        step: The step the run asked for.
        handler: The session the run holds.
        registry_path: The registry the run reads.

    Raises:
        LifecycleError: Always: the step failed.
    """
    raise LifecycleError("deliberate failure")


def _succeeding_step(step: Any, handler: Any, registry_path: str | None) -> Any:
    """A step that succeeds, so the run's outcome is a success.

    Args:
        step: The step the run asked for.
        handler: The session the run holds.
        registry_path: The registry the run reads.

    Returns:
        The step's result.
    """
    return {"answer": 1}


def test_a_trace_is_published_once_the_whole_stream_arrives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cdp = TraceCDP([TRACE[:20], TRACE[20:]])
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        out = tmp_path / "trace.json"
        document, succeeded = captures.trace(instance=None, out=str(out), duration=0.01)
    assert succeeded
    assert out.read_bytes() == TRACE
    assert document["trace"]["bytes"] == len(TRACE)
    assert document["trace"]["events"] == 2
    assert _staging_files(tmp_path) == []


def test_a_large_streamed_trace_is_published_whole(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunk = b'{"name":"event","value":"' + b"x" * 4096 + b'"}'
    chunks = [chunk] * 64
    cdp = TraceCDP(chunks)
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        out = tmp_path / "trace.json"
        document, succeeded = captures.trace(instance=None, out=str(out), duration=0.01)
    assert succeeded
    assert out.read_bytes() == b"".join(chunks)
    assert document["trace"]["bytes"] == len(chunk) * 64
    assert _staging_files(tmp_path) == []


@pytest.mark.asyncio
async def test_a_failed_first_read_leaves_an_earlier_capture_intact(tmp_path: Path) -> None:
    out = tmp_path / "trace.json"
    out.write_bytes(EARLIER)
    cdp = TraceCDP([TRACE], fail_at=1)
    capture = captures.TraceCapture(cdp, "session")
    await capture.start(list(captures.DEFAULT_CATEGORIES))
    with pytest.raises(CDPError):
        await capture.finish(out)
    assert out.read_bytes() == EARLIER
    assert _staging_files(tmp_path) == []


@pytest.mark.asyncio
async def test_a_failed_later_read_leaves_an_earlier_capture_intact(tmp_path: Path) -> None:
    out = tmp_path / "trace.json"
    out.write_bytes(EARLIER)
    cdp = TraceCDP([TRACE[:20], TRACE[20:]], fail_at=2)
    capture = captures.TraceCapture(cdp, "session")
    await capture.start(list(captures.DEFAULT_CATEGORIES))
    with pytest.raises(CDPError):
        await capture.finish(out)
    assert out.read_bytes() == EARLIER
    assert _staging_files(tmp_path) == []


@pytest.mark.asyncio
async def test_a_directory_destination_is_refused_when_the_capture_is_written_directly(
    tmp_path: Path,
) -> None:
    out = tmp_path / "trace.json"
    out.mkdir()
    cdp = TraceCDP([TRACE])
    capture = captures.TraceCapture(cdp, "session")
    await capture.start(list(captures.DEFAULT_CATEGORIES))
    with pytest.raises(LifecycleError):
        await capture.finish(out)
    assert list(out.iterdir()) == []
    assert _staging_files(tmp_path) == []


def test_a_failed_capture_leaves_no_file_at_the_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cdp = TraceCDP([TRACE], fail_at=1)
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        out = tmp_path / "trace.json"
        with pytest.raises(LifecycleError):
            captures.trace(instance=None, out=str(out), duration=0.01)
    assert not out.exists()
    assert _staging_files(tmp_path) == []


def test_a_failed_capture_leaves_an_unrelated_partial_file_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unrelated = tmp_path / "trace.json.partial"
    unrelated.write_bytes(b"another capture's staging file")
    cdp = TraceCDP([TRACE], fail_at=1)
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        out = tmp_path / "trace.json"
        with pytest.raises(LifecycleError):
            captures.trace(instance=None, out=str(out), duration=0.01)
    assert unrelated.read_bytes() == b"another capture's staging file"
    assert _staging_files(tmp_path) == ["trace.json.partial"]


def test_a_directory_destination_is_refused_before_the_capture_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "trace.json"
    out.mkdir()
    cdp = TraceCDP([TRACE])
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        with pytest.raises(LifecycleError):
            captures.trace(instance=None, out=str(out), duration=0.01)
    assert cdp.started == 0
    assert list(out.iterdir()) == []


def test_an_unwritable_destination_is_refused_before_the_capture_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root ignores the permissions of a file")
    out = tmp_path / "trace.json"
    out.write_bytes(EARLIER)
    out.chmod(0o444)
    cdp = TraceCDP([TRACE])
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        with pytest.raises(LifecycleError):
            captures.trace(instance=None, out=str(out), duration=0.01)
    assert cdp.started == 0
    assert out.read_bytes() == EARLIER
    assert _staging_files(tmp_path) == []


def test_a_session_that_never_opens_leaves_no_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_session(*args: Any, **kwargs: Any) -> Any:
        raise LifecycleError("the browser is not reachable")

    monkeypatch.setattr(curated, "capture_session", failing_session)
    out = tmp_path / "trace.json"
    with pytest.raises(LifecycleError):
        captures.trace(instance=None, out=str(out), duration=0.01)
    assert not out.exists()
    assert _staging_files(tmp_path) == []


def test_a_failed_step_run_still_publishes_the_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cdp = TraceCDP([TRACE])
    source = tmp_path / "steps"
    source.write_text("eval '1'\n")
    with _handler(cdp) as handler:
        _patch_sessions(monkeypatch, handler)
        monkeypatch.setattr(step_run, "_one_step", _failing_step)
        out = tmp_path / "trace.json"
        document, succeeded = captures.trace(instance=None, out=str(out), source=str(source))
    assert not succeeded
    assert document["run"]["run"]["status"] == "failed"
    assert out.read_bytes() == TRACE
    assert _staging_files(tmp_path) == []


def test_a_heap_snapshot_is_published_after_the_last_chunk(tmp_path: Path) -> None:
    cdp = HeapCDP(HEAP)
    out = tmp_path / "heap.heapsnapshot"
    with _handler(cdp) as handler:
        document = captures.heap(instance=None, out=str(out), handler=handler)
    assert out.read_text() == HEAP
    assert document["bytes"] == len(HEAP)
    assert document["nodes"] == 2
    assert _staging_files(tmp_path) == []


def test_a_failed_heap_capture_leaves_an_earlier_snapshot_intact(tmp_path: Path) -> None:
    out = tmp_path / "heap.heapsnapshot"
    out.write_bytes(EARLIER)
    cdp = HeapCDP(HEAP, fail=True)
    with _handler(cdp) as handler, pytest.raises(LifecycleError):
        captures.heap(instance=None, out=str(out), handler=handler)
    assert out.read_bytes() == EARLIER
    assert _staging_files(tmp_path) == []


def test_a_failed_heap_capture_leaves_no_file_at_the_destination(tmp_path: Path) -> None:
    cdp = HeapCDP(HEAP, fail=True)
    out = tmp_path / "heap.heapsnapshot"
    with _handler(cdp) as handler, pytest.raises(LifecycleError):
        captures.heap(instance=None, out=str(out), handler=handler)
    assert not out.exists()
    assert _staging_files(tmp_path) == []


def test_a_failed_heap_capture_leaves_an_unrelated_partial_file_alone(tmp_path: Path) -> None:
    unrelated = tmp_path / "heap.heapsnapshot.partial"
    unrelated.write_bytes(b"another capture's staging file")
    cdp = HeapCDP(HEAP, fail=True)
    out = tmp_path / "heap.heapsnapshot"
    with _handler(cdp) as handler, pytest.raises(LifecycleError):
        captures.heap(instance=None, out=str(out), handler=handler)
    assert unrelated.read_bytes() == b"another capture's staging file"
    assert _staging_files(tmp_path) == ["heap.heapsnapshot.partial"]


def test_a_trace_records_the_same_dialogs_as_a_plain_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "steps"
    source.write_text("eval '1'\n")
    monkeypatch.setattr(step_run, "_one_step", _succeeding_step)
    with _handler(TraceCDP([TRACE]), DIALOGS) as handler:
        _patch_sessions(monkeypatch, handler)
        plain, plain_ok = step_run.run(instance=None, source=str(source))
        out = tmp_path / "trace.json"
        traced, traced_ok = captures.trace(instance=None, out=str(out), source=str(source))
    assert plain_ok and traced_ok
    assert plain["dialogs"] == DIALOGS["dialogs"]
    assert traced["run"]["dialogs"] == plain["dialogs"]
    # The records are merged once, into the Run Document, not into both.
    assert "dialogs" not in traced


def test_a_trace_records_the_dialogs_of_a_failed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "steps"
    source.write_text("eval '1'\n")
    monkeypatch.setattr(step_run, "_one_step", _failing_step)
    with _handler(TraceCDP([TRACE]), DIALOGS) as handler:
        _patch_sessions(monkeypatch, handler)
        plain, plain_ok = step_run.run(instance=None, source=str(source))
        out = tmp_path / "trace.json"
        traced, traced_ok = captures.trace(instance=None, out=str(out), source=str(source))
    assert not plain_ok and not traced_ok
    assert plain["run"]["status"] == "failed"
    assert traced["run"]["run"]["status"] == "failed"
    assert plain["dialogs"] == DIALOGS["dialogs"]
    assert traced["run"]["dialogs"] == plain["dialogs"]
    assert "dialogs" not in traced


def test_a_trace_without_a_dialog_policy_records_no_dialogs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "steps"
    source.write_text("eval '1'\n")
    monkeypatch.setattr(step_run, "_one_step", _succeeding_step)
    with _handler(TraceCDP([TRACE])) as handler:
        _patch_sessions(monkeypatch, handler)
        out = tmp_path / "trace.json"
        traced, _ = captures.trace(instance=None, out=str(out), source=str(source))
    assert "dialogs" not in traced["run"]
    assert json.loads(out.read_bytes())["traceEvents"]
