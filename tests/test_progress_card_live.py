"""The progress card in a real browser, drawn by the real supervisor process.

Skipped where no test Chrome is configured, and in CI, like the other tests that
spawn a supervisor.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time
from typing import TYPE_CHECKING, Any

import pytest

from browser_tools import cli
from browser_tools.core import registry as core_registry
from browser_tools.core.cdp_client import CDPClient, get_ws_url
from browser_tools.core.instance_status import query_targets
from browser_tools.core.progress_card import ProgressCard, ProgressStep, build_card_script
from browser_tools.core.supervisor import spawn_supervisor
from browser_tools.core.tab_marks import CardSource, TabMark, send_card
from browser_tools.lifecycle import CHROME_BINARY_ENV_VAR

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from browser_tools.core.instance_status import PageTarget

_CHROME = os.environ.get(CHROME_BINARY_ENV_VAR)

pytestmark = [
    pytest.mark.skipif(_CHROME is None, reason="no configured test Chrome binary"),
    pytest.mark.skipif(os.environ.get("CI") == "true", reason="launches a real browser"),
]

PAGE = "data:text/html,<title>{0}</title><button>{0}</button>"


def _until(check: Callable[[], bool], what: str, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, f"never saw: {what}"
        time.sleep(0.1)


class _Page:
    """The one tab, reached the way another debugging client reaches it."""

    def __init__(self, port: int, supervisor: subprocess.Popen[bytes]) -> None:
        self.port = port
        self.supervisor = supervisor

    def go(self, name: str) -> None:
        """Open another page, and wait until it is the one on show.

        Args:
            name: The page's title and button.
        """
        self.send("Page.navigate", {"url": PAGE.format(name)})
        _until(lambda: self.shows(name), name)

    def shows(self, name: str) -> bool:
        return self.value("document.querySelector('button')?.textContent") == name

    def value(self, expression: str) -> Any:
        answer = self.send("Runtime.evaluate", {"expression": expression})
        assert "exceptionDetails" not in answer, answer["exceptionDetails"]
        return answer["result"].get("value")

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        # Chrome's list can be empty for a moment while a page starts.
        tabs: list[PageTarget] = []
        _until(lambda: tabs.extend(query_targets(port=self.port)) or bool(tabs), "an open tab")
        target = tabs[0].target_id

        async def run() -> dict[str, Any]:
            cdp = CDPClient(ws_url=f"ws://127.0.0.1:{self.port}/devtools/page/{target}")
            await cdp.connect()
            try:
                return await cdp.send(method=method, params=params or {})
            finally:
                await cdp.close()

        return asyncio.run(run())

    def card(self) -> list[str]:
        """The card's text, read through its closed shadow root."""
        root = self.send("DOM.getDocument", {"depth": -1, "pierce": True})["root"]
        # A page that is still arriving may have no <html> yet, and so no card.
        pages = [node for node in root.get("children", []) if node["nodeName"] == "HTML"]
        inside = [node for html in pages for node in html.get("children", [])]
        hosts = [n for n in inside if "bt-progress" in str(n.get("attributes"))]
        assert len(hosts) <= 1
        return [text for host in hosts for text in _texts(host)]


def _texts(node: dict[str, Any]) -> list[str]:
    own = [node["nodeValue"]] if node["nodeName"] == "#text" else []
    inner = [*node.get("shadowRoots", []), *node.get("children", [])]
    return own + [text for child in inner for text in _texts(child)]


