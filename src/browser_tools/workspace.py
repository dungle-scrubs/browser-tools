"""Optional OmniWM placement for managed launch windows.

OmniWM names a workspace twice: a raw name, which is its fixed slot (``34``),
and a display name shown in its bar (``X``). A request may use either. The
window manager's commands and its window listing both speak raw names, so a
request is resolved to one once, before the browser starts, and every later
comparison uses it.

A window has two identifiers too: the opaque ``id`` (``ow_...``) that
``omniwmctl window`` commands take, and the numeric macOS ``windowId``. Only the
opaque one is used here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from .usage import UsageError

#: Seconds one ``omniwmctl`` call may take.
_CALL_TIMEOUT = 3

#: Seconds a fresh window has to appear and land on its workspace.
_PLACE_WAIT = 5

#: Seconds between two window listings while a placement waits.
_PLACE_POLL = 0.1

#: The window listing, limited to the fields placement reads (never titles).
_WINDOWS_QUERY = ("query", "windows", "--fields", "id,pid,workspace", "--format", "json")

#: The workspace listing, limited to the two names a request may use.
_WORKSPACES_QUERY = ("query", "workspaces", "--fields", "raw-name,display-name", "--format", "json")


class WorkspaceError(RuntimeError):
    """OmniWM could not be asked about its workspaces (an operational failure)."""


def _call(executable: str, *args: str) -> str:
    """Run one ``omniwmctl`` command and return its standard output.

    Args:
        executable: The ``omniwmctl`` path.
        args: The command and its arguments.

    Returns:
        What the command printed.

    Raises:
        OSError: ``omniwmctl`` could not start.
        subprocess.SubprocessError: It failed or took too long.
    """
    return subprocess.run(
        [executable, *args],
        text=True,
        capture_output=True,
        check=True,
        timeout=_CALL_TIMEOUT,
    ).stdout


def _rows(output: str, kind: str) -> list[dict[str, Any]]:
    """Read the rows of one ``omniwmctl query --format json`` reply.

    Args:
        output: The reply.
        kind: The queried kind, which names the payload's list (``windows``).

    Returns:
        The list's object rows.

    Raises:
        ValueError: The reply is not a successful query document with that list.
    """
    reply = json.loads(output)
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        code = reply.get("code") if isinstance(reply, dict) else None
        raise ValueError(f"OmniWM query failed: {code or 'unexpected reply'}")
    result = reply.get("result")
    payload = result.get("payload") if isinstance(result, dict) else None
    rows = payload.get(kind) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError(f"OmniWM query returned no {kind} list")
    return [row for row in rows if isinstance(row, dict)]


@dataclass(frozen=True)
class Destination:
    """A resolved OmniWM workspace for a visible launch.

    Attributes:
        executable: The ``omniwmctl`` path.
        name: The workspace as requested, reported back in ``workspace``.
        raw_name: OmniWM's raw name for it, used in every command and comparison.
    """

    executable: str
    name: str
    raw_name: str

    def _run(self, *args: str) -> str:
        return _call(self.executable, *args)

    def windows(self, pid: int) -> dict[str, str]:
        """Map each OmniWM window of a process to its workspace's raw name.

        Args:
            pid: The browser process.

        Returns:
            Opaque window id to raw workspace name; an empty name for a window
            OmniWM holds on no workspace.

        Raises:
            OSError: ``omniwmctl`` could not start.
            subprocess.SubprocessError: It failed or took too long.
            ValueError: Its reply could not be read.
        """
        rows = _rows(self._run(*_WINDOWS_QUERY), "windows")
        found: dict[str, str] = {}
        for row in rows:
            if row.get("pid") != pid:
                continue
            wid = row.get("id")
            if not isinstance(wid, str):
                continue
            space = row.get("workspace")
            raw = space.get("rawName") if isinstance(space, dict) else None
            found[wid] = raw if isinstance(raw, str) else ""
        return found

    def place(self, document: dict[str, Any], before: set[str]) -> None:
        """Move the launch's one new window to this workspace and verify it.

        A failure never undoes the launch: it is reported in
        ``workspace_error``, and success sets ``workspace``.

        Args:
            document: The launch document; ``pid`` names the browser.
            before: The opaque ids of the browser's windows before the launch.
        """
        deadline = time.monotonic() + _PLACE_WAIT
        try:
            while time.monotonic() < deadline:
                windows = self.windows(document["pid"])
                new = windows.keys() - before
                if len(new) > 1:
                    document["workspace_error"] = "Multiple new windows. No window moved."
                    return
                if new:
                    wid = next(iter(new))
                    if windows[wid] != self.raw_name:
                        self._run("window", "move-to-workspace", wid, self.raw_name)
                    if self.windows(document["pid"]).get(wid) == self.raw_name:
                        document["workspace"] = self.name
                        return
                    break
                time.sleep(_PLACE_POLL)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            document["workspace_error"] = str(exc)
            return
        document["workspace_error"] = f"Could not verify placement on {self.name}"


def resolve(executable: str, name: str) -> str:
    """Return the raw name of the one OmniWM workspace a request names.

    Args:
        executable: The ``omniwmctl`` path.
        name: A raw name (``34``) or a display name (``X``).

    Returns:
        The workspace's raw name.

    Raises:
        UsageError: No workspace has that name, or two different ones do.
        WorkspaceError: OmniWM could not be asked.
    """
    try:
        rows = _rows(_call(executable, *_WORKSPACES_QUERY), "workspaces")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise WorkspaceError(f"Could not list OmniWM workspaces: {exc}") from exc
    matches = {
        row["rawName"]
        for row in rows
        if isinstance(row.get("rawName"), str) and name in (row["rawName"], row.get("displayName"))
    }
    if not matches:
        raise UsageError(f"OmniWM has no workspace named {name!r}")
    if len(matches) > 1:
        raise UsageError(
            f"Workspace {name!r} is ambiguous in OmniWM: raw names {', '.join(sorted(matches))}"
        )
    return next(iter(matches))


def destination(name: str | None, *, headless: bool) -> Destination | None:
    """Resolve a workspace request before the browser starts.

    Args:
        name: The requested workspace, or None for no placement.
        headless: Whether the launch is headless.

    Returns:
        The destination, or None when no workspace was requested.

    Raises:
        UsageError: The request is malformed, OmniWM is not installed, or it
            has no such workspace.
        WorkspaceError: OmniWM is installed but could not be asked.
    """
    if name is None:
        return None
    if headless or not name.strip() or name.startswith("-"):
        raise UsageError("--workspace requires a visible browser and an OmniWM workspace name")
    executable = shutil.which("omniwmctl")
    if not executable:
        raise UsageError("OmniWM (omniwmctl) is required for workspace placement")
    return Destination(executable, name, resolve(executable, name))
