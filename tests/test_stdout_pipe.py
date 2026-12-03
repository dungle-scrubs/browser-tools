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
    args: list[str], lines_read: int, tmp_path: Path
) -> subprocess.CompletedProcess[bytes]:
    """Run bt with stdout on a pipe whose reader closes after ``lines_read`` lines.

    Args:
        args: The bt arguments.
        lines_read: How many lines the reader takes before closing; 0 closes the
            read end before bt writes anything.
        tmp_path: The test's temporary directory.

    Returns:
        The finished child, with its stderr captured.
    """
    read_fd, write_fd = os.pipe()
    if lines_read == 0:
        os.close(read_fd)
    child = subprocess.Popen(
        [*CLI, *args], stdout=write_fd, stderr=subprocess.PIPE, env=_environment(tmp_path)
    )
    os.close(write_fd)
    if lines_read:
        with os.fdopen(read_fd, "rb") as reader:
            for _ in range(lines_read):
                assert reader.readline(), "bt wrote fewer lines than the reader takes"
    _, stderr = child.communicate(timeout=60)
    return subprocess.CompletedProcess(child.args, child.returncode, b"", stderr)


@pytest.mark.parametrize(
    ("args", "lines_read"),
    [
        # The skill's case: the reader takes the first line of the manual. Whether
        # bt is still writing when it closes is a race (a macOS pipe holds the
        # whole manual), so the cases below, whose reader is gone before bt
        # writes, are the deterministic witnesses.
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
    """bt stops writing, prints nothing on stderr and exits 0."""
    finished = _run_with_reader_closing(args, lines_read, tmp_path)

    assert finished.stderr.decode() == ""
    assert finished.returncode == 0


def test_a_broken_pipe_other_than_stdout_still_fails(tmp_path: Path) -> None:
    """A BrokenPipeError while stdout's reader is still there is a real failure."""
    script = (
        "from browser_tools import stdout_pipe\n"
        "def command():\n"
        "    raise BrokenPipeError('a socket, not stdout')\n"
        "stdout_pipe.run_until_reader_closes(command)\n"
    )
    finished = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        env=_environment(tmp_path),
        timeout=60,
        check=False,
    )

    assert finished.returncode == 1
    assert b"BrokenPipeError: a socket, not stdout" in finished.stderr
