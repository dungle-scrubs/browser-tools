"""A Shared Instance refuses commands that name no page, and plain stops (#251).

Most tests register instances through ``browser_double`` (no browser starts),
force them live, and replace the page listing and each verb's downstream
call, so they read only the decision the CLI made before driving anything.
One drives a real headless browser, to show a named page is the page a verb
works on.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from browser_teardown import stop_or_kill
from idle_fixtures import browser_double as browser_double
from idle_fixtures import registry as registry
from live_cookies import browser_call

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
from browser_tools.devtools_http import fetch_devtools_json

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


@pytest.mark.parametrize("verb", VERB_NAMES)
def test_a_shared_instance_with_one_page_drives_the_page_it_checked(
    registry: str,
    browser_double: Launches,
    reached: Reached,
    steps: str,
    monkeypatch: pytest.MonkeyPatch,
    verb: str,
) -> None:
    """The one page the check saw is the verb's target, by its full ID (#276).

    The check and the attach are two reads of the browser. Passing the
    checked page on as ``--target`` means a page opened between them cannot
    be taken instead, and a checked page that closed fails the verb.

    Args:
        registry: The isolated registry.
        browser_double: The launch double.
        reached: The recorded downstream calls.
        steps: A step file for ``run``.
        monkeypatch: Replaces liveness and the page read.
        verb: The page verb under test.
    """
    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
    monkeypatch.setattr(profile_reuse, "fetch_devtools_json", target_list(PAGES[:1]))
    register("shared", shared=True, registry=registry)
    assert cli.main(verbs(steps)[verb]) == cli.EXIT_OK
    assert reached == [{"verb": verb, "target": PAGES[0]["id"], "url": None}]


def test_a_shared_instance_with_no_page_names_none(
    registry: str,
    browser_double: Launches,
    reached: Reached,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Shared Instance showing no page leaves the verb to report that, as before.

    Args:
        registry: The isolated registry.
        browser_double: The launch double.
        reached: The recorded downstream calls.
        monkeypatch: Replaces liveness and the page read.
    """
    monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
    monkeypatch.setattr(profile_reuse, "fetch_devtools_json", target_list(PAGES[2:]))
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


#: A page whose DOM never settles, so ``wait-stable`` on it cannot succeed.
BUSY_PAGE = (
    "data:text/html,<title>busy</title><body>"
    "<script>setInterval(() => document.body.append('x'), 50)</script></body>"
)

#: A static page, told apart from the busy one by its URL.
QUIET_PAGE = "data:text/html,<title>quiet</title><body>quiet page</body>"


def page_id(port: int, url: str) -> str:
    """The target ID of the page showing ``url``.

    Args:
        port: The browser's debugging port.
        url: The page's URL.

    Returns:
        The page's full target ID.
    """
    targets = fetch_devtools_json("127.0.0.1", port, "/json/list")
    (found,) = [t["id"] for t in targets if t.get("type") == "page" and t.get("url") == url]
    return found


def run_verb(capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, Any]:
    """Run one page verb through the CLI and read its document.

    Args:
        capsys: Reads stdout and stderr.
        *argv: The command line after ``bt``.

    Returns:
        The printed JSON document.
    """
    capsys.readouterr()
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK, captured.err
    return json.loads(captured.out)


def test_a_named_page_is_the_page_a_verb_works_on(
    registry: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A page verb on a real Shared Instance acts on the page it names (#261).

    Every handler verb opens its page through the same selection, so this
    drives three of them against a real headless browser with a busy page and
    a quiet one: each succeeds, and what it reports is the quiet page's.
    ``wait-stable`` would time out on the busy page, so its success is the
    selection at work rather than an echo of it. ``frames list`` also names
    the busy page, and must list it alone: a verb that ignored ``--target``
    would report the same default page for both names. Full target IDs are
    used, since an all-digit short ID would read as a page index.

    Args:
        registry: The isolated registry.
        capsys: Reads each verb's document.
    """
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    instance = lifecycle.launch(
        name="pages", headless=True, registry_path=registry, browser_args=[BUSY_PAGE]
    )
    try:
        asyncio.run(browser_call(instance.port, "Target.createTarget", {"url": QUIET_PAGE}))
        quiet = page_id(instance.port, QUIET_PAGE)
        busy = page_id(instance.port, BUSY_PAGE)
        raw = json.loads(Path(registry).read_text())
        raw[instance.name]["shared"] = True
        Path(registry).write_text(json.dumps(raw))

        listed = run_verb(capsys, "frames", "list", "--target", quiet)["frames"]
        assert QUIET_PAGE in listed
        assert BUSY_PAGE not in listed
        listed = run_verb(capsys, "frames", "list", "--target", busy)["frames"]
        assert BUSY_PAGE in listed
        assert QUIET_PAGE not in listed
        selected = run_verb(capsys, "frames", "select", "quiet", "--target", quiet)["selected"]
        assert f"URL: {QUIET_PAGE}" in selected
        stable = run_verb(
            capsys, "wait-stable", "--target", quiet, "--timeout-ms", "5000", "--stable-ms", "300"
        )
        assert stable["result"].startswith("DOM stable")
    finally:
        stop_or_kill(instance, registry)


def run_after_the_check(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Change the browser's pages right after the shared-page check answers.

    Args:
        monkeypatch: Wraps the check.
        change: Called with the page ID the check answered.
    """
    check = profile_reuse.refuse_ambiguous_shared_page

    def checked_then_changed(instance: str | None, registry_path: str | None) -> str | None:
        page = check(instance, registry_path)
        change(page)
        return page

    monkeypatch.setattr(profile_reuse, "refuse_ambiguous_shared_page", checked_then_changed)


@pytest.mark.parametrize("change", ["opened", "closed"])
def test_a_page_changed_after_the_check_is_never_driven_instead(
    registry: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    """On a real Shared Instance, the verb drives the checked page or fails (#276).

    The check sees one page. Before the verb attaches, a second page opens,
    or the checked page closes and another opens in its place. ``eval`` then
    reads the page it attached to: the checked one, or nothing.

    Args:
        registry: The isolated registry.
        monkeypatch: Wraps the check.
        capsys: Reads the verb's document.
        change: Whether the second page joins the checked one or replaces it.
    """
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    instance = lifecycle.launch(
        name="pages", headless=True, registry_path=registry, browser_args=[QUIET_PAGE]
    )
    try:
        raw = json.loads(Path(registry).read_text())
        raw[instance.name]["shared"] = True
        Path(registry).write_text(json.dumps(raw))

        def alter(page: str | None) -> None:
            assert page == page_id(instance.port, QUIET_PAGE)
            asyncio.run(browser_call(instance.port, "Target.createTarget", {"url": BUSY_PAGE}))
            if change == "closed":
                asyncio.run(browser_call(instance.port, "Target.closeTarget", {"targetId": page}))

        run_after_the_check(monkeypatch, alter)
        capsys.readouterr()
        code = cli.main(["eval", "location.href"])
        captured = capsys.readouterr()
        if change == "opened":
            assert code == cli.EXIT_OK, captured.err
            assert QUIET_PAGE in captured.out
        else:
            assert code == cli.EXIT_OPERATIONAL
            assert BUSY_PAGE not in captured.out
    finally:
        stop_or_kill(instance, registry)
