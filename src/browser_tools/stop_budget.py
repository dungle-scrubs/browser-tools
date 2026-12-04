"""The time bounds of one stop, and the registry lock wait they must fit under.

``stop`` holds the registry lock from start to finish, so another command
can act on a browser only after it is gone or kept. Every wait the stop
makes is therefore part of that hold, and a command waiting for the lock
must not give up before the longest stop ends (#276). The waits live here,
side by side with the lock's waiter timeout, so
``tests/test_graceful_stop.py`` can add them up. Raising one without the other
fails that test.

A leaf: it imports nothing from this package.
"""

from __future__ import annotations

#: Seconds the supervisor gets to exit after SIGTERM before SIGKILL.
SUPERVISOR_TERM_WAIT = 5.0

#: Seconds the supervisor gets to exit after SIGKILL.
SUPERVISOR_KILL_WAIT = 2.0

#: Seconds a Chrome process gets to exit on its own after ``Browser.close``
#: before it is signalled. Chrome saves cookies and session state on the way
#: out; measured exits take about 200 ms.
CLOSE_EXIT_WAIT = 15.0

#: Seconds the browser gets to exit after SIGTERM before SIGKILL.
SIGTERM_WAIT = 5.0

#: Seconds the browser gets to exit after SIGKILL.
SIGKILL_WAIT = 2.0

#: Seconds a command waits for the registry lock before it fails with
#: ``RegistryLockTimeout``. It sits above the longest stop: the supervisor
#: waits, the ``Browser.close`` connect bound, the exit wait and the signal
#: waits add up to 32 seconds, which the old 30 did not cover.
REGISTRY_LOCK_TIMEOUT = 45.0
