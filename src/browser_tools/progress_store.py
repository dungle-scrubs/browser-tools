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
import re
import stat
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

MAX_TEXT = 60
#: The lines a card holds; an older one makes room for a new one.
MAX_STEPS = 6
#: Far more than every tab's card takes; a larger file is not ours.
MAX_FILE_BYTES = 1024 * 1024

#: What a link is made of and a plain sentence is not.
_LINK = re.compile(r"[/\\=#&%@]|\bwww\.", re.IGNORECASE)
#: The fewest digits a code has, wherever in the text they stand.
_CODE_DIGITS = 4


class NotShowableError(ValueError):
    """A text that may not stand on a page. It never repeats the text."""


def checked_text(value: str) -> str:
    """Return ``value`` when it may be shown on a page the website can read.

    Args:
        value: The text to check.

    Raises:
        NotShowableError: It is not one short line, or may hold a link or a code.
    """
    if not value.strip() or len(value) > MAX_TEXT or not value.isprintable():
        raise NotShowableError(f"needs one line of 1 to {MAX_TEXT} printable characters")
    if _LINK.search(value) or sum(char.isdigit() for char in value) >= _CODE_DIGITS:
        raise NotShowableError("looks like it holds a link or a code; neither is shown on a page")
    return value


def state_path(instance: str, registry_path: str | None) -> Path:
    base = Path(registry_path if registry_path is not None else registry.REGISTRY_PATH).parent
    # Named for this tool: a registry may be kept in a folder of other work.
    return base / "bt-progress" / f"{instance}.json"


def _refuse_foreign_folder(folder: Path) -> None:
    """Raise OSError unless ``folder`` is a real directory of this user.

    Args:
        folder: The folder the cards are in.
    """
    found = folder.lstat()
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid():
        raise NotADirectoryError("the progress folder is not a folder of this user")


def _load(path: Path) -> dict[str, dict[str, Any]]:
    """The stored cards by tab; empty for a file that is missing or not ours.

    The supervisor calls this between two looks at the browser, so it opens
    nothing that could block or lead elsewhere, and reads a bounded amount.

    Args:
        path: The instance's file.
    """
    try:
        _refuse_foreign_folder(path.parent)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return {}
            raw = f.read(MAX_FILE_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return {}
    return cast("dict[str, dict[str, Any]]", data) if isinstance(data, dict) else {}


def read_card(row: object, now: float) -> ProgressCard | None:
    """Read one stored card; None when it is over or not one the verb writes.

    Args:
        row: The stored value.
        now: The time to judge its end at.
    """
    try:
        fields = cast("dict[str, Any]", row)
        steps = tuple(
            ProgressStep(text=checked_text(text), state=state) for state, text in fields["steps"]
        )
        ends = float(fields["expires_at"])
        # Written as a range test, so that a NaN is outside it too.
        in_time = now < ends <= now + LIFETIME_SECONDS[steps[-1].state]
        if not in_time or len(steps) > MAX_STEPS:
            return None
        # Every line's state is looked up, so an unknown one is refused.
        for step in steps:
            LIFETIME_SECONDS[step.state]
        return ProgressCard(title=checked_text(fields["title"]), steps=steps, expires_at=ends)
    except (AttributeError, LookupError, OverflowError, TypeError, ValueError):
        return None


def read_cards(
    instance: str, registry_path: str | None, *, now: float | None = None
) -> dict[str, ProgressCard]:
    """The cards to show, by tab, without the expired ones. Never raises.

    Args:
        instance: The registered instance name.
        registry_path: The registry the instance is in, or None for the default.
        now: The time to judge expiry at; the clock's by default.
    """
    rows = _load(state_path(instance, registry_path)).items()
    # Read after the file, or a card stored in between would look too new.
    moment = time.time() if now is None else now
    return {tab: card for tab, row in rows if (card := read_card(row, moment)) is not None}


@contextlib.contextmanager
def changing(path: Path) -> Generator[dict[str, dict[str, Any]]]:
    """Hold the instance's file for one change, and replace it whole.

    A file with no card left is removed.

    Args:
        path: The instance's file.

    Yields:
        The stored cards by tab, to change in place.

    Raises:
        OSError: The folder is not this user's own or cannot be written, or
            the cards are more than the reader takes.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _refuse_foreign_folder(path.parent)
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path.parent / ".lock", flags, 0o600), "r+b", buffering=0) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(path)
        yield data
        if not data:
            path.unlink(missing_ok=True)
            return
        raw = json.dumps(data, ensure_ascii=False).encode()
        if len(raw) > MAX_FILE_BYTES:
            raise OSError("too many cards to store")
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".progress-", suffix=".json")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            Path(tmp).replace(path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


__all__ = [
    "LIFETIME_SECONDS",
    "MAX_FILE_BYTES",
    "MAX_STEPS",
    "MAX_TEXT",
    "NotShowableError",
    "changing",
    "checked_text",
    "read_card",
    "read_cards",
    "state_path",
]
