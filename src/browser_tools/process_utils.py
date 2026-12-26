"""Process and Chrome utility functions for browser-tools.

Low-level helpers for inspecting Chrome processes, managing PIDs, finding
executables and ports, and interacting with Chrome's remote debugging
HTTP endpoints.

The Chrome command builder and the first-window opener live elsewhere: the
CLI launches through ``core/launcher.py``, which builds its own command and
opens its own window.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


_DEBUG_PORT_PATTERN = re.compile(r"--remote-debugging-port=(\d+)")
_USER_DATA_DIR_PATTERN = re.compile(r"(?:^|\s)--user-data-dir=(.*?)(?=\s--|$)")

# Advanced escape hatch for connecting to a non-loopback CDP endpoint.
_ALLOW_REMOTE_ENDPOINT_ENV = "BROWSER_TOOLS_ALLOW_REMOTE_ENDPOINT"


def validate_local_endpoint(endpoint: str) -> str | None:
    """Validate that a CDP endpoint targets the local loopback interface.

    Chrome remote debugging is loopback-bound by default, so an endpoint that
    resolves elsewhere is almost always a mistake or an attempt to make the
    wrapper issue requests to an arbitrary host. Non-loopback endpoints are
    rejected unless ``BROWSER_TOOLS_ALLOW_REMOTE_ENDPOINT=1`` is set.

    Args:
        endpoint: Remote debugging endpoint URL (e.g. http://127.0.0.1:9222).

    Returns:
        None when the endpoint is acceptable, otherwise a human-readable
        error message explaining the rejection.
    """
    if os.environ.get(_ALLOW_REMOTE_ENDPOINT_ENV) == "1":
        return None
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return f"Invalid endpoint '{endpoint}': expected http(s)://host:port."
    host = parsed.hostname
    if host == "localhost":
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (
            f"Endpoint host '{host}' is not loopback. Chrome remote debugging is "
            f"local; set {_ALLOW_REMOTE_ENDPOINT_ENV}=1 to allow a remote endpoint."
        )
    if not ip.is_loopback:
        return (
            f"Endpoint host '{host}' is not loopback. Chrome remote debugging is "
            f"local; set {_ALLOW_REMOTE_ENDPOINT_ENV}=1 to allow a remote endpoint."
        )
    return None


def resolve_chrome_executable(channel: str) -> str | None:
    """Find a Chrome executable for the requested channel.

    Args:
        channel: Requested Chrome channel.

    Returns:
        Executable path when found, otherwise None.
    """
    mac_candidates = {
        "canary": [
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        ],
        "stable": [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ],
        "beta": [
            "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
        ],
        "dev": [
            "/Applications/Google Chrome Dev.app/Contents/MacOS/Google Chrome Dev",
        ],
    }
    linux_candidates = {
        "canary": ["google-chrome-canary", "chrome-canary", "google-chrome"],
        "stable": ["google-chrome", "chromium", "chromium-browser"],
        "beta": ["google-chrome-beta", "google-chrome"],
        "dev": ["google-chrome-unstable", "google-chrome"],
    }

    for candidate in mac_candidates.get(channel, []):
        if Path(candidate).exists():
            return candidate
    for candidate in linux_candidates.get(channel, []):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def resolve_system_profile_dir(channel: str) -> Path | None:
    """Locate the user's everyday Chrome profile directory for a channel.

    This is the real profile the user browses with day to day (cookies,
    extensions, history), NOT one of browser-tools' private automation
    profiles. Used by ``mode='real'`` so automation drives the same Chrome
    the user already has, giving a single dock icon that closes normally.

    Args:
        channel: Requested Chrome channel.

    Returns:
        Path to the real user-data-dir, or None on an unsupported platform
        or channel.
    """
    home = Path.home()
    if sys.platform == "darwin":
        mac_dirs = {
            "canary": "Google/Chrome Canary",
            "stable": "Google/Chrome",
            "beta": "Google/Chrome Beta",
            "dev": "Google/Chrome Dev",
        }
        rel = mac_dirs.get(channel)
        return home / "Library" / "Application Support" / rel if rel else None
    linux_dirs = {
        "canary": ".config/google-chrome-unstable",
        "stable": ".config/google-chrome",
        "beta": ".config/google-chrome-beta",
        "dev": ".config/google-chrome-unstable",
    }
    rel = linux_dirs.get(channel)
    return home / rel if rel else None


def find_free_port() -> int:
    """Find an available localhost TCP port.

    Returns:
        Free TCP port number.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_devtools(browser_url: str, timeout_seconds: float) -> bool:
    """Wait for Chrome's remote debugging endpoint to become reachable.

    Args:
        browser_url: Base URL of the remote debugging endpoint.
        timeout_seconds: Maximum number of seconds to wait.

    Returns:
        True when the endpoint becomes reachable before the timeout.
    """
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if is_devtools_available(browser_url):
            return True
        time.sleep(0.2)
    return False


def is_devtools_available(browser_url: str) -> bool:
    """Check whether the remote debugging endpoint is reachable.

    Args:
        browser_url: Base URL of the remote debugging endpoint.

    Returns:
        True when the endpoint responds successfully.
    """
    request = urllib.request.Request(f"{browser_url}/json/version")
    try:
        with urllib.request.urlopen(request, timeout=1) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def enumerate_tabs(browser_url: str) -> list[dict[str, Any]]:
    """Enumerate open browser tabs via the /json/list debugging endpoint.

    Only returns tabs with type "page" (not background pages, service workers,
    or extensions).

    Args:
        browser_url: Base URL of the remote debugging endpoint.

    Returns:
        List of tab dictionaries with id, title, url, webSocketDebuggerUrl.
    """
    request = urllib.request.Request(f"{browser_url}/json/list")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            tabs = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return []
    return [tab for tab in tabs if tab.get("type") == "page"]


def select_tab_by_url(tabs: list[dict[str, Any]], url_pattern: str) -> dict[str, Any] | None:
    """Select the first tab whose URL contains the given pattern.

    Args:
        tabs: List of tab dictionaries from enumerate_tabs.
        url_pattern: Substring to match against tab URLs (case-insensitive).

    Returns:
        First matching tab dictionary, or None if no match.
    """
    pattern_lower = url_pattern.lower()
    for tab in tabs:
        if pattern_lower in tab.get("url", "").lower():
            return tab
    return None


def read_singleton_lock_pid(user_data_dir: Path) -> int | None:
    """Read the PID Chrome embedded in its SingletonLock symlink.

    Chrome creates ``SingletonLock`` as a symlink whose target is
    ``<hostname>-<pid>``. The PID identifies the running Chrome process
    holding this user-data-dir.

    Args:
        user_data_dir: Chrome profile directory.

    Returns:
        PID of the holding Chrome process, or None when no readable lock exists.
    """
    lock_path = user_data_dir / "SingletonLock"
    try:
        target = os.readlink(lock_path)
    except OSError:
        return None
    if "-" not in target:
        return None
    pid_part = target.rsplit("-", 1)[1]
    try:
        return int(pid_part)
    except ValueError:
        return None


def clean_stale_singleton_lock(user_data_dir: Path) -> None:
    """Remove Chrome singleton files when no live process holds the profile.

    A live PID is not enough. The recorded PID must belong to a Chrome that
    actually holds *this* directory (#95). ``/tmp`` used to erase the lock at
    every reboot, so a recycled PID could only mislead within one uptime; a
    durable profile root outlives the registry, and the operating system
    reuses PIDs freely, so a lock left by a process killed before a reboot
    would otherwise be preserved forever by an unrelated live process.

    Args:
        user_data_dir: Chrome profile directory.

    Returns:
        None.
    """
    lock_pid = read_singleton_lock_pid(user_data_dir)
    if (
        lock_pid is not None
        and is_process_alive(lock_pid)
        and pid_holds_user_data_dir(lock_pid, user_data_dir)
    ):
        return
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (user_data_dir / name).unlink()
        except (OSError, FileNotFoundError):
            continue


def read_process_command(pid: int, timeout: float = 2.0) -> str | None:
    """Read the full command line of a running process via ``ps``.

    Args:
        pid: PID to inspect.
        timeout: Bound on the ``ps`` call; callers inside an operation
            deadline pass their remaining budget so the inspection cannot
            outlive it.

    Returns:
        Command-line string, or None when the process is gone or unreadable.
    """
    try:
        result = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def find_chrome_debug_port(pid: int) -> int | None:
    """Inspect a running Chrome process's command line for its debug port.

    Args:
        pid: PID of the Chrome process.

    Returns:
        Remote-debugging-port value if present in the command line, else None.
    """
    return _command_debug_port(read_process_command(pid))


def _command_debug_port(cmd: str | None) -> int | None:
    """Extract the debug port from a process snapshot.

    Args:
        cmd: The full command line, or None when unreadable.
    """
    if cmd is None:
        return None
    match = _DEBUG_PORT_PATTERN.search(cmd)
    if match is None:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def listener_matches(pid: int, port: int, user_data_dir: Path) -> bool:
    """Check both flags on one snapshot so a recycled PID cannot mix two commands.

    Args:
        pid: The process listening on the debug port.
        port: The expected debug port.
        user_data_dir: The expected profile directory.
    """
    cmd = read_process_command(pid)
    return _command_debug_port(cmd) == port and command_holds_user_data_dir(cmd, user_data_dir)


def find_chrome_user_data_dir(pid: int, timeout: float = 2.0) -> Path | None:
    """Extract a Chrome process's --user-data-dir flag from its command line.

    Args:
        pid: PID of the Chrome process.
        timeout: Bound passed through to the ``ps`` read.

    Returns:
        The configured user-data directory, or None when not present.
    """
    return _command_user_data_dir(read_process_command(pid, timeout=timeout))


def _command_user_data_dir(cmd: str | None) -> Path | None:
    if cmd is None:
        return None
    match = _USER_DATA_DIR_PATTERN.search(cmd)
    if match is None:
        return None
    try:
        return Path(match.group(1)).expanduser().resolve()
    except (OSError, RuntimeError):
        return None


def pid_holds_user_data_dir(pid: int, user_data_dir: Path, timeout: float = 2.0) -> bool:
    """Check whether a live PID is a Chrome holding the given profile dir.

    Guards against a recycled SingletonLock PID (now an unrelated process) or a
    Chrome running a different ``--user-data-dir``. Every caller imports it
    from here, so the PID-recycle guard is derived once.

    Args:
        pid: Process ID recorded in the profile's SingletonLock.
        user_data_dir: Profile directory the caller expects that PID to hold.
        timeout: Bound passed through to the ``ps`` read.

    Returns:
        True only when ``pid``'s command line resolves to ``user_data_dir``.
    """
    return command_holds_user_data_dir(read_process_command(pid, timeout=timeout), user_data_dir)


def command_holds_user_data_dir(cmd: str | None, user_data_dir: Path) -> bool:
    """Match a profile against the same snapshot used to check the port.

    Args:
        cmd: The full command line, or None when unreadable.
        user_data_dir: The expected profile directory.
    """
    actual = _command_user_data_dir(cmd)
    if actual is None:
        return False
    try:
        return actual.resolve() == user_data_dir.resolve()
    except OSError:
        return False


def find_listeners_on_port(port: int) -> list[int]:
    """Return PIDs holding TCP listeners on the given port.

    Uses ``lsof`` so it works without root on macOS and Linux. Returns an
    empty list if ``lsof`` is missing or no listeners are found.

    Args:
        port: TCP port to probe.

    Returns:
        Distinct PIDs listening on ``port`` (any address family).
    """
    return read_listener_pids(port) or []


def read_listener_pids(port: int) -> list[int] | None:
    """Return listeners, distinguishing known absence from inspection failure."""
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if result.returncode not in (0, 1) or result.stderr.strip():
        return None
    if result.returncode == 0 and not result.stdout.strip():
        return None
    pids: list[int] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            pid = int(line)
        except ValueError:
            return None
        if pid <= 0:
            return None
        if pid not in pids:
            pids.append(pid)
    return pids


def read_process_start_time(pid: int, timeout: float = 2.0) -> str | None:
    """Read a process's start time, used as an identity token across signals.

    A PID alone is not an identity: the kernel recycles it, so a PID that was
    Chrome a moment ago can be an unrelated process by the time a signal is
    sent. The (pid, start time) pair is stable for the lifetime of a process and
    is not reused, so it is safe to compare before signalling.

    Args:
        pid: PID to inspect.
        timeout: Bound on the ``ps`` call; callers inside an operation
            deadline pass their remaining budget.

    Returns:
        The ``ps`` start-time string, or None when the process is gone or
        unreadable.
    """
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if result.returncode != 0:
        return None
    token = result.stdout.strip()
    return token or None


def process_start_token(pid: int, timeout: float = 5.0) -> str | None:
    """The core-style start-time identity token, on the caller's budget.

    The registry records ``core.utils.process_start_time`` tokens (Linux:
    field 22 of ``/proc/<pid>/stat``, the clock-tick count; elsewhere: the
    ``ps -o lstart=`` string), and a recorded token must be compared against
    the same kind - never a Linux tick count against a ``ps`` date. That
    core reader fixes its own timeouts, so this
    narrow adapter reproduces its token exactly while bounding the ``ps``
    fallback with the caller's timeout (the ``/proc`` read needs none).

    Args:
        pid: PID to inspect.
        timeout: Bound on the ``ps`` fallback, defaulting to core's 5s.

    Returns:
        The start-time token, or None when undeterminable.
    """
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
        # Same parse as core: fields after the (comm) start at field 3;
        # starttime is field 22, i.e. index 19 of the tail.
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        pass
    return read_process_start_time(pid, timeout=timeout)


def is_process_alive(pid: int) -> bool:
    """Check whether a process id currently exists.

    Args:
        pid: Process id to probe.

    Returns:
        True when the process exists.
    """
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def terminate_process(pid: int | None) -> None:
    """Best-effort termination for a spawned Chrome process.

    Args:
        pid: Process id to terminate.

    Returns:
        None.
    """
    if pid is None:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return


def terminate_process_and_wait(pid: int | None, timeout: float = 5.0) -> bool:
    """Terminate a process and block until it exits, escalating to SIGKILL.

    Unlike :func:`terminate_process` (fire-and-forget SIGTERM), this waits
    for the process to actually exit so a caller can safely reuse the
    resources it held - notably a Chrome user-data-dir SingletonLock, which
    a still-dying Chrome would keep and hand off to a relaunch. SIGTERM is
    tried first; if the process is still alive after ``timeout`` seconds it
    is SIGKILLed and reaped.

    Args:
        pid: Process id to terminate.
        timeout: Seconds to wait after SIGTERM before escalating to SIGKILL.

    Returns:
        True when the process is gone before the deadline, False if it could
        not be reaped (already dead, or permission/ESRCH errors).
    """
    if pid is None:
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        # Already gone, or not ours - either way, nothing to wait on.
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_process_alive(pid):
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return not is_process_alive(pid)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_process_alive(pid):
            return True
        time.sleep(0.1)
    return not is_process_alive(pid)


@dataclass(frozen=True)
class ScanUnknown:
    """A process scan whose answer cannot be trusted.

    Attributes:
        reason: Which check failed, worded to follow "process scan". It never
            quotes a process's arguments, which can carry secrets.
    """

    reason: str


#: How long the system-wide ``ps`` scan may take.
_SCAN_TIMEOUT_S = 2


def _scan_user_data_dir_holders() -> list[tuple[int, Path]] | ScanUnknown:
    """Read every process that names a user-data directory on its command line.

    Returns:
        One ``(pid, resolved directory)`` pair per such process, or a
        ``ScanUnknown`` naming the check that failed when the scan could not
        be read completely.
    """
    try:
        result = subprocess.run(
            ["ps", "-ww", "-e", "-o", "pid=", "-o", "args="],
            capture_output=True,
            text=True,
            timeout=_SCAN_TIMEOUT_S,
        )
        if result.returncode != 0:
            return ScanUnknown(f"failed: ps exited {result.returncode}")
        if not result.stdout.strip():
            return ScanUnknown("failed: ps printed nothing")
        holders: list[tuple[int, Path]] = []
        for number, line in enumerate(result.stdout.splitlines(), start=1):
            fields = line.strip().split(maxsplit=1)
            if len(fields) != 2 or not fields[0].isdigit():
                return ScanUnknown(
                    f"could not parse ps line {number}: {len(fields)} field(s), "
                    f"first field {'numeric' if fields and fields[0].isdigit() else 'not numeric'}"
                )
            match = _USER_DATA_DIR_PATTERN.search(fields[1])
            if match:
                holders.append((int(fields[0]), Path(match[1]).resolve()))
        return holders
    except subprocess.TimeoutExpired:
        return ScanUnknown(f"timed out: ps took longer than {_SCAN_TIMEOUT_S}s")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        return ScanUnknown(f"failed: {type(exc).__name__}")


def find_user_data_dir_processes(user_data_dir: str) -> list[int] | ScanUnknown:
    """Return the PIDs whose command line names ``user_data_dir``.

    Args:
        user_data_dir: The browser's user-data directory.

    Returns:
        The holding PIDs, possibly empty, or a ``ScanUnknown`` naming the
        check that failed when the scan could not be read completely.
    """
    if not user_data_dir:
        return ScanUnknown("had no user-data directory to look for")
    holders = _scan_user_data_dir_holders()
    if isinstance(holders, ScanUnknown):
        return holders
    try:
        expected = Path(user_data_dir).resolve()
    except (OSError, RuntimeError) as exc:
        return ScanUnknown(f"failed: {type(exc).__name__}")
    return [pid for pid, held in holders if held == expected]


def held_user_data_dirs() -> set[str] | ScanUnknown:
    """Return every user-data directory that a running process names.

    The launch-time sweep reads this before it removes a session directory
    that no registry it can see tracks. A browser registered somewhere else
    still holds its directory, and a headless shell writes no SingletonLock
    to say so.

    Returns:
        The resolved directories, or a ``ScanUnknown`` naming the check that
        failed when the scan could not be read completely.
    """
    holders = _scan_user_data_dir_holders()
    if isinstance(holders, ScanUnknown):
        return holders
    return {str(held) for _pid, held in holders}


def process_running_state(pid: int) -> bool | None:
    """Return False for absent or zombie PIDs and None for unreadable state.

    Signal 0 succeeds for zombies, so their ps state is needed to prove exit.
    """
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return None
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="],
            capture_output=True,
            text=True,
            timeout=2,
        )
        state = result.stdout.strip()
        if result.returncode == 0 and state:
            return not state.startswith("Z")
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return None
