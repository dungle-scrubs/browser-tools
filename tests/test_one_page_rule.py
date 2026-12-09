"""One rule for choosing a page: several pages and no selector is a refusal (#286).

Raw passthrough, `screenshot` and the event and list verbs already refused
when several pages were open and the caller chose none. The handler-routed
verbs and `run` drove the first page instead, without saying so. These drive
a real headless browser, because the rule is about which page a verb reaches.
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import TYPE_CHECKING

import pytest
from browser_teardown import stop_or_kill
from idle_fixtures import registry as registry
from live_cookies import browser_call
from test_shared_instance import page_id, run_verb

from browser_tools import cli, lifecycle

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ONE = (
    "data:text/html,<title>one</title><body><button>Press</button>"
    "<input aria-label='Field'></body>"
)
TWO = "data:text/html,<title>two</title><body>second page</body>"


# A real headless browser showing ONE, on the test's own registry.
@pytest.fixture
def browser(registry: str) -> Iterator[lifecycle.ExtendedInstance]:
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    instance = lifecycle.launch(
        name="pages", headless=True, registry_path=registry, browser_args=[ONE]
    )
    try:
        yield instance
    finally:
        stop_or_kill(instance, registry)


def _uid(tree: str, role: str) -> str:
    found = re.search(rf"\[uid=([^\s\]]+)\] {role}", tree)
    assert found, tree
    return found[1]


def test_one_page_needs_no_selector(
    browser: lifecycle.ExtendedInstance, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = run_verb(capsys, "snapshot")["snapshot"]
    assert "Press" in tree
    assert run_verb(capsys, "eval", "document.title")["value"] == "one"


def test_several_pages_and_no_selector_is_refused(
    browser: lifecycle.ExtendedInstance, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # The UIDs are read while one page is open, so without the refusal each
    # command below would succeed on that page.
    tree = run_verb(capsys, "snapshot")["snapshot"]
    button, field = _uid(tree, "button"), _uid(tree, "textbox")
    steps = tmp_path / "steps"
    steps.write_text("eval document.title\n")
    asyncio.run(browser_call(browser.port, "Target.createTarget", {"url": TWO}))
    ids = sorted([page_id(browser.port, ONE), page_id(browser.port, TWO)])

    for argv in (
        ["snapshot"],
        ["click", "--uid", button],
        ["fill", "--uid", field, "--text", "typed"],
        ["eval", "document.title"],
        ["wait-idle"],
        ["frames", "list"],
        ["storage", "get"],
        ["run", str(steps)],
    ):
        capsys.readouterr()
        code = cli.main(argv)
        captured = capsys.readouterr()
        assert code == cli.EXIT_OPERATIONAL, f"{argv} chose a page by itself: {captured.out}"
        assert captured.out == "", argv
        assert "Multiple page targets found" in captured.err, argv
        assert f"[1] {ids[0][:8]}" in captured.err, argv
        assert f"[2] {ids[1][:8]}" in captured.err, argv

    assert run_verb(capsys, "eval", "document.querySelector('input').value", "--url", "one")[
        "value"
    ] == "", "a refused fill still typed into a page"


def test_a_selector_still_chooses_among_several(
    browser: lifecycle.ExtendedInstance, capsys: pytest.CaptureFixture[str]
) -> None:
    asyncio.run(browser_call(browser.port, "Target.createTarget", {"url": TWO}))
    titles = {page_id(browser.port, ONE): "one", page_id(browser.port, TWO): "two"}
    first, second = sorted(titles)

    assert run_verb(capsys, "eval", "document.title", "--target", "1")["value"] == titles[first]
    assert run_verb(capsys, "eval", "document.title", "--target", "2")["value"] == titles[second]
    assert run_verb(capsys, "eval", "document.title", "--url", "two")["value"] == "two"
    assert "second page" in run_verb(capsys, "snapshot", "--target", page_id(browser.port, TWO))[
        "snapshot"
    ]
