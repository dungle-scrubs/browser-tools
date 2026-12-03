"""Stop quietly when the reader of stdout goes away (#252).

``bt guide | head -1`` closes the pipe while bt still has output to write, and
Python then reports ``BrokenPipeError`` on stderr, usually while flushing stdout
at exit. The reader asked for no more output, so this is not a failure: bt stops
writing and exits 0 with nothing on stderr. A ``BrokenPipeError`` from anything
else, such as a socket, still propagates.
"""

from __future__ import annotations

import os
import select
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def run_until_reader_closes(command: Callable[[], int]) -> int:
    """Run a command and flush stdout, treating a closed stdout reader as success.

    Args:
        command: The command to run, returning its exit code.

    Returns:
        The command's exit code, or 0 when stdout's reader closed first.

    Raises:
        BrokenPipeError: A broken pipe other than stdout's.
    """
    try:
        code = command()
        sys.stdout.flush()
    except BrokenPipeError:
        if not _reader_closed(sys.stdout.fileno()):
            raise
        # Point stdout at devnull so the interpreter's final flush cannot raise
        # again: the approach of "Note on SIGPIPE" in the `signal` module docs.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
        return 0
    return code


def _reader_closed(fd: int) -> bool:
    """Report whether the read end of the pipe on ``fd`` has gone away.

    Args:
        fd: The descriptor to check.

    Returns:
        True when polling it reports a hang-up (macOS) or an error (Linux).
    """
    poller = select.poll()
    poller.register(fd, select.POLLOUT)
    return any(events & (select.POLLERR | select.POLLHUP) for _, events in poller.poll(0))
