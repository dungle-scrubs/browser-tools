"""An interrupted relay probe takes its whole process group down with it.

``ensure_relay_supported`` starts the probe in its own session and, when the
caller is interrupted, kills that group and reaps the probe. These tests check
the group is gone afterwards, including through the window #314 hit on macOS:
``killpg(pgid, 0)`` answers EPERM, not ESRCH, while the group's only member is
a zombie that its parent has not reaped yet.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from test_credential_relay import IDENTITY, write_fake

from browser_tools.credential_relay import ensure_relay_supported

if TYPE_CHECKING:
    from pathlib import Path

#: A probe that forks one grandchild and waits, as a hung relay would.
_REAPED_PROBE = """
#!/usr/bin/env python3
import os, time
from pathlib import Path
child = os.fork()
if child == 0:
    time.sleep(30)
    os._exit(0)
Path({marker!r}).write_text(f"{{os.getpid()}} {{child}}")
time.sleep(30)
"""

#: The same, but the grandchild's parent is a helper outside the probe's
#: group, so the group kill spares it, and it reaps the killed grandchild
#: well after its death: a zombie-only group in between. The marker is
#: written only once the grandchild is in the probe's group.
_ZOMBIE_HELD_PROBE = """
#!/usr/bin/env python3
import os, time
from pathlib import Path
group = os.getpgrp()
if os.fork() == 0:
    os.setpgid(0, 0)
    read_end, write_end = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read_end)
        os.setpgid(0, group)
        time.sleep(30)
        os._exit(0)
    os.close(write_end)
    try:
        os.setpgid(child, group)
    except OSError:
        pass
    if os.getpgid(child) != group:
        os._exit(1)
    Path({marker!r}).write_text(f"{{group}} {{child}}")
    os.read(read_end, 1)
    time.sleep(1.5)
    os.waitpid(child, 0)
    os._exit(0)
time.sleep(30)
"""


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    # A directory for the fake opchain.
    path = tmp_path / "bin"
    path.mkdir()
    return path


@pytest.mark.parametrize("late_reap", [False, True], ids=["reaped", "zombie-held"])
def test_interrupting_a_live_probe_reaps_its_group(
    bin_dir: Path, monkeypatch: pytest.MonkeyPatch, late_reap: bool
) -> None:
    """The interrupted probe's group is gone, zombie window included.

    Args:
        bin_dir: Holds the fake opchain.
        monkeypatch: Interrupts the probe's wait once.
        late_reap: Whether the grandchild stays a zombie for a while (#314).
    """
    marker = bin_dir / "probe-pids"
    probe = _ZOMBIE_HELD_PROBE if late_reap else _REAPED_PROBE
    binary = write_fake(bin_dir, "opchain", probe.format(marker=str(marker)))
    original_wait = subprocess.Popen.wait
    processes: list[subprocess.Popen[bytes]] = []

    def interrupt_once(proc: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        if not processes:
            processes.append(proc)
            ready_by = time.monotonic() + 5
            while time.monotonic() < ready_by:
                if marker.exists() and len(marker.read_text().split()) == 2:
                    break
                time.sleep(0.01)
            else:
                pytest.fail("synthetic probe did not start its descendant")
            assert proc.poll() is None
            raise KeyboardInterrupt
        return original_wait(proc, timeout=timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", interrupt_once)
    try:
        with pytest.raises(KeyboardInterrupt):
            ensure_relay_supported(str(binary), IDENTITY, timeout=10.0)
        assert processes[0].poll() is not None, "interrupted probe was not reaped"
        gone_by = time.monotonic() + 5
        while time.monotonic() < gone_by:
            try:
                os.killpg(processes[0].pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                # A zombie-only group on macOS (#314): dead but still listed,
                # so keep waiting for the group to vanish.
                pass
            time.sleep(0.01)
        else:
            pytest.fail("interrupted probe left its process group alive")
    finally:
        for proc in processes:
            # PermissionError: a zombie-only group on macOS, as above.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            original_wait(proc, timeout=5)
