# Vendored from chrome-agent v0.5.7 (https://github.com/captivus/chrome-agent).
# Copyright (c) 2026 Corey Gallon.
# SPDX-License-Identifier: MIT
# See /NOTICE for the full vendoring notice.
#
# Split out of supervisor.py in this project.

"""What the supervisor draws on one attached tab, and how it takes it back.

Each open tab has a :class:`TabMark`. The border follows the user's setting
(:class:`BorderSetting`) and the progress card follows what ``bt progress``
last reported (:class:`CardSource`). The border is registered for every later
page of the tab; the card is sent to the page on show at every look.
"""

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from . import marker_scripts, progress_card
from .cdp_client import CDPClient

ISOLATED_WORLD = "__chrome_agent_marker__"

#: How long a tab may take over a call for its card. A tab that does not
#: answer is asked again at a later look.
CARD_CALL_SECONDS = 10.0


async def register_marker_script(cdp: CDPClient, session_id: str, source: str) -> str | None:
    """Register ``source`` to run in every future document of this session.

    It runs in an isolated world, on every navigation. Returns the script
    identifier that ``Page.removeScriptToEvaluateOnNewDocument`` takes.

    Args:
        cdp: The CDP client holding the connection.
        session_id: The session to register the script with.
        source: The script source to register.
    """
    added = await cdp.send(
        method="Page.addScriptToEvaluateOnNewDocument",
        params={"source": source, "worldName": ISOLATED_WORLD},
        session_id=session_id,
    )
    return added.get("identifier")


async def evaluate(cdp: CDPClient, session_id: str, expression: str) -> None:
    """Run ``expression`` once in the session's current document.

    Args:
        cdp: The CDP client holding the connection.
        session_id: The session to evaluate in.
        expression: The JavaScript to evaluate.
    """
    await cdp.send(
        method="Runtime.evaluate", params={"expression": expression}, session_id=session_id
    )


async def add_marker_script(cdp: CDPClient, session_id: str, source: str) -> str | None:
    """Register ``source`` for future documents, then run it in the current one.

    Args:
        cdp: The CDP client holding the connection.
        session_id: The session to add the script to.
        source: The script source to register.
    """
    identifier = await register_marker_script(cdp, session_id, source)
    await evaluate(cdp, session_id, source)
    return identifier


@dataclass
class TabMark:
    """The marker state of one attached page session.

    ``border_script`` is the identifier of the registered border script, or
    None while no border is registered. ``card_cleared`` says that the tab is
    known to show no card, as it is not of a tab this supervisor just attached
    to. ``lock`` serialises the border's add/remove work and ``card_lock`` the
    card's. Each runs both from the tab's own setup and from a change, and
    neither waits for the other.
    """

    session_id: str
    border_script: str | None = None
    card_cleared: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    card_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


async def set_tab_border(
    cdp: CDPClient, mark: TabMark, want: bool, scripts: marker_scripts.MarkerScripts
) -> None:
    """Add or remove the border on one tab so it matches ``want``. Idempotent.

    The registration identifier is stored the moment Chrome returns it, before
    the current document is touched: a failure between the two (the tab
    navigates, the page goes away) would otherwise lose the identifier, and a
    later "off" could not unregister the script, so every future document in
    that tab would keep drawing the border.

    Turning off always runs the removal expression, even when this supervisor
    holds no identifier. A border can be drawn in the page while this mark is
    fresh: the connection dropped and reconnected, or an earlier supervisor
    process of the same instance drew it. The expression is idempotent and the
    ids are derived from the instance name, so it clears that border too.

    Args:
        cdp: The CDP client holding the connection.
        mark: The tab's marker state.
        want: True to draw the border, False to remove it.
        scripts: The marker sources for this instance.
    """
    async with mark.lock:
        try:
            if want:
                if mark.border_script is None:
                    mark.border_script = await register_marker_script(
                        cdp, mark.session_id, scripts.border
                    )
                    await evaluate(cdp, mark.session_id, scripts.border)
            else:
                if mark.border_script is not None:
                    await cdp.send(
                        method="Page.removeScriptToEvaluateOnNewDocument",
                        params={"identifier": mark.border_script},
                        session_id=mark.session_id,
                    )
                    # Cleared only once Chrome confirms: a failed removal keeps
                    # the identifier so the next change can retry it.
                    mark.border_script = None
                await evaluate(cdp, mark.session_id, scripts.border_removal)
        except Exception:
            pass  # the tab may close mid-change; other tabs are unaffected


class BorderSetting:
    """The live value of the user's border setting, as the supervisor sees it."""

    def __init__(self, read: Callable[[], bool]) -> None:
        self._read = read
        self.on = self._safe_read(default=True)

    def _safe_read(self, *, default: bool) -> bool:
        try:
            return bool(self._read())
        except Exception:
            return default

    def refresh(self) -> bool:
        """Re-read the setting. Returns True when the value changed."""
        value = self._safe_read(default=self.on)
        changed = value != self.on
        self.on = value
        return changed


class CardSource:
    """The progress cards of one instance, as ``bt progress`` last left them."""

    def __init__(
        self, name: str, read: Callable[[], Mapping[str, progress_card.ProgressCard]] = dict
    ) -> None:
        self.name = name
        self._read = read
        self.cards: Mapping[str, progress_card.ProgressCard] = {}
        self.refresh()

    def refresh(self) -> None:
        """Re-read the cards, keeping the last ones when that fails."""
        with contextlib.suppress(Exception):
            self.cards = self._read()

    def due(self, marks: Mapping[str, TabMark]) -> list[str]:
        """The tabs to look after now: each with a card, and each still to be cleared.

        A tab that is being changed right now is left for the next look, so a
        tab that does not answer collects no queue of changes.

        Args:
            marks: The marker state of each attached tab, by target ID.
        """
        return [
            target_id
            for target_id, mark in marks.items()
            if (target_id in self.cards or not mark.card_cleared) and not mark.card_lock.locked()
        ]


async def set_tab_card(cdp: CDPClient, mark: TabMark, target_id: str, source: CardSource) -> None:
    """Draw or remove one tab's card so it matches ``source``. Idempotent.

    A card is drawn at every look, and the script leaves a page alone that
    already shows it. That is what puts it on the next page the tab opens.
    Registering it for later pages would show it there a moment sooner, but
    Chrome then keeps a script that only an answered call can take back, and a
    lost answer would bring a cleared card back.

    A removal runs once, also for a card this supervisor did not draw: an
    earlier one of the same instance may have, or this one before a reconnect.

    Args:
        cdp: The CDP client holding the connection.
        mark: The tab's marker state.
        target_id: The tab.
        source: The cards of this instance.
    """
    async with mark.card_lock:
        card = source.cards.get(target_id)
        if card is None and mark.card_cleared:
            return
        mark.card_cleared = False
        if card is None:
            script = progress_card.build_card_removal(name=source.name)
        else:
            script = progress_card.build_card_script(name=source.name, card=card)
        with contextlib.suppress(Exception):  # the tab may close mid-change
            answer = await cdp.send(
                method="Runtime.evaluate",
                params={"expression": script},
                session_id=mark.session_id,
                timeout=CARD_CALL_SECONDS,
            )
            mark.card_cleared = card is None and "exceptionDetails" not in answer
