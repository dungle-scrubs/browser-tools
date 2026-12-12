"""Read the input of a type step without outliving the run's deadline."""

from __future__ import annotations

import io
import os
import select
import stat
import sys
import time
from pathlib import Path


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("run deadline passed while reading type --file")
    return remaining


def read(file: str, deadline: float | None) -> str:
    """Return UTF-8 text for one type action.

    Args:
        file: Input path, or a dash to consume stdin.
        deadline: Monotonic deadline shared by the run, if any.

    Returns:
        The text to insert at the caret.

    Raises:
        TimeoutError: The run deadline passed before the text was ready.
        OSError: The input could not be read or a timed run received a special file.
        UnicodeError: The input could not be decoded.
    """
    if deadline is None:
        return sys.stdin.read() if file == "-" else Path(file).read_bytes().decode("utf-8")

    if file != "-":
        # Opening a FIFO can block before the first read. Timed streaming input
        # must arrive over the already-open stdin descriptor.
        with open(file, "rb", opener=_nonblocking) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise OSError("use --file - to stream input during a timed run")
            data = source.read()
        text = data.decode("utf-8")
    elif isinstance(sys.stdin, io.StringIO):
        text = sys.stdin.read()
    else:
        # Read only the bytes available now. A buffered read can wait for
        # another chunk even when the descriptor was ready.
        fd = sys.stdin.fileno()
        chunks = bytearray()
        while True:
            readable, _, _ = select.select([fd], [], [], _remaining(deadline))
            if not readable:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.extend(chunk)
        text = chunks.decode("utf-8")
    _remaining(deadline)
    return text


def _nonblocking(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NONBLOCK)
