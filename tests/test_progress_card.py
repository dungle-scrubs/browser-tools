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
    import pytest

    from browser_tools.core.cdp_client import CDPClient

ADD = "Page.addScriptToEvaluateOnNewDocument"
REMOVE = "Page.removeScriptToEvaluateOnNewDocument"
EVALUATE = "Runtime.evaluate"


def _card(text: str) -> ProgressCard:
    step = ProgressStep(text=text, state="running")
    return ProgressCard(title="Signing in", steps=(step,), expires_at=9e9)


class _FakeCDP:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail: set[str] = set()
        self.thrown = False
        #: Set to hold back the reply to a registration, as a stuck tab does.
        self.late: asyncio.Event | None = None

    async def send(
        self,
        method: str,
        params: dict[str, Any],
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append((method, params))
        if method == ADD and self.late is not None:
            await self.late.wait()
        else:
            # A registration has a deadline of another kind: its reply is still wanted.
            assert method == ADD or timeout is not None, "a stuck tab must not hold the card"
        if self.thrown and method == EVALUATE:
            return {"result": {}, "exceptionDetails": {"text": "Uncaught"}}
        if method in self.fail:
            raise RuntimeError(method)
        return {"identifier": str(len(self.calls))} if method == ADD else {}

    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]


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
        """One pass of the supervisor's loop; returns the methods it sent."""
        self.cdp.calls.clear()
        self.source.refresh()

        async def run() -> None:
            for target in self.source.stale({"T1": self.mark}):
                await tab_marks.set_tab_card(
                    cast("CDPClient", self.cdp), self.mark, target, self.source
                )

        asyncio.run(run())
        return self.cdp.methods()


