"""A Shared Instance refuses commands that name no page, and plain stops (#251).

Each test registers instances through ``browser_double`` (no browser starts),
forces them live, and replaces the page listing and each verb's downstream
call, so it reads only the decision the CLI made before driving anything.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from idle_fixtures import browser_double as browser_double
from idle_fixtures import registry as registry

from browser_tools import (
    captures,
    cli,
    curated,
    events,
    lifecycle,
    list_verbs,
    login,
    passthrough,
    profile_reuse,
    step_run,
)
from browser_tools.lifecycle import LifecycleError

if TYPE_CHECKING:
    from idle_fixtures import Launches

PAGES = [
    {
        "id": "AAAA1111222233334444555566667777",
        "type": "page",
        "url": "https://one.test/",
        "title": "One",
    },
    {
        "id": "BBBB1111222233334444555566667777",
        "type": "page",
        "url": "https://two.test/",
        "title": "Two",
    },
    {"id": "CCCC1111222233334444555566667777", "type": "service_worker", "url": "", "title": ""},
]


def target_list(pages: list[dict[str, Any]]) -> Any:
    """A stand-in for the DevTools ``/json/list`` read that answers ``pages``.

    Args:
        pages: The targets the browser reports.

    Returns:
        A function with ``fetch_devtools_json``'s signature.
    """

    def fetch(host: str, port: int, path: str, *, timeout: float = 2.0) -> Any:
        assert (host, path) == ("127.0.0.1", "/json/list")
        return pages

    return fetch


#: The verbs that gained --target in #251, mapped to their ``curated`` function.
HANDLER_VERBS = {
    "wait-idle": "wait_idle",
    "wait-stable": "wait_stable",
    "detect": "detect",
    "frames list": "frames_list",
    "frames select": "frames_select",
    "frames reset": "frames_reset",
    "storage get": "storage_get",
    "screencast": "screencast",
}

#: Each downstream call a verb made, with the page selection it carried.
Reached = list[dict[str, Any]]


@pytest.fixture
def two_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every registered instance is live and shows two pages.

    Args:
        monkeypatch: Replaces liveness and the page list.
    """
    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
    monkeypatch.setattr(profile_reuse, "fetch_devtools_json", target_list(PAGES))


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> Reached:
    """Replace each verb's downstream call and record the page it selected.

    Args:
        monkeypatch: Replaces each verb's downstream call.

    Returns:
        The calls, in order.
    """
    calls: Reached = []

    def record(verb: str, result: Any = None) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            calls.append({"verb": verb, "target": kwargs.get("target"), "url": kwargs.get("url")})
            return {"ok": True} if result is None else result

        return call

    monkeypatch.setattr(curated, "snapshot", record("snapshot"))
    monkeypatch.setattr(curated, "eval_js", record("eval"))
    monkeypatch.setattr(step_run, "run", record("run", ({"run": {"status": "ok"}}, True)))
    monkeypatch.setattr(passthrough, "send", record("raw"))
    monkeypatch.setattr(events, "wait", record("wait"))
    monkeypatch.setattr(list_verbs, "console_list", record("console-list"))
    monkeypatch.setattr(lifecycle, "stop", record("stop", "stopped"))
    monkeypatch.setattr(captures, "trace", record("trace", ({"run": {"status": "ok"}}, True)))
    monkeypatch.setattr(login, "login", record("login"))
    for verb, function in HANDLER_VERBS.items():
        monkeypatch.setattr(curated, function, record(verb))
    return calls


def register(name: str, *, shared: bool, registry: str) -> str:
    """Register one visible instance, shared or not, and return its name.

    Args:
        name: The instance and profile name.
        shared: Whether to mark it shared.
        registry: The isolated registry.

    Returns:
        The registered name.
    """
    instance = lifecycle.launch(name=name, profile=name, registry_path=registry)
    raw = json.loads(Path(registry).read_text())
    if shared:
        raw[instance.name]["shared"] = True
    Path(registry).write_text(json.dumps(raw))
    return instance.name


@pytest.fixture
def steps(tmp_path: Path) -> str:
    path = tmp_path / "steps.txt"
    path.write_text("snapshot\n")
    return str(path)


def verbs(steps: str) -> dict[str, list[str]]:
    """Each page verb's command line, naming no page.

    Args:
        steps: A step file for ``run``.

    Returns:
        Each verb's arguments, by verb.
    """
    here = str(Path(steps).parent)
    return {
        "snapshot": ["snapshot"],
        "eval": ["eval", "1"],
        "run": ["run", steps],
        "raw": ["Runtime.evaluate", '{"expression": "1"}'],
        "wait": ["wait", "--event", "Page.loadEventFired"],
        "console-list": ["console-list"],
        "trace": ["trace", "--out", f"{here}/trace.json", "--duration", "1"],
        "login": ["login", "--account", "shop"],
        "wait-idle": ["wait-idle"],
        "wait-stable": ["wait-stable"],
        "detect": ["detect"],
        "frames list": ["frames", "list"],
        "frames select": ["frames", "select", "checkout"],
        "frames reset": ["frames", "reset"],
        "storage get": ["storage", "get"],
        "screencast": ["screencast", "--dir", here],
    }