@pytest.fixture
def page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[_Page]:
    """A supervised browser with one tab, in a registry of its own.

    Args:
        tmp_path: Holds the registry, the settings and the browser's profile.
        monkeypatch: Points the command line at them.

    Yields:
        The tab.
    """
    assert _CHROME is not None
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    registry_path = str(tmp_path / "registry.json")
    monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", registry_path)
    # The border is off, as a person may set it: the card does not depend on it.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert cli.main(["window-border", "off"]) == 0
    browser = subprocess.Popen(
        [_CHROME, f"--remote-debugging-port={port}", f"--user-data-dir={tmp_path / 'profile'}",
         "--headless=new", "--no-first-run", "--password-store=basic", PAGE.format("first")],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    supervisor: subprocess.Popen[bytes] | None = None
    try:
        _until(lambda: bool(query_targets(port=port)), "an open tab")
        info = core_registry.register(
            working_dir="card", pid=browser.pid, browser_version="test",
            user_data_dir=str(tmp_path / "profile"), port_override=port,
            registry_path=registry_path,
        )
        supervisor = spawn_supervisor(
            port=port, name=info.name, registry_path=registry_path, draw_border=True
        )
        page = _Page(port, supervisor)
        _until(lambda: page.shows("first"), "the first page")
        yield page
    finally:
        for process in (supervisor, browser):
            if process is not None:
                process.terminate()
                process.wait(timeout=10)


def _progress(*argv: str) -> None:
    assert cli.main(["progress", *argv]) == 0


def test_the_card_follows_the_tab_and_goes_away(page: _Page) -> None:
    _progress("--step", "Waiting for the email", "--title", "Signing in to Claude")
    first = ["Signing in to Claude", "\u25cf", "Waiting for the email"]
    _until(lambda: page.card() == first, "the card")

    # It is sent every second; a page that has it keeps the one it has.
    host = "document.querySelector('[id^=bt-progress]')"
    page.value(f"window.drawn = {host}; 0")
    time.sleep(5)
    assert page.value(f"window.drawn === {host}") is True

    # Another page in the same tab, as a sign-in link opens.
    page.go("second")
    _until(lambda: page.card() == first, "the card on the next page")

    # A page that is left keeps no card, or going back would show an old one.
    left = f"window.dispatchEvent(new PageTransitionEvent('pagehide')); {host} === null"
    assert page.value(left) is True
    _until(lambda: page.card() == first, "the card, for the page is still here")

    # A page may wipe the card, replace its root or write itself anew.
    for wipe in (
        f"{host}.remove()",
        "document.replaceChild(document.documentElement.cloneNode(), document.documentElement)",
        "document.replaceChild(document.documentElement.cloneNode(true), document.documentElement)",
        "document.open(); document.write('<p>new</p>'); document.close()",
    ):
        page.value(f"window.drawn = {host}; {wipe}; 0")
        _until(lambda: page.value(f"{host} !== null && {host} !== window.drawn"), wipe)
        _until(lambda: page.card() == first, f"the card after {wipe}")

    _progress("--step", "Opening the link")
    second = [first[0], "\u2713", first[2], "\u25cf", "Opening the link"]
    _until(lambda: page.card() == second, "the second step")

    _progress("--clear")
    _until(lambda: page.card() == [], "no card")
    page.go("third")
    time.sleep(1.5)
    assert page.card() == []


def test_a_page_that_keeps_removing_the_card_stays_usable(page: _Page) -> None:
    page.value(
        "new MutationObserver(() => [...document.documentElement.children]"
        ".filter(e => e.id.startsWith('bt-progress')).forEach(e => { e.remove();"
        " window.removed = (window.removed || 0) + 1 }))"
        ".observe(document.documentElement, {childList: true})"
    )
    _progress("--step", "Waiting for the email")
    _until(lambda: page.value("window.removed") is not None, "a removed card")
    time.sleep(2)
    assert page.value("window.removed") <= 12


def test_a_page_with_names_of_its_own_gets_the_card(page: _Page) -> None:
    page.value("const performance = {}, Date = null, setTimeout = 0; 0")
    _progress("--step", "Waiting for the email")
    _until(lambda: page.card() != [], "the card")
    _progress("--clear")
    _until(lambda: page.card() == [], "the card leaving", seconds=8)


def test_a_frame_that_is_not_the_tabs_id_is_found(page: _Page) -> None:
    """Chrome prepares no page ahead for a tab that is debugged, so the id is wrong here."""
    card = ProgressCard(
        title="A", steps=(ProgressStep(text="Waiting", state="running"),), expires_at=9e9
    )
    target = query_targets(port=page.port)[0].target_id

    async def run() -> None:
        cdp = CDPClient(ws_url=get_ws_url(port=page.port, target_type="browser"))
        await cdp.connect()
        try:
            session = await cdp.send(
                "Target.attachToTarget", {"targetId": target, "flatten": True}
            )
            source = CardSource("web-01", lambda: {"another-id": card})
            source.refresh()
            mark = TabMark(session_id=session["sessionId"])
            await send_card(cdp, mark, "another-id", source)
        finally:
            await cdp.close()

    asyncio.run(run())
    assert "Waiting" in page.card()


def test_a_clock_that_is_set_back_keeps_no_card(page: _Page) -> None:
    steps = (ProgressStep(text="Waiting", state="running"),)
    card = ProgressCard(title="A", steps=steps, expires_at=time.time() + 300)
    # What the page sees when the clock went back a minute after the card was sent.
    page.value(build_card_script(name="web-01", card=card, sent_at=time.time() + 60) + "; 0")
    drawn = time.monotonic()
    assert page.card() != []
    _until(lambda: page.card() == [], "the card leaving", seconds=8)
    assert time.monotonic() - drawn < 5.5


def test_a_finished_card_leaves_when_the_supervisor_is_gone(page: _Page) -> None:
    _progress("--done", "Signed in")
    _until(lambda: "Signed in" in page.card(), "the card")
    page.supervisor.kill()
    page.supervisor.wait(timeout=10)
    _until(lambda: page.card() == [], "the card leaving", seconds=12)


def test_the_card_is_outside_what_a_snapshot_and_a_click_reach(page: _Page) -> None:
    _progress("--step", "Waiting for the email")
    _until(lambda: page.card() != [], "the card")
    tree = json.dumps(page.send("Accessibility.getFullAXTree"))
    assert "first" in tree
    assert "Waiting for the email" not in tree
    hit = page.send("Runtime.evaluate", {"expression": (
        "(() => { const r = [...document.documentElement.children]"
        ".find(e => e.id.startsWith('bt-progress')).getBoundingClientRect();"
        " return [r.top, innerWidth - r.right, r.width,"
        " document.elementFromPoint(r.left + 5, r.top + 5).id].join() })()"
    )})["result"]["value"]
    top, right, width, under = hit.split(",")
    assert (float(top), float(width)) == (16.0, 264.0)
    assert float(right) >= 16.0
    assert under == ""
