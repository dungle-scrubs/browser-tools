"""A fake ``omniwmctl`` the workspace placement tests share.

It answers the two queries placement makes and the one command it sends, in
the JSON shapes ``omniwmctl`` 0.9.7 prints, and refuses anything else. Its
workspaces carry distinct raw and display names (raw ``34``, displayed ``X``),
so a test fails if placement compares or sends a display name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

#: Raw name to display name, as OmniWM numbers its lettered workspaces.
WORKSPACES = {"1": "1", "10": "0", "34": "X", "35": "Y", "36": "Z"}


def opaque(number: int) -> str:
    """Return an opaque OmniWM window id, distinct from the numeric window id.

    Args:
        number: The window's numeric id.

    Returns:
        An ``ow_`` id.
    """
    return f"ow_fake{number:06d}"


@dataclass
class FakeOmniWM:
    """The window manager's state and every command it received.

    Attributes:
        windows: Opaque window id to its process and raw workspace name.
        workspaces: Raw name to display name.
        calls: Each argument vector received.
        moves: Each ``(opaque id, workspace)`` move received.
    """

    windows: dict[str, tuple[int, str]] = field(default_factory=dict[str, tuple[int, str]])
    workspaces: dict[str, str] = field(default_factory=lambda: dict(WORKSPACES))
    calls: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])
    moves: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def add(self, pid: int, raw: str) -> str:
        """Add a window and return its opaque id.

        Args:
            pid: The owning process.
            raw: The raw name of its workspace.

        Returns:
            The new window's opaque id.
        """
        wid = opaque(len(self.windows) + 1)
        self.windows[wid] = (pid, raw)
        return wid

    def raw_of(self, wid: str) -> str:
        """Return the raw workspace name a window is on.

        Args:
            wid: The opaque window id.

        Returns:
            The raw name.
        """
        return self.windows[wid][1]

    def __call__(self, executable: str, *args: str) -> str:
        """Answer one ``omniwmctl`` invocation.

        Args:
            executable: The ``omniwmctl`` path.
            *args: Its arguments.

        Returns:
            What ``omniwmctl`` would print.
        """
        self.calls.append(args)
        if args[:2] == ("query", "workspaces"):
            rows: list[dict[str, Any]] = [
                {"rawName": raw, "displayName": shown} for raw, shown in self.workspaces.items()
            ]
            return _reply("workspaces", rows)
        if args[:2] == ("query", "windows"):
            fields = args[args.index("--fields") + 1].split(",")
            assert "title" not in fields, "placement must never read window titles"
            rows = [
                {
                    "id": wid,
                    "pid": pid,
                    "windowId": 100 + index,
                    "workspace": {"rawName": raw, "displayName": self.workspaces[raw]},
                }
                for index, (wid, (pid, raw)) in enumerate(self.windows.items())
            ]
            return _reply("windows", rows)
        if args[:2] == ("window", "move-to-workspace"):
            wid, space = args[2], args[3]
            assert wid in self.windows, f"unknown opaque window id {wid!r}"
            assert space in self.workspaces, f"move sent {space!r}, not a raw workspace name"
            self.moves.append((wid, space))
            self.windows[wid] = (self.windows[wid][0], space)
            return ""
        raise AssertionError(f"unexpected omniwmctl call: {args}")


def _reply(kind: str, rows: list[dict[str, Any]]) -> str:
    """Wrap rows in an ``omniwmctl`` query reply.

    Args:
        kind: The queried kind.
        rows: The payload rows.

    Returns:
        The reply as ``omniwmctl --format json`` prints it.
    """
    return json.dumps(
        {"kind": "query", "ok": True, "result": {"kind": kind, "payload": {kind: rows}}}
    )
