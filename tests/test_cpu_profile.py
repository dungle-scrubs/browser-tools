"""The `cpu-profile` verb: a CPU profile over the invocation's own session (#287).

The profiler was a second console script that took a debugging port. These
drive the capture against a recording CDP double, so they show the protocol
calls it sends and the document it builds without a browser.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from typing import TYPE_CHECKING, Any

import pytest
from doubles import HandlerSurface

from browser_tools import cli, cpu_profile, curated, step_list
from browser_tools.step_list import StepListError
from browser_tools.usage import UsageError

if TYPE_CHECKING:
    from collections.abc import Iterator

PROFILE = {
    "nodes": [
        {
            "id": 1,
            "callFrame": {"functionName": "(root)", "url": "", "lineNumber": 0},
            "hitCount": 0,
        },
        {
            "id": 2,
            "callFrame": {
                "functionName": "hot_function",
                "url": "https://example.com/app.js",
                "lineNumber": 41,
            },
            "hitCount": 3,
        },
        {"id": 3, "callFrame": {"functionName": "", "url": "", "lineNumber": 4}, "hitCount": 1},
    ],
    "samples": [1, 2, 2, 2, 3],
    "timeDeltas": [0, 1000, 1000, 1000, 500],
}

HOT_ROW = {
    "name": "hot_function",
    "url": "https://example.com/app.js",
    "line": 42,
    "selfTime": 3.0,
    "hitCount": 3,
}


class RecordingCdp:
    """Answers the profiler's protocol calls and records each one."""

    def __init__(
        self, task_seconds: list[float] | None = None, fails: tuple[str, ...] = ()
    ) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self._task_seconds = iter(task_seconds or [])
        self._fails = fails

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append((method, session_id))
        if method in self._fails:
            raise TimeoutError(f"{method} timed out")
        if method == "Profiler.stop":
            return {"profile": PROFILE}
        if method == "Performance.getMetrics":
            value = next(self._task_seconds, None)
            metrics = [] if value is None else [{"name": "TaskDuration", "value": value}]
            return {"metrics": [{"name": "Documents", "value": 1}, *metrics]}
        return {}

    @property
    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cpu_profile, "POLL_SECONDS", 0)


class TestTheReport:
    def test_rows_are_ordered_by_self_time(self) -> None:
        rows = cpu_profile.analyze_profile(PROFILE)
        assert rows == [
            HOT_ROW,
            {"name": "(anonymous)", "url": "", "line": 5, "selfTime": 0.5, "hitCount": 1},
        ]

    def test_only_the_top_rows_are_kept(self) -> None:
        assert cpu_profile.analyze_profile(PROFILE, top_n=1) == [HOT_ROW]

    def test_an_empty_profile_has_no_rows(self) -> None:
        assert cpu_profile.analyze_profile({}) == []

    def test_the_text_form_is_a_table(self) -> None:
        text = cpu_profile.text_report({"functions": [HOT_ROW]})
        assert text.splitlines()[0] == "Top functions by self-time:"
        assert "hot_function" in text
        assert "app.js:42" in text

    def test_the_text_form_says_when_nothing_was_collected(self) -> None:
        assert cpu_profile.text_report({"functions": []}) == "No profile data collected"

    def test_the_text_form_says_when_a_watch_saw_no_busy_period(self) -> None:
        text = cpu_profile.text_report(
            {"functions": [HOT_ROW], "watch": {"triggered": False, "waited": 60.0}}
        )
        assert text.startswith("The main thread did not become busy within 60s")