class TestCardFollowsTheStore:
    def test_a_fresh_tab_is_cleared_once_and_then_left_alone(self) -> None:
        """A card drawn before a reconnect belongs to no registration we hold."""
        tab = _Tab()
        assert tab.look() == [EVALUATE]
        assert tab.look() == []

    def test_a_card_is_registered_for_later_pages_and_drawn_now(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        assert tab.look() == [ADD, EVALUATE]
        assert "One" in tab.cdp.calls[0][1]["source"]
        assert tab.look() == []

    def test_a_change_replaces_the_registration(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        tab.look()
        tab.cards["T1"] = _card("Two")
        assert tab.look() == [REMOVE, ADD, EVALUATE]
        tab.cards.clear()
        assert tab.look() == [REMOVE, EVALUATE]
        assert tab.mark.card_scripts == []

    def test_a_failed_draw_is_tried_again_without_a_second_registration(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        tab.cdp.fail = {EVALUATE}
        assert tab.look() == [ADD, EVALUATE]
        tab.cdp.fail = set()
        assert tab.look() == [REMOVE, ADD, EVALUATE]
        assert tab.look() == []

    def test_a_card_cleared_after_a_failed_draw_leaves_no_registration(self) -> None:
        """The page moved on mid-draw; the next one would show a cleared card."""
        tab = _Tab()
        tab.look()
        tab.cards["T1"] = _card("One")
        tab.cdp.fail = {EVALUATE}
        assert tab.look() == [ADD, EVALUATE]
        tab.cdp.fail = set()
        tab.cards.clear()
        assert tab.look() == [REMOVE, EVALUATE]

    def test_a_script_that_threw_is_not_taken_for_a_drawn_card(self) -> None:
        tab = _Tab()
        tab.cards["T1"] = _card("One")
        tab.cdp.thrown = True
        tab.look()
        tab.cdp.thrown = False
        assert tab.look() == [REMOVE, ADD, EVALUATE]

    def test_a_registration_answered_too_late_is_still_taken_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Chrome registered it; without its id a cleared card would come back.
        monkeypatch.setattr(tab_marks, "CARD_CALL_SECONDS", 0.05)
        tab = _Tab()
        cdp = cast("CDPClient", tab.cdp)

        async def run() -> list[str]:
            tab.cdp.late = asyncio.Event()
            tab.cards["T1"] = _card("One")
            tab.source.refresh()
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            tab.cards.clear()
            tab.source.refresh()
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            assert tab.source.stale({"T1": tab.mark}) == []
            tab.cdp.late.set()
            await asyncio.sleep(0.01)
            assert tab.source.stale({"T1": tab.mark}) == ["T1"]
            tab.cdp.calls.clear()
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            assert tab.source.stale({"T1": tab.mark}) == []
            return tab.cdp.methods()

        assert asyncio.run(run()) == [REMOVE, EVALUATE]

    def test_a_late_answer_during_the_clearing_itself_is_not_lost(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tab_marks, "CARD_CALL_SECONDS", 0.05)
        tab = _Tab()
        cdp = cast("CDPClient", tab.cdp)

        async def run() -> list[str]:
            late = tab.cdp.late = asyncio.Event()
            tab.cards["T1"] = _card("One")
            tab.source.refresh()
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            tab.cards.clear()
            tab.source.refresh()
            send = tab.cdp.send

            async def answer_meanwhile(method: str, **kwargs: Any) -> dict[str, Any]:
                if method == EVALUATE:
                    late.set()
                    await asyncio.sleep(0.01)
                return await send(method, **kwargs)

            monkeypatch.setattr(tab.cdp, "send", answer_meanwhile)
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            assert tab.source.stale({"T1": tab.mark}) == ["T1"]
            tab.cdp.calls.clear()
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            assert tab.source.stale({"T1": tab.mark}) == []
            return tab.cdp.methods()

        assert asyncio.run(run()) == [REMOVE, EVALUATE]

    def test_an_older_answer_is_not_taken_for_the_newer_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tab_marks, "CARD_CALL_SECONDS", 0.05)
        tab = _Tab()
        cdp = cast("CDPClient", tab.cdp)

        async def run() -> None:
            older = tab.cdp.late = asyncio.Event()
            tab.cards["T1"] = _card("One")
            tab.source.refresh()
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            tab.cdp.late = asyncio.Event()
            tab.cards["T1"] = _card("Two")
            tab.source.refresh()
            asyncio.get_running_loop().call_later(0.01, older.set)
            await tab_marks.set_tab_card(cdp, tab.mark, "T1", tab.source)
            assert len(tab.mark.card_scripts) == 1
            assert tab.source.stale({"T1": tab.mark}) == ["T1"]

        asyncio.run(run())

    def test_lost_answers_keep_no_card_off_the_page_and_are_all_kept_track_of(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tab_marks, "CARD_CALL_SECONDS", 0.01)
        tab = _Tab()
        cdp = cast("CDPClient", tab.cdp)

        async def look() -> list[str]:
            tab.cdp.calls.clear()
            tab.source.refresh()
            for target in tab.source.stale({"T1": tab.mark}):
                await tab_marks.set_tab_card(cdp, tab.mark, target, tab.source)
            return tab.cdp.methods()

        async def run() -> None:
            late = tab.cdp.late = asyncio.Event()
            tab.cards["T1"] = _card("One")
            for _ in range(tab_marks.UNANSWERED_CARDS):
                assert await look() == [ADD, EVALUATE]
            # No more are sent, and the page is not drawn on again and again.
            assert await look() == [EVALUATE]
            assert await look() == []
            tab.cards["T1"] = _card("Two")
            assert await look() == [EVALUATE]
            assert "Two" in tab.cdp.calls[0][1]["expression"]
            tab.cards.clear()
            assert await look() == [EVALUATE]
            late.set()
            await asyncio.sleep(0.01)
            assert await look() == [REMOVE] * tab_marks.UNANSWERED_CARDS + [EVALUATE]
            assert await look() == []
            assert tab.mark.card_adding == []

        asyncio.run(run())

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
                return tab.source.stale({"T1": tab.mark})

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
