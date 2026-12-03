"""A reader that stops early leaves bt silent and successful (#252).

``bt guide | awk '... exit'`` is the skill's recommended way to read one manual
section; it closes the pipe while bt still has output. Each test runs the real
CLI in a fresh interpreter with stdout on a real pipe.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

#: The CLI module, run the way the console scripts run its ``main``.
CLI = [sys.executable, "-m", "browser_tools.cli"]


def _environment(tmp_path: Path) -> dict[str, str]:
    """Return this process's environment with an isolated, empty registry.

    Args:
        tmp_path: The test's temporary directory.

    Returns:
        The environment for the child.
    """
    return {**os.environ, "BROWSER_TOOLS_REGISTRY": str(tmp_path / "registry.json")}


def _run_with_reader_closing(
    argv: list[str], lines_read: int, tmp_path: Path
) -> subprocess.CompletedProcess[bytes]:
    """Run a child with stdout on a pipe whose reader closes after ``lines_read`` lines.

    Args:
        argv: The child's command line.
        lines_read: How many lines the reader takes before closing; 0 closes the
            read end before the child writes anything.
        tmp_path: The test's temporary directory.

    Returns:
        The finished child, with its stderr captured.
    """
    read_fd, write_fd = os.pipe()
    if lines_read == 0:
        os.close(read_fd)
    child = subprocess.Popen(
        argv, stdout=write_fd, stderr=subprocess.PIPE, env=_environment(tmp_path)
    )
    os.close(write_fd)
    if lines_read:
        with os.fdopen(read_fd, "rb") as reader:
            for _ in range(lines_read):
                assert reader.readline(), "the child wrote fewer lines than the reader takes"
    _, stderr = child.communicate(timeout=60)
    return subprocess.CompletedProcess(child.args, child.returncode, b"", stderr)


@pytest.mark.parametrize(
    ("args", "lines_read"),
    [
        # The skill's case: the reader takes the first line of the manual. Whether
        # bt is still writing when it closes is a race (a pipe here held 65536
        # bytes, and the reader's buffered read drains more of the manual before
        # it closes), so the cases below, whose reader is gone before bt writes,
        # are the deterministic witnesses.
        (["guide"], 1),
        # ``bt status`` on an empty registry prints one short line, which a pipe
        # holds whole, so a reader that takes a line never breaks it.
        (["status"], 0),
        (["guide"], 0),
    ],
)
def test_a_reader_that_stops_early_leaves_stderr_empty_and_exit_zero(
    args: list[str], lines_read: int, tmp_path: Path
) -> None:
    """bt stops writing, prints nothing on stderr and exits 0.

    Args:
        args: The bt command line.
        lines_read: How many lines the reader takes before it closes.
        tmp_path: Holds the isolated registry.
    """
    finished = _run_with_reader_closing([*CLI, *args], lines_read, tmp_path)

    assert finished.stderr.decode() == ""
    assert finished.returncode == 0


#: Runs ``bt attach`` with the vendored session replaced by one that writes a
#: ready line, waits for the reader to hang up, then writes again. ``SECOND``
#: chooses how the second line is written.
ATTACH_SCRIPT = """
import asyncio, logging, select, sys, time
from browser_tools import cli, events

SECOND = {second!r}

def reader_gone():
    poller = select.poll()
    poller.register(1, select.POLLOUT)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(ev & (select.POLLERR | select.POLLHUP) for _, ev in poller.poll(50)):
            return
    raise SystemExit("the reader never hung up")

async def run_attach(**kwargs):
    print('{{"ready": true}}', flush=True)
    reader_gone()
    if SECOND == "direct":
        print('{{"method": "Page.loadEventFired"}}', flush=True)
        return
    # Imitate the vendored CDP receive loop: the event handler runs under a
    # broad except that logs the failure to stderr and keeps going.
    logging.basicConfig(stream=sys.stderr)
    try:
        print('{{"method": "Page.loadEventFired"}}', flush=True)
    except Exception as exc:
        logging.getLogger("receive").error("Unexpected error in receive loop: %s", exc)

events.core_attach.run_attach = run_attach
sys.exit(cli.main(["attach", "inst", "+Page.loadEventFired"]))
"""


@pytest.mark.parametrize("second", ["direct", "inside-a-logging-receive-loop"])
def test_attach_ends_quietly_when_the_reader_leaves(second: str, tmp_path: Path) -> None:
    """A streaming attach whose reader leaves exits 0 with nothing on stderr.

    ``BrokenPipeError`` is a ``ConnectionError``, which the attach paths reword
    into an ``error:`` line, and the receive loop logs whatever its callbacks
    raise, so the break must be handled at stdout itself.

    Args:
        second: How the second line is written.
        tmp_path: Holds the isolated registry.
    """
    argv = [sys.executable, "-c", ATTACH_SCRIPT.format(second=second)]
    finished = _run_with_reader_closing(argv, 1, tmp_path)

    assert finished.stderr.decode() == ""
    assert finished.returncode == 0


#: A stdout whose writes break while its reader is still there. ``FILENO``
#: chooses whether it names the real, healthy pipe or has no descriptor at all.
BROKEN_STREAM_SCRIPT = """
import io, sys
from browser_tools import stdout_pipe

FILENO = {fileno!r}

class Broken(io.TextIOBase):
    def write(self, text):
        raise BrokenPipeError("a stream whose reader is still there")
    def fileno(self):
        if FILENO:
            return 1
        raise io.UnsupportedOperation("fileno")

sys.stdout = Broken()
stdout_pipe.run_until_reader_closes(lambda: print("x") or 0, lambda: None)
"""


@pytest.mark.parametrize("fileno", [True, False])
def test_a_broken_pipe_with_the_reader_still_there_still_fails(
    fileno: bool, tmp_path: Path
) -> None:
    """The error propagates unchanged when stdout's reader has not left.

    Args:
        fileno: Whether the stream is stdout's file descriptor.
        tmp_path: Holds the isolated registry.
    """
    finished = subprocess.run(
        [sys.executable, "-c", BROKEN_STREAM_SCRIPT.format(fileno=fileno)],
        capture_output=True,
        env=_environment(tmp_path),
        timeout=60,
        check=False,
    )

    assert finished.returncode == 1
    assert b"BrokenPipeError: a stream whose reader is still there" in finished.stderr
