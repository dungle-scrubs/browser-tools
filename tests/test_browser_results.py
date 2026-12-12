"""Check visible command outcomes for rejected edits and slow requests."""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote

import pytest

from browser_tools import cli, curated, lifecycle
from browser_tools.attached_session import AttachedSessionClient
from browser_tools.cdp_handler import CDPHandler
from browser_tools.curated_runtime import ResponseBuffer
from browser_tools.native_interaction import drive_sync, fill_steps

if TYPE_CHECKING:
    from pathlib import Path


def test_fill_rejects_a_javascript_exception() -> None:
    def send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "DOM.describeNode":
            return {"node": {"nodeType": 1}}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "node"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"subtype": "error"}, "exceptionDetails": {"text": "Uncaught"}}
        return {}

    with pytest.raises(ValueError, match="fill"):
        drive_sync(fill_steps("document-1", 1, "test"), send)


def test_a_rejected_fill_stops_the_run(
    curated_browser: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    html = '<input type=file aria-label="File"><input aria-label="Name">'
    curated.navigate(
        instance=None,
        destination="data:text/html," + quote(html),
        wait="stable",
        endpoint=curated_browser,
    )
    tree = curated.snapshot(instance=None, endpoint=curated_browser)["snapshot"]
    found = re.search(r'\[uid=([^\]]+)\] button "File"', tree)
    assert found, tree
    path = tmp_path / "actions"
    path.write_text(f"fill --uid {found[1]} --text sample.txt\neval 'window.ran=1'\n")
    code = cli.main(["run", str(path), "--endpoint", curated_browser])
    result = capsys.readouterr()
    assert code == 1, result
    doc = json.loads(result.out)
    assert doc["run"] == {"status": "failed", "completed": 0, "steps": 2}
    assert len(doc["steps"]) == 1 and "file" in doc["steps"][0]["error"].lower()
    assert not curated.eval_js(instance=None, source="!!window.ran", endpoint=curated_browser)[
        "value"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["idle", "stable"])
async def test_requested_timeout_reaches_the_transport(tool: str) -> None:
    core = Mock(_connected=True)
    core.send = AsyncMock(return_value={"result": {"value": "done"}})
    handler = CDPHandler(browser_url=None)
    handler._rt._cdp_client = AttachedSessionClient(core, "session")
    wait = handler._wait_idle if tool == "idle" else handler._wait_stable
    await wait(60000, 35000)
    assert 60 < core.send.call_args.kwargs["timeout"] <= 120
    handler.set_deadline(time.monotonic() + 1)
    await wait(60000, 35000)
    assert 0 < core.send.call_args.kwargs["timeout"] <= 1


def test_navigation_waits_for_an_unfinished_fetch(curated_browser: str) -> None:
    started = threading.Event()
    released = threading.Event()

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/slow":
                started.set()
                released.wait(10)
                body = b"ready"
            else:
                body = b"<script>fetch('/slow').then(r=>r.text()).then(t=>window.done=t)</script>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            with pytest.raises(lifecycle.LifecycleError, match=r"navigation.*sent.*idle"):
                curated.navigate(
                    instance=None, destination=url, wait="idle", endpoint=curated_browser
                )
            assert started.is_set()
        finally:
            released.set()
            server.shutdown()
            thread.join()


@pytest.mark.asyncio
async def test_idle_tracks_completions_and_failures_but_excludes_persistent_channels() -> None:
    buffer = ResponseBuffer()
    for kind in ("WebSocket", "EventSource", "Document", "Fetch"):
        buffer.started({"requestId": kind, "type": kind})
    buffer.completed({"requestId": "Document"})
    assert buffer.pending == {"Fetch"}
    buffer.broken({"requestId": "Fetch"})
    assert "Network idle" in await buffer.wait_idle(500, 5)


@pytest.mark.parametrize("verb", ["trace", "run"])
def test_screenshot_write_error_returns_history(
    curated_browser: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    verb: str,
) -> None:
    steps = tmp_path / "actions"
    trace = tmp_path / "trace.json"
    steps.write_text("eval 7\nscreenshot --path photo.png\neval 9\n")

    def fail_write(path: Path, data: bytes) -> int:
        raise OSError("simulated storage failure")

    monkeypatch.setattr(type(steps), "write_bytes", fail_write)
    args = (
        ["run", str(steps)]
        if verb == "run"
        else ["trace", "--steps", str(steps), "--out", str(trace)]
    )
    assert cli.main([*args, "--endpoint", curated_browser]) == 1
    result = json.loads(capsys.readouterr().out)
    if verb == "trace":
        assert trace.stat().st_size
        result = result["run"]
    assert result["run"] == {"steps": 3, "completed": 1, "status": "failed"}
    assert len(result["steps"]) == 2
    assert result["steps"][0]["result"]["value"] == 7
    assert "photo.png" in result["steps"][1]["error"]
    assert "simulated storage failure" in result["steps"][1]["error"]
