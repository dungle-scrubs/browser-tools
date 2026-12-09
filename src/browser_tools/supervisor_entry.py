"""The supervisor's process entry point.

``core.supervisor.spawn_supervisor`` starts
``python -m browser_tools.supervisor_entry PORT NAME REGISTRY_PATH DRAW_BORDER
[USER_DATA_DIR]``. This module wires the core supervisor to the two things
above the core that it needs: retirement through
``lifecycle.retire_instance``, which keeps a bound profile's directory (#94),
and the user's window-border setting. The core itself imports neither.
"""

from __future__ import annotations

from .core import supervisor
from .lifecycle import retire_instance
from .user_settings import window_border_enabled

if __name__ == "__main__":
    supervisor.main(retire=retire_instance, border_setting=window_border_enabled)
