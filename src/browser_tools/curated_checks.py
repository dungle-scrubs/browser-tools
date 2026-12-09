"""Argument checks a curated verb and Step List validation both run.

RFC-03 requires every step to be checked before the first one runs. A check
that lived only inside its verb would be reached after earlier steps had
already driven the browser. The two ``check_`` functions are therefore
called twice: by ``cli.check_preconditions`` before anything is sent, and by
the verb itself for a library caller. ``navigate --wait`` is checked by the
parser's ``choices`` instead, and ``navigate_wait_tool`` by the verb alone.
It imports only the leaf modules ``usage`` and ``curated_defaults``.
"""

from __future__ import annotations

import math
from typing import Any

from . import curated_defaults
from .usage import UsageError

#: Image formats ``Page.startScreencast`` accepts.
SCREENCAST_FORMATS = ("jpeg", "png")


def check_screencast_values(duration: float, fmt: str) -> None:
    """Reject a capture that cannot run, without opening a connection.

    Args:
        duration: The ``--duration`` value, in seconds.
        fmt: The ``--format`` value.

    Raises:
        UsageError: The duration is not positive, or the format is not one
            ``Page.startScreencast`` accepts (exit 2).
    """
    if duration <= 0:
        raise UsageError("screencast --duration must be greater than 0 seconds")
    if fmt not in SCREENCAST_FORMATS:
        raise UsageError("screencast --format must be 'jpeg' or 'png'")


def check_detect_wait(wait_seconds: float | None) -> None:
    """Reject a wait that cannot be turned into a retry budget.

    ``detect`` converts the wait with ``math.ceil``, which raises on NaN and
    on infinity. Unchecked, ``bt detect --wait nan`` exits 1 with a
    traceback; it is a malformed invocation, so it is exit 2 with a message.
    A negative wait is not rejected, because the conversion already floors
    the budget at zero.

    Args:
        wait_seconds: The ``--wait`` value in seconds, or None under
            ``--no-wait``.

    Raises:
        UsageError: The wait is NaN or infinite (exit 2).
    """
    if wait_seconds is None:
        return
    if not math.isfinite(wait_seconds):
        raise UsageError("detect --wait must be a finite number of seconds")


#: ``navigate --wait`` values. ``none`` returns when the navigation commits.
WAIT_NONE = "none"
NAVIGATE_WAITS = ("idle", "stable", WAIT_NONE)


def navigate_wait_tool(wait: str) -> tuple[str, dict[str, Any]]:
    """The handler tool, and its arguments, that ``navigate --wait`` runs.

    The tools are the ones ``wait-idle`` and ``wait-stable`` run, with those
    verbs' defaults. They read the page's current state, so a load that
    finished before the wait started is not missed.

    Args:
        wait: ``idle`` or ``stable``.

    Returns:
        The tool name and its arguments.

    Raises:
        UsageError: ``wait`` is neither (exit 2).
    """
    timeout = {"timeout_ms": curated_defaults.DEFAULT_WAIT_TIMEOUT_MS}
    if wait == "idle":
        return "wait_idle", {**timeout, "idle_ms": curated_defaults.DEFAULT_IDLE_MS}
    if wait == "stable":
        return "wait_stable", {**timeout, "stable_ms": curated_defaults.DEFAULT_STABLE_MS}
    raise UsageError(f"navigate --wait must be one of: {', '.join(NAVIGATE_WAITS)}")
