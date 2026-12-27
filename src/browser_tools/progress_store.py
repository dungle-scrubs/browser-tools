"""The progress cards of each instance, kept in one small file per instance.

``bt progress`` writes the file and the instance's supervisor reads it every
second. This module sits below ``lifecycle``: the supervisor's entry point
imports it before its exit log is in place, so it must stay light (#65).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .core import registry
from .core.progress_card import ProgressCard, ProgressStep, StepState

if TYPE_CHECKING:
    from collections.abc import Generator

#: How long a card stays after its last report, by the state of its last step.
#: A running step that nobody reports on any more was abandoned.
LIFETIME_SECONDS: dict[StepState, float] = {"running": 300.0, "done": 8.0, "failed": 30.0}


def state_path(instance: str, registry_path: str | None) -> Path:
    base = Path(registry_path if registry_path is not None else registry.REGISTRY_PATH).parent
    return base / "progress" / f"{instance}.json"


def _load(path: Path) -> dict[str, dict[str, Any]]:
    """The stored cards by tab; empty for a file that is missing or not ours.

    Args:
        path: The instance's file.
    """
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return cast("dict[str, dict[str, Any]]", data) if isinstance(data, dict) else {}


def read_card(row: object) -> ProgressCard | None:
    """Read one stored card; None when it is not one.

    Args:
        row: The stored value.
    """
    try:
        fields = cast("dict[str, Any]", row)
        steps = tuple(
            ProgressStep(text=str(text), state=state)
            for state, text in fields["steps"]
            if state in LIFETIME_SECONDS
        )
        card = ProgressCard(
            title=str(fields["title"]), steps=steps, expires_at=float(fields["expires_at"])
        )
    except (KeyError, TypeError, ValueError):
        return None
    return card if steps else None


def read_cards(
    instance: str, registry_path: str | None, *, now: float | None = None
) -> dict[str, ProgressCard]:
    """The cards to show, by tab, without the expired ones. Never raises.

    Args:
        instance: The registered instance name.
        registry_path: The registry the instance is in, or None for the default.
        now: The time to judge expiry at; the clock's by default.
    """
    moment = time.time() if now is None else now
    cards = {tab: read_card(row) for tab, row in _load(state_path(instance, registry_path)).items()}
    return {
        tab: card for tab, card in cards.items() if card is not None and card.expires_at > moment
    }


@contextlib.contextmanager
def changing(path: Path) -> Generator[dict[str, dict[str, Any]]]:
    """Hold the instance's file for one change, and replace it whole.

    A file with no card left is removed.

    Args:
        path: The instance's file.

    Yields:
        The stored cards by tab, to change in place.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (path.parent / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(path)
        yield data
        if not data:
            path.unlink(missing_ok=True)
            return
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".progress-", suffix=".json")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            Path(tmp).replace(path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


__all__ = ["LIFETIME_SECONDS", "changing", "read_card", "read_cards", "state_path"]
