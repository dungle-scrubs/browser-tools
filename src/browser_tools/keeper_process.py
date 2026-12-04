"""Start one keeper process and confirm who it is.

The keeper is the detached process that watches one lease (see
:mod:`browser_tools.task_lease`). A launch starts one for its new lease, and
``bt cleanup`` or ``bt launch`` restarts one whose keeper is gone (#273).
Both go through :func:`start`, so the two paths spawn, wait for ``ready`` and
verify the process identity the same way.

This module sits below ``task_lease`` and ``lifecycle`` and imports neither:
the caller passes the spawn seam and the registry write in.
"""

from __future__ import annotations

import os
import select
import subprocess
import threading
from typing import TYPE_CHECKING, Any

from . import identity as process
from .core.utils import process_start_time
from .identity import ProcessIdentity
from .spawn_environment import detached_environment

if TYPE_CHECKING:
    from collections.abc import Callable

#: Seconds a new keeper has to print ``ready``.
READY_TIMEOUT = 5.0


def _reap(proc: subprocess.Popen[str]) -> None:
    """Wait for a terminated keeper, killing it if it does not exit.

    Args:
        proc: The keeper that failed to start.
    """
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def start(
    argv: list[str],
    record: Callable[[ProcessIdentity], None],
    spawn: Callable[..., subprocess.Popen[str]],
) -> None:
    """Start a keeper, wait until it is ready, and record its identity.

    The caller holds the registry lock, so the lease cannot change, and no
    second keeper can be recorded, between the start and the record. A keeper
    that fails any step is terminated before the error propagates.

    Args:
        argv: The keeper's command line.
        record: Writes the started keeper's identity into the lease.
        spawn: Starts the process; ``task_lease.spawn_keeper``, the seam
            tests replace.

    Raises:
        OSError: The keeper could not be started.
        RuntimeError: It did not report ready, or its identity is unverified.
        Exception: Whatever ``record`` raised.
    """
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "text": True,
        "env": detached_environment(os.environ.copy()),
        "start_new_session": True,
    }
    proc: subprocess.Popen[str] | None = None
    try:
        proc = spawn(argv, **kwargs)
        if (
            proc.stdout is None
            or not select.select([proc.stdout], [], [], READY_TIMEOUT)[0]
            or proc.stdout.readline().strip() != "ready"
        ):
            raise RuntimeError("keeper did not become ready")
        start_time = process_start_time(proc.pid)
        keeper = None if start_time is None else ProcessIdentity(proc.pid, start_time)
        if keeper is None or process.observe(keeper) != "alive":
            raise RuntimeError("keeper identity is unverified")
        record(keeper)
    except Exception:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            threading.Thread(target=_reap, args=(proc,), daemon=True).start()
        raise
    finally:
        if proc is not None and proc.stdout is not None:
            proc.stdout.close()
