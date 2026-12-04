"""A call counter the work-counting tests share (#261).

A test wraps a function in :class:`CallCounter`, patches the wrapper in, and
asserts how many times the code under test called it, so a change that
repeats work (a registry read, a supervisor observation, a save) fails.
"""

from __future__ import annotations

from typing import Any


class CallCounter:
    """Counts calls through a wrapped function."""

    def __init__(self, wrapped: Any) -> None:
        """Wrap ``wrapped``.

        Args:
            wrapped: The function whose calls are counted and forwarded.
        """
        self.wrapped = wrapped
        self.calls = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Count one call and forward it.

        Args:
            *args: Forwarded.
            **kwargs: Forwarded.

        Returns:
            What the wrapped function returned.
        """
        self.calls += 1
        return self.wrapped(*args, **kwargs)