VERB_NAMES = [
    "snapshot",
    "eval",
    "run",
    "raw",
    "wait",
    "console-list",
    "trace",
    "login",
    *HANDLER_VERBS,
]


@pytest.mark.parametrize("verb", VERB_NAMES)
def test_a_shared_instance_with_two_pages_refuses_a_verb_that_names_none(
    registry: str,
    browser_double: Launches,
    two_pages: None,
    reached: Reached,
    steps: str,
    capsys: pytest.CaptureFixture[str],
    verb: str,
) -> None:
    register("shared", shared=True, registry=registry)
    capsys.readouterr()
    assert cli.main(verbs(steps)[verb]) == cli.EXIT_OPERATIONAL
    err = capsys.readouterr().err
    assert "--target" in err
    assert "[1] AAAA1111  https://one.test/" in err
    assert "[2] BBBB1111  https://two.test/" in err
    assert reached == []


def test_a_shared_instance_with_two_pages_refuses_an_attach_that_names_none(
    registry: str,
    browser_double: Launches,
    two_pages: None,
    reached: Reached,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``attach`` streams one page's events, so on a shared browser it names one.

    Args:
        registry: The isolated registry.
        browser_double: Records launches instead of starting Chrome.
        two_pages: Every instance is live and shows two pages.
        reached: Records any downstream call.
        capsys: Captures the refusal.
    """
    register("shared", shared=True, registry=registry)
    capsys.readouterr()
    assert cli.main(["attach", "+Page.loadEventFired"]) == cli.EXIT_OPERATIONAL
    err = capsys.readouterr().err
    assert "--target" in err
    assert "[1] AAAA1111  https://one.test/" in err
    assert reached == []


@pytest.mark.parametrize("verb", VERB_NAMES)
def test_a_shared_instance_takes_a_verb_that_names_its_page(
    registry: str,
    browser_double: Launches,
    two_pages: None,
    reached: Reached,
    steps: str,
    capsys: pytest.CaptureFixture[str],
    verb: str,
) -> None:
    register("shared", shared=True, registry=registry)
    assert cli.main([*verbs(steps)[verb], "--target", "BBBB1111"]) == cli.EXIT_OK
    assert reached == [{"verb": verb, "target": "BBBB1111", "url": None}]


def test_a_shared_instance_takes_a_page_named_by_url(
    registry: str,
    browser_double: Launches,
    two_pages: None,
    reached: Reached,
) -> None:
    register("shared", shared=True, registry=registry)
    assert cli.main(["eval", "1", "--url", "two.test"]) == cli.EXIT_OK
    assert reached == [{"verb": "eval", "target": None, "url": "two.test"}]


@pytest.mark.parametrize("verb", ["snapshot", "eval", "run"])
def test_an_unshared_instance_with_two_pages_still_takes_the_first_page(
    registry: str,
    browser_double: Launches,
    two_pages: None,
    reached: Reached,
    steps: str,
    verb: str,
) -> None:
    # Regression: before #251 these took --target 1, and an unshared instance
    # keeps that.
    register("solo", shared=False, registry=registry)
    assert cli.main(verbs(steps)[verb]) == cli.EXIT_OK
    assert reached == [{"verb": verb, "target": None, "url": None}]


def test_a_shared_instance_with_one_page_takes_it(
    registry: str,
    browser_double: Launches,
    reached: Reached,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
    monkeypatch.setattr(profile_reuse, "fetch_devtools_json", target_list(PAGES[:1]))
    register("shared", shared=True, registry=registry)
    assert cli.main(["snapshot"]) == cli.EXIT_OK
    assert reached == [{"verb": "snapshot", "target": None, "url": None}]


@pytest.mark.parametrize(
    "failure",
    [ConnectionRefusedError("refused"), TimeoutError("timed out"), ValueError("not JSON")],
    ids=lambda failure: type(failure).__name__,
)
def test_a_shared_instance_whose_pages_cannot_be_read_refuses(
    registry: str,
    browser_double: Launches,
    reached: Reached,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
) -> None:
    """An unreadable page list fails closed rather than driving page 1.

    Args:
        registry: The isolated registry.
        browser_double: The launch double.
        reached: The recorded downstream calls.
        monkeypatch: Replaces the page read.
        capsys: Captures the refusal.
        failure: How the page read fails.
    """

    def fail(host: str, port: int, path: str, *, timeout: float = 2.0) -> Any:
        raise failure

    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
    monkeypatch.setattr(profile_reuse, "fetch_devtools_json", fail)
    register("shared", shared=True, registry=registry)
    assert cli.main(["snapshot"]) == cli.EXIT_OPERATIONAL
    assert reached == []
    assert "could not be listed" in capsys.readouterr().err


class TestStop:
    def test_a_plain_stop_of_a_shared_instance_names_target_and_all(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        name = register("shared", shared=True, registry=registry)
        capsys.readouterr()
        assert cli.main(["stop", name]) == cli.EXIT_USAGE
        err = capsys.readouterr().err
        assert "--target" in err
        assert "--all" in err
        assert reached == []

    def test_an_omitted_name_resolves_to_the_shared_instance(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
    ) -> None:
        register("shared", shared=True, registry=registry)
        assert cli.main(["stop"]) == cli.EXIT_USAGE
        assert reached == []

    def test_stop_target_closes_one_page(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
    ) -> None:
        name = register("shared", shared=True, registry=registry)
        assert cli.main(["stop", name, "--target", "BBBB1111"]) == cli.EXIT_OK
        assert reached == [{"verb": "stop", "target": "BBBB1111", "url": None}]

    def test_stop_all_stops_the_browser(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
    ) -> None:
        name = register("shared", shared=True, registry=registry)
        assert cli.main(["stop", name, "--all"]) == cli.EXIT_OK
        assert reached == [{"verb": "stop", "target": None, "url": None}]

    def test_target_with_all_is_a_usage_error(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
    ) -> None:
        name = register("solo", shared=False, registry=registry)
        assert cli.main(["stop", name, "--all", "--target", "1"]) == cli.EXIT_USAGE
        assert reached == []

    def test_a_reuse_cannot_share_the_instance_between_the_check_and_the_stop(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The shared check and the stop hold one registry lock.

        A reuse marks its holder shared under the registry lock. Here one tries
        right after the check read the entry: it must wait until the stop is
        done, so a plain stop never closes a browser another agent now shares.

        Args:
            registry: The isolated registry.
            browser_double: Records launches instead of starting Chrome.
            two_pages: Every instance is live and shows two pages.
            reached: Replaces the stop itself.
            monkeypatch: Stages the race and records the stop.
        """
        name = register("solo", shared=False, registry=registry)
        events: list[str] = []
        markers: list[threading.Thread] = []
        read_entry = profile_reuse._entry  # pyright: ignore[reportPrivateUsage]

        def mark_shared() -> None:
            with lifecycle.registry_lock(registry):
                raw = json.loads(Path(registry).read_text())
                raw[name]["shared"] = True
                Path(registry).write_text(json.dumps(raw))
                events.append("marked")

        def read_then_race(*args: Any, **kwargs: Any) -> Any:
            found = read_entry(*args, **kwargs)
            marker = threading.Thread(target=mark_shared, daemon=True)
            marker.start()
            marker.join(timeout=0.5)
            markers.append(marker)
            return found

        def stop(**_: Any) -> str:
            events.append("stopped")
            return "stopped"

        monkeypatch.setattr(profile_reuse, "_entry", read_then_race)
        monkeypatch.setattr(lifecycle, "stop", stop)
        assert cli.main(["stop", name]) == cli.EXIT_OK
        markers[0].join(timeout=10)
        assert events == ["stopped", "marked"]

    @pytest.mark.parametrize("flags", [[], ["--all"]], ids=["plain", "all"])
    def test_an_unshared_instance_stops_as_before(
        self,
        registry: str,
        browser_double: Launches,
        two_pages: None,
        reached: Reached,
        flags: list[str],
    ) -> None:
        name = register("solo", shared=False, registry=registry)
        assert cli.main(["stop", name, *flags]) == cli.EXIT_OK
        assert reached == [{"verb": "stop", "target": None, "url": None}]


def test_status_reports_shared_for_every_chrome_instance(
    registry: str,
    browser_double: Launches,
    two_pages: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(lifecycle.core_status, "query_targets", lambda port: [])
    shared = register("shared", shared=True, registry=registry)
    solo = register("solo", shared=False, registry=registry)
    capsys.readouterr()
    assert cli.main(["status"]) == cli.EXIT_OK
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)}
    assert rows[shared]["shared"] is True
    assert rows[solo]["shared"] is False


@pytest.mark.parametrize("verb", list(HANDLER_VERBS))
def test_target_reaches_the_handler_session(
    registry: str,
    browser_double: Launches,
    monkeypatch: pytest.MonkeyPatch,
    steps: str,
    capsys: pytest.CaptureFixture[str],
    verb: str,
) -> None:
    # The handler session is where the page is chosen. Recording the spec it
    # was opened with, and stopping there, shows --target got all the way.
    register("solo", shared=False, registry=registry)
    opened: list[str | None] = []

    def session(port: object, spec: str | None, **kwargs: object) -> object:
        opened.append(spec)
        raise LifecycleError("stopped at the handler session")

    monkeypatch.setattr(curated, "_resolve_port", lambda *args: 9555)
    monkeypatch.setattr(curated, "_cdp_handler_session", session)
    assert cli.main([*verbs(steps)[verb], "--target", "BBBB1111"]) == cli.EXIT_OPERATIONAL
    assert "stopped at the handler session" in capsys.readouterr().err
    assert opened == ["BBBB1111"]
