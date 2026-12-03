"""Process identity: a PID plus its start-time token.

A PID alone can be recycled, so every process the lease machinery watches --
an owner, a keeper, a running command -- is recorded as its PID and the
start-time token the operating system gives that process, and is observed by
comparing both.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .core.utils import process_start_time
from .process_utils import process_running_state

Observation = Literal["alive", "gone", "unverified"]


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    start: str

    @classmethod
    def parse(cls, value: Any) -> ProcessIdentity:
        if not isinstance(value, dict):
            raise ValueError("missing process identity")
        pid, start = value.get("pid"), value.get("start")
        if (
            not isinstance(pid, int)
            or isinstance(pid, bool)
            or pid <= 0
            or not isinstance(start, str)
            or not start
        ):
            raise ValueError("invalid process identity")
        return cls(pid, start)

    def record(self) -> dict[str, Any]:
        return {"pid": self.pid, "start": self.start}


def observe(identity: ProcessIdentity) -> Observation:
    running = process_running_state(identity.pid)
    if running is False:
        return "gone"
    if running is None:
        return "unverified"
    actual = process_start_time(identity.pid)
    if actual is None:
        return "gone" if process_running_state(identity.pid) is False else "unverified"
    return "alive" if actual == identity.start else "gone"
