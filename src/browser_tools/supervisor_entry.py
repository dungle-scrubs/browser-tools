"""The supervisor's process entry point.

``core.supervisor.spawn_supervisor`` starts
``python -m browser_tools.supervisor_entry PORT NAME REGISTRY_PATH DRAW_BORDER
[USER_DATA_DIR]``. This module wires the core supervisor to the three things
above the core that it needs: retirement through
``lifecycle.retire_instance``, which keeps a bound profile's directory (#94),
the user's window-border setting, and the progress cards ``bt progress`` leaves.
The core itself imports none of them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .core import supervisor
from .progress_store import read_cards
from .user_settings import window_border_enabled

if TYPE_CHECKING:
    from collections.abc import Callable


def load_retire() -> Callable[..., object]:
    """Import the lifecycle's retirement and return it.

    ``supervisor.main`` calls this after installing its signal handlers and
    inside its logged ``try``. Importing ``lifecycle`` at module level would
    run that import before either is in place, so an exception or a SIGTERM
    during it would end the supervisor with no exit reason recorded (#65).

    Returns:
        ``lifecycle.retire_instance``.
    """
    from .lifecycle import retire_instance

    return retire_instance


if __name__ == "__main__":
    supervisor.main(
        load_retire=load_retire, border_setting=window_border_enabled, read_cards=read_cards
    )
