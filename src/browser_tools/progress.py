"""``bt progress``: say on the page what an agent's sign-in is waiting for.

The verb writes one small file per instance next to the registry. The
instance's supervisor reads it every second and draws the card on the named tab
(:mod:`browser_tools.core.progress_card`), and on every page the tab moves to.
So the verb opens no debugging session, and two callers can report on one
sign-in: the mail service that fetches the link, and the agent that waits.

The text is shown on a page the website can see, so the verb refuses the two
things a sign-in must not leak there: anything that looks like a link, and a run
of digits long enough to be a code.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from . import curated_defaults, lifecycle
from .core import registry
from .core.attach import AmbiguousTargetError, TargetNotFoundError, resolve_target
from .core.instance_status import query_targets
from .core.progress_card import ProgressCard, ProgressStep, StepState
from .lifecycle import LifecycleError
from .progress_store import (
    LIFETIME_SECONDS,
    MAX_STEPS,
    NotShowableError,
    changing,
    checked_text,
    read_card,
    state_path,
)
from .usage import UsageError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable
    from pathlib import Path

DEFAULT_TITLE = "Signing in"


class ProgressError(LifecycleError):
    """The card could not be changed (exit 1)."""


def _checked_text(value: str, flag: str) -> str:
    """Return ``value`` when it may be shown on a page.

    The value is never repeated in the refusal: it may be the very thing that
    must not be shown.

    Args:
        value: The text to check.
        flag: What to call it in the refusal.

    Raises:
        UsageError: It may not be shown (exit 2).
    """
    try:
        return checked_text(value)
    except NotShowableError as exc:
        raise UsageError(f"{flag} {exc}") from None


def _next_steps(shown: ProgressCard | None, text: str, state: StepState) -> list[ProgressStep]:
    """The card's lines after one more report.

    A new report ends the step that was running: it went well unless the report
    is a failure, which is that step's own.

    Args:
        shown: The card to add to, or None to start one.
        text: The new line.
        state: The new line's state.
    """
    steps = list(shown.steps) if shown is not None else []
    if steps and steps[-1].text == text:
        steps.pop()
    elif steps:
        ended: StepState = "failed" if state == "failed" else "done"
        steps[-1] = ProgressStep(text=steps[-1].text, state=ended)
    return [*steps, ProgressStep(text=text, state=state)][-MAX_STEPS:]


def _tab(port: int, spec: str | None) -> str:
    """The whole id of the tab ``spec`` names, or of the only one.

    Args:
        port: The browser's CDP port.
        spec: The ``--target`` value, or None.

    Raises:
        ProgressError: No tab or several match (exit 1).
    """
    pages = [
        {"targetId": page.target_id, "url": "", "title": ""} for page in query_targets(port=port)
    ]
    if not pages:
        raise ProgressError("that browser has no open tab")
    target, by = curated_defaults.target_selector(spec, None)
    if spec is not None and len(spec) == 32:
        by = "id"
    try:
        return resolve_target(pages, target, by)
    except AmbiguousTargetError:
        raise ProgressError("several tabs are open; choose one with --target") from None
    except TargetNotFoundError:
        raise ProgressError("no open tab matches --target") from None


def progress(args: argparse.Namespace, *, registry_path: str | None) -> dict[str, Any]:
    """Change one tab's card and return what was done.

    Args:
        args: The parsed ``progress`` arguments.
        registry_path: The registry file to read, or None for the default.

    Raises:
        UsageError: A text may not be shown (exit 2).
        ProgressError: The browser or the tab could not be found (exit 1).
    """
    title = _checked_text(args.title, "--title") if args.title is not None else None
    reports: tuple[tuple[StepState, str | None], ...] = (
        ("running", args.step),
        ("done", args.done),
        ("failed", args.failed),
    )
    report: tuple[StepState, str] | None = next(
        ((state, _checked_text(text, "the text")) for state, text in reports if text is not None),
        None,
    )
    instance = args.instance or lifecycle.resolve_single_instance(registry_path)
    try:
        info = registry.lookup(instance, registry_path)
    except registry.InstanceNotFoundError:
        # The name is not repeated: mixed-up arguments could make it a code.
        raise ProgressError("no such instance is registered; see bt status") from None
    if not info.alive:
        raise ProgressError("that browser is not running")
    tab = _tab(info.port, args.target)
    try:
        _change(state_path(instance, registry_path), tab, title, report)
    except OSError:
        raise ProgressError("the card could not be stored") from None
    shown_state = report[0] if report is not None else "cleared"
    return {"instance": instance, "target": tab, "state": shown_state}


def _change(
    path: Path, tab: str, title: str | None, report: tuple[StepState, str] | None
) -> None:
    """Store one report, dropping the cards that are over.

    Args:
        path: The instance's file.
        tab: The tab the report is for.
        title: The heading to use, or None to keep the card's.
        report: The new line's state and text, or None to remove the card.
    """
    with changing(path) as data:
        # Read once the file is held: a card stored during the wait would
        # otherwise end later than any card can.
        now = time.time()
        shown = {
            key: card
            for key, row in data.items()
            if (card := read_card(row, now)) is not None
        }
        for key in [key for key in data if key not in shown]:
            del data[key]
        if report is None:
            data.pop(tab, None)
        else:
            state, text = report
            current = shown.get(tab)
            if current is not None and current.steps[-1].state != "running":
                current = None  # that sign-in is over; this one starts a new card
            steps = _next_steps(current, text, state)
            data[tab] = {
                "title": title or (current.title if current is not None else DEFAULT_TITLE),
                "steps": [[step.state, step.text] for step in steps],
                "expires_at": now + LIFETIME_SECONDS[state],
            }


def dispatch(
    args: argparse.Namespace, registry_path: str | None, *, emit: Callable[[Any], None]
) -> int:
    """Run the verb, emit its document, and return the exit code.

    Args:
        args: The parsed ``progress`` arguments.
        registry_path: The registry file to read, or None for the default.
        emit: Prints the document.
    """
    emit(progress(args, registry_path=registry_path))
    return 0


def add_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """Add the ``progress`` verb.

    Args:
        sub: The CLI's subparsers.
    """
    parser = sub.add_parser(
        "progress", help="Show on one tab what a sign-in is doing, in a small card"
    )
    parser.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    parser.add_argument("--target", metavar="SPEC", help="Select the tab (index or id prefix)")
    parser.add_argument("--title", metavar="TEXT", help=f"Heading (default: {DEFAULT_TITLE})")
    change = parser.add_mutually_exclusive_group(required=True)
    change.add_argument("--step", metavar="TEXT", help="Start this step; the one before it is done")
    change.add_argument("--done", metavar="TEXT", help="Finish; the card goes away after 8 seconds")
    change.add_argument(
        "--failed", metavar="TEXT", help="Report a failure; the card goes away after 30 seconds"
    )
    change.add_argument("--clear", action="store_true", help="Remove the card within a few seconds")


__all__ = [
    "DEFAULT_TITLE",
    "ProgressError",
    "add_parser",
    "dispatch",
    "progress",
]
