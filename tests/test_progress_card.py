"""How the supervisor puts a progress card on a tab, over a stand-in for CDP."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

from browser_tools.core import marker_scripts, tab_marks
from browser_tools.core.errors import CDPError
from browser_tools.core.progress_card import (
    ProgressCard,
    ProgressStep,
    build_card_script,
)

if TYPE_CHECKING:

    from browser_tools.core.cdp_client import CDPClient



def _card(text: str) -> ProgressCard:
    step = ProgressStep(text=text, state="running")
    return ProgressCard(title="Signing in", steps=(step,), expires_at=9e9)


class _FakeCDP:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fails = False
        self.frame = "T1"
        self.held = 0

    async def send(
        self,
        method: str,
        session_id: str,
        timeout: float,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        # A stuck tab must not hold the card, and nothing stays registered in Chrome.
        assert (session_id, timeout > 0) == ("S1", True)
        if params.get("expression") == "document.documentElement":
            self.held += 1
            if self.fails:
                raise TimeoutError
            return {"result": {"objectId": "O1"}}
        if method == "DOM.describeNode":
            assert (params["objectId"], params["depth"]) == ("O1", 0)
            return {"node": {"frameId": self.frame}}
        if method == "Runtime.releaseObjectGroup":
            self.held = 0
            return {}
        if method == "Page.createIsolatedWorld":
            if params["frameId"] != self.frame:
                raise CDPError(-32602, "No frame for given id found")
            return {"executionContextId": 7}
        assert (method, params["contextId"]) == ("Runtime.evaluate", 7)
        self.sent.append(params["expression"])
        if self.fails:
            raise TimeoutError
        return {"result": {}}


class _AnyTimeout:
    """The border's calls, which carry no deadline."""

    async def send(self, **_kwargs: object) -> dict[str, Any]:
        return {"identifier": "1"}


class _Tab:
    """One marked tab and the cards its supervisor reads."""

    def __init__(self) -> None:
        self.cdp = _FakeCDP()
        self.cards: dict[str, ProgressCard] = {}
        self.source = tab_marks.CardSource("web-01", lambda: dict(self.cards))
        self.mark = tab_marks.TabMark(session_id="S1")

    def look(self) -> list[str]:
        """One pass of the supervisor's loop; returns the scripts it sent."""
        self.cdp.sent.clear()
        self.source.refresh()

        async def run() -> None:
            for target in self.source.due({"T1": self.mark}):
                await tab_marks.send_card(
                    cast("CDPClient", self.cdp), self.mark, target, self.source
                )

        asyncio.run(run())
        return list(self.cdp.sent)


class TestCardFollowsTheStore:
    def test_a_card_is_sent_at_every_look_so_the_next_page_gets_it(self) -> None:
        tab = _Tab()
        assert tab.look() == []
        tab.cards["T1"] = _card("One")
        for _ in range(2):
            (script,) = tab.look()
            assert '"text": "One"' in script
        tab.cards["T1"] = _card("Two")
        (script,) = tab.look()
        assert '"text": "Two"' in script

    def test_a_cleared_card_is_not_sent_again(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        tab.look()
        tab.cards.clear()
        assert tab.look() == []

    def test_a_page_chrome_prepared_ahead_gets_the_card(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        # Its frame id is not the tab's; going back, it is again.
        for frame in ("T1", "F9", "F10", "T1"):
            tab.cdp.frame = frame
            assert [len(tab.look()), len(tab.look())] == [1, 1]
            assert tab.cdp.held == 0
        # A handle whose answer came too late is given back all the same.
        tab.cdp.frame, tab.cdp.fails = "F9", True
        assert tab.look() == []
        assert tab.cdp.held == 0

    def test_a_tab_that_did_not_answer_is_asked_again(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        tab.cdp.fails = True
        assert len(tab.look()) == 1
        assert len(tab.look()) == 1

    def test_the_border_does_not_wait_for_a_card(self) -> None:
        tab = _Tab()
        scripts = marker_scripts.MarkerScripts.for_instance("web-01")

        async def run() -> None:
            async with tab.mark.card_lock:
                await asyncio.wait_for(
                    tab_marks.set_tab_border(
                        cast("CDPClient", _AnyTimeout()), tab.mark, True, scripts
                    ),
                    1,
                )

        asyncio.run(run())
        assert tab.mark.border_script is not None

    def test_a_tab_that_has_yet_to_answer_is_left_for_the_next_look(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        tab.source.refresh()

        async def run() -> int:
            async with tab.mark.card_lock:
                return len(tab.source.due({"T1": tab.mark}))

        assert asyncio.run(run()) == 0
        assert len(tab.look()) == 1

    def test_an_unreadable_store_keeps_the_last_cards(self) -> None:
        def read() -> dict[str, ProgressCard]:
            if fail:
                raise OSError
            return {"T1": _card("One")}

        fail = False
        source = tab_marks.CardSource("web-01", read)
        fail = True
        source.refresh()
        assert set(source.cards) == {"T1"}


class TestScripts:
    def test_text_reaches_the_page_as_data(self) -> None:
        script = build_card_script(name="web-01", card=_card('"</script><b>`${x}'), sent_at=0)
        assert "innerHTML" not in script
        assert '\\"</script><b>`${x}' in script

    def test_two_instances_draw_two_elements(self) -> None:
        names = ("web-01", "web-02")
        scripts = {build_card_script(name=n, card=_card("One"), sent_at=0) for n in names}
        assert len(scripts) == 2

    def test_a_card_stays_a_few_seconds_after_it_was_sent_and_never_past_its_end(self) -> None:
        card = ProgressCard(title="A", steps=_card("One").steps, expires_at=102.0)
        early, late = (build_card_script(name="w", card=card, sent_at=at) for at in (90, 100))
        assert '"until": 94000.0' in early
        assert '"until": 102000.0' in late
