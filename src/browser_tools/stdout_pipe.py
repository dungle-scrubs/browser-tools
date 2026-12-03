"""Stop quietly when the reader of stdout goes away (#252).

``bt guide | head -1`` closes the pipe while bt still has output to write, and
Python then reports ``BrokenPipeError`` on stderr. The reader asked for no more
output, so this is not a failure: bt stops writing and exits 0 with nothing on
stderr.

The break is handled at the stdout object itself, because code between the
write and the CLI entry can swallow or reword it: ``BrokenPipeError`` is a
``ConnectionError``, which the attach paths turn into an ``error:`` line, and an
event written from the vendored CDP receive loop's callback lands in that
loop's broad ``except Exception``, which logs it. A ``BrokenPipeError`` while
stdout's reader is still there, such as a socket's, propagates unchanged.
"""

from __future__ import annotations

import os
import select
import sys
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    from collections.abc import Callable


def run_until_reader_closes(command: Callable[[], int], on_reader_gone: Callable[[], None]) -> int:
    """Run a command with stdout watched, ending the process once its reader leaves.

    Args:
        command: The command to run, returning its exit code.
        on_reader_gone: Bookkeeping to run before the process ends with status 0
            because stdout's reader closed.

    Returns:
        The command's exit code. When stdout's reader closes, the process ends
        with status 0 instead of returning.
    """
    real = sys.stdout
    sys.stdout = _WatchedStdout(real, on_reader_gone)
    try:
        code = command()
        sys.stdout.flush()
    finally:
        sys.stdout = real
    return code


class _WatchedStdout:
    """Delegate to the real stdout, ending the process when its reader leaves."""

    def __init__(self, stream: Any, on_reader_gone: Callable[[], None]) -> None:
        """Wrap ``stream``.

        Args:
            stream: The real stdout.
            on_reader_gone: Bookkeeping to run before the process ends.
        """
        self._stream = stream
        self._on_reader_gone = on_reader_gone

    def write(self, text: str) -> int:
        """Write to the real stdout.

        Args:
            text: The text to write.

        Returns:
            The number of characters written.

        Raises:
            BrokenPipeError: When stdout's reader is still there.
        """
        try:
            return self._stream.write(text)
        except BrokenPipeError:
            self._end_if_reader_gone()
            raise

    def flush(self) -> None:
        """Flush the real stdout.

        Raises:
            BrokenPipeError: When stdout's reader is still there.
        """
        try:
            self._stream.flush()
        except BrokenPipeError:
            self._end_if_reader_gone()
            raise

    def __getattr__(self, name: str) -> Any:
        """Delegate every other attribute to the real stdout.

        Args:
            name: The attribute.

        Returns:
            The real stdout's attribute.
        """
        return getattr(self._stream, name)

    def _end_if_reader_gone(self) -> None:
        """End the process with status 0 when stdout's reader has closed."""
        try:
            fd = self._stream.fileno()
        except (OSError, ValueError):
            return
        if _reader_closed(fd):
            _end_quietly(fd, self._on_reader_gone)


def _end_quietly(fd: int, on_reader_gone: Callable[[], None]) -> NoReturn:
    """Point ``fd`` at devnull, run the bookkeeping and end the process with 0.

    ``os._exit`` ends a streaming ``attach`` at once instead of leaving it
    writing into devnull until the browser disconnects, and nothing upstream
    can turn the exit into an error line.

    Args:
        fd: Stdout's descriptor.
        on_reader_gone: Bookkeeping to run before the process ends.
    """
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, fd)
    os.close(devnull)
    try:
        on_reader_gone()
    finally:
        sys.stderr.flush()
        os._exit(0)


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