class TestTheCapture:
    @pytest.mark.asyncio
    async def test_a_fixed_window_enables_records_and_restores(self) -> None:
        cdp = RecordingCdp()
        document = await cpu_profile._capture(cdp, "SESSION-1", 0.01, None)

        assert cdp.calls == [
            ("Profiler.enable", "SESSION-1"),
            ("Profiler.start", "SESSION-1"),
            ("Profiler.stop", "SESSION-1"),
            ("Profiler.disable", "SESSION-1"),
        ]
        assert document["samples"] == 5
        assert document["functions"][0] == HOT_ROW
        assert document["duration"] >= 0.01
        assert "watch" not in document

    @pytest.mark.asyncio
    async def test_a_watch_records_once_the_main_thread_is_busy(self) -> None:
        cdp = RecordingCdp(task_seconds=[1.0, 1.1, 2.0])
        document = await cpu_profile._capture(cdp, "SESSION-1", 0.01, 30.0)

        assert cdp.methods.count("Performance.getMetrics") == 3, "0.1s of tasks is not busy"
        assert cdp.methods[:3] == ["Profiler.enable", "Performance.enable", "Profiler.start"]
        assert cdp.methods[-3:] == ["Profiler.stop", "Performance.disable", "Profiler.disable"]
        assert document["watch"]["triggered"] is True
        assert document["functions"][0] == HOT_ROW

    @pytest.mark.asyncio
    async def test_a_watch_that_sees_nothing_reports_the_wait(self) -> None:
        cdp = RecordingCdp(task_seconds=[1.0, 1.0, 1.0])
        document = await cpu_profile._capture(cdp, "SESSION-1", 3600.0, 0.05)

        assert document["watch"]["triggered"] is False
        assert document["watch"]["waited"] >= 0.05
        assert document["duration"] < 60, "it recorded for --duration after a watch that timed out"
        assert "Profiler.stop" in cdp.methods

    @pytest.mark.asyncio
    async def test_a_watch_keeps_waiting_while_task_time_is_not_reported(self) -> None:
        cdp = RecordingCdp(task_seconds=[])
        document = await cpu_profile._capture(cdp, "SESSION-1", 3600.0, 0.05)

        assert document["watch"]["triggered"] is False
        assert cdp.methods.count("Performance.getMetrics") >= 2

    @pytest.mark.asyncio
    async def test_a_failed_read_still_stops_the_profiler_and_restores_the_domains(
        self,
    ) -> None:
        cdp = RecordingCdp(fails=("Performance.getMetrics",))
        with pytest.raises(TimeoutError, match=r"Performance\.getMetrics timed out"):
            await cpu_profile._capture(cdp, "SESSION-1", 0.01, 30.0)

        assert cdp.methods[-3:] == ["Profiler.stop", "Performance.disable", "Profiler.disable"]

    @pytest.mark.asyncio
    async def test_a_stop_that_fails_too_does_not_replace_the_first_failure(self) -> None:
        cdp = RecordingCdp(fails=("Performance.getMetrics", "Profiler.stop"))
        with pytest.raises(TimeoutError, match=r"Performance\.getMetrics timed out"):
            await cpu_profile._capture(cdp, "SESSION-1", 0.01, 30.0)

    def test_a_page_that_does_not_answer_is_exit_1_with_a_diagnostic(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import asyncio

        cdp = RecordingCdp(fails=("Performance.getMetrics",))

        class Session(HandlerSurface):
            def require_session(self) -> tuple[RecordingCdp, str]:
                return cdp, "SESSION-9"

            def submit(self, coro: Any, timeout: float | None = None) -> Any:
                return asyncio.run(coro)

        monkeypatch.setattr(
            curated, "capture_session", lambda *args: contextlib.nullcontext(Session())
        )
        monkeypatch.setattr(
            "browser_tools.verb_args.refuse_ambiguous_page", lambda *args, **kwargs: None
        )

        assert cli.main(["cpu-profile", "--watch"]) == cli.EXIT_OPERATIONAL

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "error: cpu-profile: the page did not answer a profiler call within 120s" in (
            captured.err
        )

    def test_the_verb_profiles_the_page_the_invocation_names(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import asyncio

        opened: list[tuple[Any, ...]] = []
        cdp = RecordingCdp()

        class Session(HandlerSurface):
            def require_session(self) -> tuple[RecordingCdp, str]:
                return cdp, "SESSION-9"

            def submit(self, coro: Any, timeout: float | None = None) -> Any:
                return asyncio.run(coro)

        @contextlib.contextmanager
        def capture_session(*args: Any) -> Iterator[Any]:
            opened.append(args)
            yield Session()

        monkeypatch.setattr(curated, "capture_session", capture_session)
        monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", "/nonexistent/registry.json")
        monkeypatch.setattr(
            "browser_tools.verb_args.refuse_ambiguous_page", lambda *args, **kwargs: None
        )

        code = cli.main(["cpu-profile", "web-01", "--target", "2", "--duration", "0.01"])

        assert code == cli.EXIT_OK
        assert [found[:2] for found in opened] == [("web-01", "2")]
        assert ("Profiler.start", "SESSION-9") in cdp.calls
        assert json.loads(capsys.readouterr().out)["functions"][0] == HOT_ROW

    def test_a_usage_error_is_raised_before_the_session_opens(self) -> None:
        @contextlib.contextmanager
        def never() -> Iterator[None]:
            raise AssertionError("the session was opened")
            yield

        args = argparse.Namespace(duration=0.0, watch=False, timeout=None)
        with pytest.raises(UsageError):
            cpu_profile.capture(args, never())


class TestTheCommandLine:
    def test_the_defaults(self) -> None:
        args = cli.build_parser().parse_args(["cpu-profile"])
        assert (args.duration, args.watch, args.timeout, args.format) == (
            cpu_profile.DEFAULT_DURATION,
            False,
            None,
            "json",
        )

    def test_it_takes_an_instance_a_page_and_an_external_browser(self) -> None:
        parse = cli.build_parser().parse_args
        assert parse(["cpu-profile", "web-01", "--target", "2"]).instance == "web-01"
        assert parse(["cpu-profile", "--endpoint", "http://127.0.0.1:9333"]).endpoint
        assert parse(["cpu-profile", "--chrome-profile", "/tmp/p"]).chrome_profile == "/tmp/p"

    @pytest.mark.parametrize(
        ("argv", "message"),
        [
            (["--duration", "0"], "--duration must be finite and positive"),
            (["--duration", "nan"], "--duration must be finite and positive"),
            (["--timeout", "3"], "--timeout applies to --watch"),
            (["--watch", "--timeout", "-1"], "--timeout must be finite and positive"),
        ],
    )
    def test_a_capture_that_cannot_run_is_a_usage_error(
        self, argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["cpu-profile", *argv]) == cli.EXIT_USAGE
        assert message in capsys.readouterr().err

    def test_check_accepts_a_watch_with_a_timeout(self) -> None:
        cpu_profile.check(2.0, True, 10.0)
        with pytest.raises(UsageError):
            cpu_profile.check(float("inf"), False, None)

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_it_prints_the_chosen_form(
        self, fmt: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = {"duration": 1.0, "samples": 5, "functions": [HOT_ROW]}
        monkeypatch.setattr(cpu_profile, "capture", lambda args, session: document)
        monkeypatch.setattr(
            "browser_tools.verb_args.refuse_ambiguous_page", lambda *args, **kwargs: None
        )

        assert cli.main(["cpu-profile", "--format", fmt]) == cli.EXIT_OK

        out = capsys.readouterr().out
        if fmt == "json":
            assert json.loads(out) == document
        else:
            assert out.startswith("Top functions by self-time:")

    def test_it_is_a_page_verb_and_not_a_step(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert "cpu-profile" in cli.KNOWN_VERBS
        assert "cpu-profile" in cli._PAGE_VERBS
        monkeypatch.setattr("browser_tools.lifecycle.read_instances", lambda **_: [])
        with pytest.raises(StepListError, match="'cpu-profile' cannot be a step"):
            step_list.validate("cpu-profile --duration 1\n")
