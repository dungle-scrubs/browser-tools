"""`navigate --wait` waits on the session that navigated, and `navigate` is a step.

Before this, a caller ran `navigate` and then a separate `wait-idle`, which
is a second connection, and a Step List had to use a raw `Page.navigate`.
The wait here reuses the handler tools `wait-idle` and `wait-stable` run, so
it reads the page's current state and cannot miss a load that already fired.
"""

from __future__ import annotations

import json

import pytest
from doubles import CuratedHandler as FakeHandler
from test_curated_verbs import _entry, _seed

from browser_tools import cli, curated, curated_checks, curated_defaults, manual, step_list
from browser_tools.lifecycle import LifecycleError
from browser_tools.step_list import StepListError
from browser_tools.tool_response import make_error, make_text
from browser_tools.usage import UsageError

NAVIGATED = make_text(json.dumps({"frameId": "F1", "loaderId": "L1"}))


# The fake handler over ``curated.CDPHandler``, on a one-instance registry.
@pytest.fixture
def handler_double(monkeypatch, tmp_path):
    FakeHandler.instances = []
    FakeHandler.tool_responses = {}
    FakeHandler.native_responses = {"navigate": NAVIGATED}
    monkeypatch.setattr(curated, "CDPHandler", FakeHandler)
    registry_path = str(tmp_path / "registry.json")
    _seed(registry_path, {"only-01": _entry()})
    yield registry_path
    FakeHandler.tool_responses = {}
    FakeHandler.native_responses = {}


def _navigate(registry_path: str, **kwargs) -> dict:
    return curated.navigate(
        instance=None, destination="https://example.com", registry_path=registry_path, **kwargs
    )


class TestTheWaitRunsOnTheSessionThatNavigated:
    @pytest.mark.parametrize(
        ("wait", "tool", "arguments"),
        [
            (
                "idle",
                "wait_idle",
                {
                    "timeout_ms": curated_defaults.DEFAULT_WAIT_TIMEOUT_MS,
                    "idle_ms": curated_defaults.DEFAULT_IDLE_MS,
                },
            ),
            (
                "stable",
                "wait_stable",
                {
                    "timeout_ms": curated_defaults.DEFAULT_WAIT_TIMEOUT_MS,
                    "stable_ms": curated_defaults.DEFAULT_STABLE_MS,
                },
            ),
        ],
    )
    def test_it_runs_the_wait_verbs_tool_with_that_verbs_defaults(
        self, wait, tool, arguments, handler_double
    ):
        FakeHandler.tool_responses = {tool: "waited 40ms"}
        result = _navigate(handler_double, wait=wait)

        assert len(FakeHandler.instances) == 1, "the wait opened a second session"
        session = FakeHandler.instances[0]
        assert session.native_calls == [("navigate", {"url": "https://example.com"})]
        assert session.tool_calls == [(tool, arguments)]
        assert result["wait"] == {"for": wait, "result": "waited 40ms"}
        assert result["frameId"] == "F1"

    def test_the_default_does_not_wait(self, handler_double):
        result = _navigate(handler_double)
        assert FakeHandler.instances[0].tool_calls == []
        assert "wait" not in result

    def test_a_failed_wait_says_the_navigation_was_sent(self, handler_double):
        FakeHandler.tool_responses = {"wait_idle": LifecycleError("E008: wait_idle timed out")}
        with pytest.raises(LifecycleError) as caught:
            _navigate(handler_double, wait="idle")
        message = str(caught.value)
        assert "the navigation to https://example.com was sent" in message
        assert "--wait idle failed" in message
        assert "E008" in message

    def test_a_failed_navigation_is_not_waited_on(self, handler_double):
        FakeHandler.native_responses = {"navigate": make_error("net::ERR_NAME_NOT_RESOLVED")}
        with pytest.raises(LifecycleError, match="ERR_NAME_NOT_RESOLVED"):
            _navigate(handler_double, wait="idle")
        assert FakeHandler.instances[0].tool_calls == []

    def test_an_unknown_wait_is_refused_before_anything_is_sent(self, handler_double):
        with pytest.raises(UsageError, match="idle, stable, none"):
            _navigate(handler_double, wait="load")
        assert FakeHandler.instances == []


class TestTheCommandLine:
    def test_wait_defaults_to_none(self):
        args = cli.build_parser().parse_args(["navigate", "https://example.com"])
        assert args.wait == curated_checks.WAIT_NONE

    @pytest.mark.parametrize("wait", curated_checks.NAVIGATE_WAITS)
    def test_each_value_parses(self, wait):
        args = cli.build_parser().parse_args(["navigate", "https://example.com", "--wait", wait])
        assert args.wait == wait

    def test_another_value_is_a_usage_error(self, capsys):
        with pytest.raises(SystemExit) as stopped:
            cli.main(["navigate", "https://example.com", "--wait", "load"])
        assert stopped.value.code == 2
        assert "argument --wait: invalid choice: 'load'" in capsys.readouterr().err

    def test_the_value_reaches_the_verb(self, monkeypatch):
        seen: dict = {}

        def record(**kwargs):
            seen.update(kwargs)
            return {}

        monkeypatch.setattr(curated, "navigate", record)
        assert cli.main(["navigate", "https://example.com", "--wait", "stable"]) == 0
        assert seen["wait"] == "stable"
        assert seen["destination"] == "https://example.com"


# No registered instance, so the destination is not read as an instance name.
@pytest.fixture
def no_instances(monkeypatch):
    monkeypatch.setattr("browser_tools.lifecycle.read_instances", lambda **_: [])


@pytest.mark.usefixtures("no_instances")
class TestNavigateIsAStep:
    def test_a_step_list_takes_it(self):
        (step,) = step_list.validate("navigate https://example.com --wait idle\n")
        assert step.args is not None
        assert step.args.command == "navigate"
        assert step.args.destination == "https://example.com"
        assert step.args.wait == "idle"

    def test_a_step_cannot_carry_its_own_dialog_policy(self):
        with pytest.raises(StepListError, match="--dialog"):
            step_list.validate("navigate https://example.com --dialog accept\n")

    def test_a_step_without_a_destination_is_refused(self):
        with pytest.raises(StepListError, match="navigate requires destination"):
            step_list.validate("navigate\n")

    def test_the_step_runs_on_the_runs_session(self, monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError("a step tried to open a second session")

        monkeypatch.setattr(curated, "_resolve_port", refuse)
        FakeHandler.instances = []
        monkeypatch.setattr(FakeHandler, "native_responses", {"navigate": NAVIGATED})
        monkeypatch.setattr(FakeHandler, "tool_responses", {})
        session = FakeHandler("http://127.0.0.1:9222")
        (step,) = step_list.validate("navigate https://example.com --wait stable\n")
        assert step.args is not None

        result = cli.step_envelope(step.args, None, handler=session)

        assert session.native_calls == [("navigate", {"url": "https://example.com"})]
        assert [name for name, _ in session.tool_calls] == ["wait_stable"]
        assert result["wait"]["for"] == "stable"
        assert not session.stopped


class TestTheManualDescribesIt:
    def test_the_entry_gives_the_values_and_the_default(self):
        entry = " ".join(manual.section(manual.guide_text(), "CURATED VERBS").split())
        assert "navigate <URL> [--wait idle|stable|none]" in entry
        assert "--wait none is the default" in entry
        assert "the message says the navigation was sent" in entry
        assert "navigate is a step too" in entry
