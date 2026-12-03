"""Default values the curated verbs and their parsers share.

A leaf module: it imports nothing from the package, so the parser module
(``cli_verbs``) can read these defaults without importing ``curated``, whose
function-local import of ``cli`` (through ``passthrough``) would otherwise put
the parser module in the import cycle around ``cli``.
"""

from __future__ import annotations

#: ``screencast`` defaults. One bounded capture per invocation (RFC-01 v6):
#: it ends at whichever comes first, the duration or the frame cap.
DEFAULT_SCREENCAST_DURATION_SECONDS = 5.0
DEFAULT_SCREENCAST_MAX_FRAMES = 600

#: ``wait-idle`` / ``wait-stable`` defaults (mirror the tool defaults in
#: ``cdp_handler._handle_wait_idle`` / ``_handle_wait_stable``).
DEFAULT_WAIT_TIMEOUT_MS = 5000
DEFAULT_IDLE_MS = 500
DEFAULT_STABLE_MS = 300
