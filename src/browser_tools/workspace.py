"""Optional AeroSpace placement for managed launch windows."""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from .usage import UsageError


@dataclass(frozen=True)
class Destination:
    executable: str
    name: str

    def _run(self, *args: str) -> str:
        return subprocess.run(
            [self.executable, *args], text=True, capture_output=True, check=True, timeout=3
        ).stdout

    def windows(self, pid: int) -> dict[str, str]:
        rows = self._run(
            "list-windows", "--all", "--format", "%{app-pid} %{window-id} %{workspace}"
        )
        return {
            wid: space
            for row in rows.splitlines()
            for owner, wid, space in [row.split(maxsplit=2)]
            if owner == str(pid)
        }

    def place(self, document: dict[str, Any], before: set[str]) -> None:
        # A launch has already succeeded. Keep the instance and target available
        # to the caller even if AeroSpace exits or several new windows race.
        deadline = time.monotonic() + 5
        try:
            while time.monotonic() < deadline:
                windows = self.windows(document["pid"])
                new = windows.keys() - before
                if len(new) > 1:
                    document["workspace_error"] = "Multiple new windows. No window moved."
                    return
                if new:
                    wid = next(iter(new))
                    if windows[wid] != self.name:
                        self._run("move-node-to-workspace", "--window-id", wid, self.name)
                    if self.windows(document["pid"]).get(wid) == self.name:
                        document["workspace"] = self.name
                        return
                    break
                time.sleep(0.1)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            document["workspace_error"] = str(exc)
            return
        document["workspace_error"] = f"Could not verify placement on {self.name}"


def destination(name: str | None, *, headless: bool) -> Destination | None:
    if name is None:
        return None
    if headless or not name.strip() or name.startswith("-"):
        raise UsageError("--workspace requires a visible browser and an AeroSpace workspace name")
    executable = shutil.which("aerospace")
    if not executable:
        raise UsageError("AeroSpace is required for workspace placement")
    return Destination(executable, name)
