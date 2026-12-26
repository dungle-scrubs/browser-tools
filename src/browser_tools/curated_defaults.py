"""Default values and the --target grammar the curated verbs and parsers share.

A leaf module: it imports only :mod:`browser_tools.usage`, so the parser
module (``cli_verbs``) can read these defaults without importing
``curated``, whose function-local import of ``cli`` (through
``passthrough``) would otherwise put the parser module in the import cycle
around ``cli``. Verb modules below the ``cli`` cycle
(:mod:`browser_tools.open_link`) share the ``--target`` grammar from here
for the same reason.
"""

from __future__ import annotations

from .usage import UsageError


def target_selector(target: str | None, url: str | None) -> tuple[str | None, str | None]:
    """``(spec, by)`` for one page, from ``--target`` / ``--url``.

    One derivation, because two would drift: `--target 1` is an index and
    `--target A1B2` is an id, and a caller that got that test wrong would
    attach to the wrong page rather than fail. Raises ``UsageError`` (exit 2)
    when both name the page, since they fill the same slot.

    Args:
        target: The ``--target`` value, or None.
        url: The ``--url`` value, or None.

    Returns:
        The ``(spec, by)`` pair a page session resolves, ``(None, None)``
        when neither flag was given.

    Raises:
        UsageError: Both ``--target`` and ``--url`` were given.
    """
    if target is not None and url is not None:
        raise UsageError("cannot specify both --target and --url")
    if target is not None:
        return target, ("index" if target.isdigit() else "id")
    if url is not None:
        return url, "url"
    return None, None

#: ``screencast`` defaults. One bounded capture per invocation (RFC-01 v6):
#: it ends at whichever comes first, the duration or the frame cap.
DEFAULT_SCREENCAST_DURATION_SECONDS = 5.0
DEFAULT_SCREENCAST_MAX_FRAMES = 600

#: ``wait-idle`` / ``wait-stable`` defaults.
DEFAULT_WAIT_TIMEOUT_MS = 5000
DEFAULT_IDLE_MS = 500
DEFAULT_STABLE_MS = 300
