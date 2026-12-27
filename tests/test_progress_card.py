"""How the supervisor puts a progress card on a tab, over a stand-in for CDP."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

from browser_tools.core import marker_scripts, tab_marks
from browser_tools.core.progress_card import (
    ProgressCard,
    ProgressStep,
    build_card_removal,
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
        self.throws = False

    async def send(
        self, method: str, params: dict[str, Any], session_id: str, timeout: float
    ) -> dict[str, Any]:
        # A stuck tab must not hold the card, and nothing stays registered in Chrome.
        assert (method, session_id) == ("Runtime.evaluate", "S1")
        assert timeout > 0
        self.sent.append(params["expression"])
        if self.fails:
            raise TimeoutError
        return {"result": {}, "exceptionDetails": {}} if self.throws else {"result": {}}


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
                await tab_marks.set_tab_card(
                    cast("CDPClient", self.cdp), self.mark, target, self.source
                )

        asyncio.run(run())
        return list(self.cdp.sent)


REMOVAL = build_card_removal(name="web-01")


class TestCardFollowsTheStore:
    def test_a_fresh_tab_is_cleared_once_and_then_left_alone(self) -> None:
        """An earlier supervisor of the instance may have drawn a card there."""
        tab = _Tab()
        assert tab.look() == [REMOVAL]
        assert tab.look() == []

    def test_a_card_is_sent_at_every_look_so_the_next_page_gets_it(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        one = build_card_script(name="web-01", card=_card("One"))
        assert tab.look() == [one]
        assert tab.look() == [one]
        tab.cards["T1"] = _card("Two")
        assert tab.look() == [build_card_script(name="web-01", card=_card("Two"))]

    def test_a_cleared_card_is_removed_once(self) -> None:
        tab = _Tab()
        tab.look()
        tab.cards["T1"] = _card("One")
        tab.look()
        tab.cards.clear()
        assert tab.look() == [REMOVAL]
        assert tab.look() == []

    def test_a_removal_that_did_not_happen_is_tried_again(self) -> None:
        tab = _Tab()
        tab.cdp.fails = True
        assert tab.look() == [REMOVAL]
        tab.cdp.fails, tab.cdp.throws = False, True
        assert tab.look() == [REMOVAL]
        tab.cdp.throws = False
        assert tab.look() == [REMOVAL]
        assert tab.look() == []

    def test_a_card_that_could_not_be_drawn_is_still_removed(self) -> None:
        """The page may have drawn it and answered too late."""
        tab = _Tab()
        tab.look()
        tab.cards["T1"] = _card("One")
        tab.cdp.fails = True
        tab.look()
        tab.cdp.fails = False
        tab.cards.clear()
        assert tab.look() == [REMOVAL]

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

    def test_a_tab_being_changed_is_left_for_the_next_look(self) -> None:
        tab = _Tab()

        async def run() -> list[str]:
            async with tab.mark.card_lock:
                return tab.source.due({"T1": tab.mark})

        assert asyncio.run(run()) == []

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
        script = build_card_script(name="web-01", card=_card('"</script><b>`${x}'))
        assert "innerHTML" not in script
        assert '\\"</script><b>`${x}' in script

    def test_the_removal_names_what_the_card_drew(self) -> None:
        script = build_card_script(name="web-01", card=_card("One"))
        removal = build_card_removal(name="web-01")
        host = removal.split('getElementById("')[1].split('"')[0]
        off = removal.split('new Event("')[1].split('"')[0]
        assert f'"{host}"' in script
        assert f'"{off}"' in script
        assert host not in build_card_removal(name="web-02")
