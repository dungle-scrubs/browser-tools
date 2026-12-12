"""CLI regressions for input bounds, dispatch and partial results."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import threading
import time
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from doubles import HandlerSurface

from browser_tools import cli, curated, keeper_restart, lifecycle, step_list, step_run

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(lifecycle.REGISTRY_ENV_VAR, str(tmp_path / "registry.json"))


@pytest.mark.parametrize(
    "step",
    [
        "screencast --dir demo --duration inf",
        "screencast --dir demo --duration nan",
        "screencast --dir demo --max-frames 0",
        "screencast --dir demo --max-frames -1",
        "console-list --duration inf",
        "network-list --duration nan",
        "wait --event Page.loadEventFired --timeout nan",
        "wait --event Page.loadEventFired --timeout -1",
        "wait-idle --idle-ms -1",
        "wait-stable --timeout-ms -1",
    ],
)
def test_invalid_bound_refuses_the_entire_list(step: str, tmp_path: Path) -> None:
    with pytest.raises(step_list.StepListError, match="line 2"):
        step_list.validate("eval 1\n" + step, registry_path=str(tmp_path / "registry.json"))


@pytest.mark.parametrize("timeout", ["nan", "inf", "-1"])
def test_invalid_run_timeout_never_reaches_the_runner(
    timeout: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock(return_value=({}, True))
    monkeypatch.setattr(step_run, "run", run)
    assert cli.main(["run", "-", "--timeout", timeout]) == 2
    run.assert_not_called()


@pytest.mark.parametrize("verb", ["run", "trace"])
@pytest.mark.parametrize("piped", [True, False])
def test_only_one_stdin_reader(
    verb: str,
    piped: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "actions"
    out = tmp_path / "capture"
    text = "eval 1\ntype --file -\n"
    if not piped:
        source.write_text(text + "type --file -\n")
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    session = Mock(side_effect=AssertionError("must reject duplicate stdin before opening"))
    monkeypatch.setattr(curated, "run_session", session)
    path = "-" if piped else str(source)
    args = ["run", path] if verb == "run" else ["trace", "--steps", path, "--out", str(out)]
    assert cli.main(args) == 2
    result = capsys.readouterr()
    assert "stdin" in result.err and not result.out
    session.assert_not_called()
    assert not out.exists()


def test_type_respects_deadline_while_a_pipe_stays_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = step_list.validate("type --file -", registry_path=str(tmp_path / "registry"))
    action = Mock(return_value={})
    monkeypatch.setattr(curated, "_action", action)
    reader, writer = os.pipe()
    with os.fdopen(reader) as stream:
        monkeypatch.setattr(sys, "stdin", stream)
        os.write(writer, b"unfinished")
        fallback = threading.Timer(2, os.close, args=(writer,))
        fallback.start()
        try:
            start = time.monotonic()
            doc, ok = step_run.execute(steps, HandlerSurface(), timeout=0.05)
            assert time.monotonic() - start < 1
            assert not ok and doc["run"]["status"] == "timeout"
            action.assert_not_called()
        finally:
            fallback.cancel()
            fallback.join()
            with contextlib.suppress(OSError):
                os.close(writer)


def test_screenshot_failure_keeps_prior_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = step_list.validate(
        "eval 1\nscreenshot --path .\neval 2", registry_path=str(tmp_path / "registry")
    )
    action = Mock(return_value={"value": 1})
    monkeypatch.setattr(curated, "eval_js", action)

    class Screenshot(HandlerSurface):
        def submit(self, coro: object, timeout: float | None = None) -> str:
            super().submit(coro, timeout)
            return "eA=="

    doc, ok = step_run.execute(steps, Screenshot())
    assert not ok
    assert doc["run"] == {"steps": 3, "completed": 1, "status": "failed"}
    assert doc["steps"][0]["result"] == {"value": 1}
    assert "screenshot" in doc["steps"][1]["error"]
    assert len(doc["steps"]) == 2
    action.assert_called_once()


def test_an_instance_prefix_cannot_trigger_global_cleanup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lifecycle, "instance_is_registered", lambda *a, **kw: True)
    cleanup = Mock(return_value={"removed": []})
    monkeypatch.setattr(keeper_restart, "cleanup", cleanup)
    assert cli.main(["demo-01", "cleanup"]) == 2
    assert "instance" in capsys.readouterr().err
    cleanup.assert_not_called()
    assert cli.main(["cleanup"]) == 0
    cleanup.assert_called_once()


def test_explicit_dialog_policy_reaches_the_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    action = Mock(return_value={})
    monkeypatch.setattr(curated, "_action", action)
    assert cli.main(["network-get", "--url", "/fixture", "--reload", "--dialog", "accept"]) == 0
    assert action.call_args.kwargs["dialog"] == "accept"


def test_endpoint_help_uses_no_default_debug_port(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_code:
        cli.main(["snapshot", "--help"])
    assert exit_code.value.code == 0
    help_text = capsys.readouterr().out
    assert "--endpoint" in help_text and "9222" not in help_text, (
        "Use the port of the dedicated test browser in endpoint help"
    )


def test_timed_type_keeps_regular_file_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "message.txt"
    source.write_bytes("café\r\n".encode())
    steps = step_list.validate(f"type --file '{source}'", registry_path=str(tmp_path / "registry"))
    action = Mock(return_value={})
    monkeypatch.setattr(curated, "_action", action)
    doc, ok = step_run.execute(steps, HandlerSurface(), timeout=1)
    assert ok, doc
    assert action.call_args.args[1]["text"] == "café\r\n"


def test_guide_explains_partial_results_and_capture_privacy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["guide"]) == 0
    guide = " ".join(capsys.readouterr().out.split())
    assert "The last four accept it" not in guide
    assert "one verb that prints on stdout" not in guide
    assert ".steps[-1]" in guide and "trace result" in guide
    assert "Review files locally before sharing" in guide
