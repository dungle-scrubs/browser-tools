"""The shared handler surface every `CDPHandler` double inherits.

A double that is missing a name production calls is only exercised on the one
path that reads it, so the suite passes while the verb is broken. It happened
four times in one sitting: `target_by`, `deadline`, `record_caller_enable`,
then `borrowed_frame_selection`, each found in CI or in a live run rather
than here.

:class:`HandlerSurface` carries every one of those names with an inert
default. A suite's own double subclasses it and overrides only what that
suite reads, so a new name on `CDPHandler` reaches all five doubles at once.
`TestTheDoublesMatchTheRealHandler` in `test_step_run.py` holds both halves
of the rule: this class has every name production calls, and no handler
double in `tests/` is declared without it.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from collections.abc import Generator

from browser_tools.lifecycle import LifecycleError


class HandlerSurface:
    """Every name a handler is asked for, answering inertly.

    The defaults are class attributes rather than `__init__` assignments,
    because two of the doubles replace `curated.CDPHandler` and are
    constructed with its signature. A subclass that never calls up still
    gets the whole surface.
    """

    #: The connection is up and no step has set a deadline.
    available = True
    connect_error: str | None = None
    deadline: float | None = None
    target_by: str | None = None
    caller_enabled: frozenset[str] = frozenset()
    screencast_frame_count = 0
    session: tuple[Any, str] | None = ("CLIENT", "SESSION-1")

    def run(self) -> None:
        """The runtime's own loop. A double is already `available`."""

    def configure_dialog_policy(self, value: str) -> None:
        pass

    def dialog_document(self) -> dict[str, Any]:
        return {}

    def start_run_network(self) -> None:
        """Begin the run-owned response capture."""

    def stop(self) -> None:
        """Close the session. A double that cares records it instead."""

    def set_deadline(self, deadline: float | None) -> None:
        self.deadline = deadline

    def record_caller_enable(self, method: str) -> None:
        domain, _, call = method.partition(".")
        if call == "enable" and domain:
            self.caller_enabled = self.caller_enabled | {domain}

    def require_session(self) -> tuple[Any, str]:
        from browser_tools.lifecycle import LifecycleError

        if self.session is None or not self.available:
            raise LifecycleError(self.connect_error or "the CDP session is not connected")
        return self.session

    def submit(self, coro: Any, timeout: float | None = None) -> Any:
        coro.close()
        return {}


    def wait_idle(self, timeout_ms: int, idle_ms: int) -> str:
        return "wait_idle-ok"

    def wait_stable(self, timeout_ms: int, stable_ms: int) -> str:
        return "wait_stable-ok"

    def list_frames(self) -> str:
        return "list_frames-ok"

    def select_frame(self, url_pattern: str) -> str:
        return "select_frame-ok"

    def reset_frame(self) -> str:
        return "reset_frame-ok"

    def frame_storage(self) -> str:
        return "get_frame_storage-ok"

    def screencast_start(self, fmt: str, max_frames: int) -> str:
        return "screencast_start-ok"

    def screencast_stop(self, out_dir: str) -> str:
        return "screencast_stop-ok"

    def click(self, uid: str) -> str:
        return "click-ok"

    def fill(self, uid: str, value: str) -> str:
        return "fill-ok"

    def navigate(self, url: str) -> dict[str, Any]:
        return {}

    def run_action(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {}

    def snapshot(self) -> str:
        return "snapshot-ok"

    def run_post_navigation_detection(self, max_retries: int | None = None) -> dict | None:
        return None

    def page_visibility_state(self) -> str | None:
        """What the focus guard reads before it lets input through."""
        return "visible"

    @contextlib.contextmanager
    def borrowed_frame_selection(self) -> Generator[None]:
        """No frame manager behind a double, so nothing to give back."""
        yield


class FakeHandler(HandlerSurface):
    """The run's session, and a log of everything that happened to it.

    One log for the handler and the steps together, so a test can assert
    *ordering across the two* - that the deadline was set before step 1 ran,
    not merely that it was set.
    """

    def __init__(self, log: list[Any] | None = None):
        self.log: list[Any] = [] if log is None else log
        self.session = ("CLIENT", "SESSION-1")
        self.available = True
        self.connect_error = None
        self.deadline: float | None = None
        self.deadlines: list[float | None] = []
        self.caller_enabled: frozenset[str] = frozenset()
        self.recorded_enables: list[str] = []
        self.screencast_frame_count = 0
        self.stopped = 0

    def record_caller_enable(self, method: str) -> None:
        self.recorded_enables.append(method)
        domain, _, call = method.partition(".")
        if call == "enable" and domain:
            self.caller_enabled = self.caller_enabled | {domain}

    def set_deadline(self, deadline: float | None) -> None:
        self.deadline = deadline
        self.deadlines.append(deadline)
        self.log.append(("deadline", deadline is not None))

    def require_session(self) -> tuple[Any, str]:
        assert self.session is not None, "the double always has a session"
        return self.session

    def stop(self) -> None:
        self.stopped += 1

    def submit(self, coro, timeout=None):
        coro.close()
        self.log.append(("submit", timeout))
        return {"sent": True}

    def snapshot(self) -> str:
        self.log.append(("native", "snapshot"))
        return "[uid=AB-1] RootWebArea"

    def run_post_navigation_detection(self, max_retries=None):
        self.log.append(("detect", max_retries))
        return {"detections": [], "auto_retried": False, "retries_used": 0}


class CuratedHandler(HandlerSurface):
    """A stand-in for the one-shot ``CDPHandler`` the handler transport builds.

    Records the tool calls with their parsed arguments and supplies canned responses.
    """

    #: Set by ``fake_handler`` for the next-constructed instance.
    tool_responses: ClassVar[dict[str, str | LifecycleError]] = {}
    native_responses: ClassVar[dict[str, str | dict[str, Any] | LifecycleError]] = {}
    #: What ``snapshot()`` returns.
    tree: ClassVar[str] = "snapshot-ok"
    detection: ClassVar[dict | None] = None
    #: What ``screencast_frame_count`` reports; the capture loop ends at once
    #: when it is already at or above the cap.
    frames: ClassVar[int] = 0
    instances: ClassVar[list[CuratedHandler]] = []

    def __init__(
        self,
        browser_url: str | None,
        mode: str = "full",
        target_spec: str | None = None,
        target_by: str | None = None,
        all_frames: bool = False,
    ) -> None:
        self.browser_url = browser_url
        self.mode = mode
        self.target_spec = target_spec
        self.target_by = target_by
        self.all_frames = all_frames
        #: Mirrors ``CDPHandler.deadline``: None outside a Step Run.
        self.deadline = None
        self.tool_calls: list[tuple[str, dict]] = []
        self.native_calls: list[tuple[str, dict]] = []
        self.detection_runs = 0
        self.detection_budgets: list[int | None] = []
        self.stopped = False
        #: Mirrors ``CDPHandler.connect_error``: None while the connection is
        #: still coming up, a reason once it has failed.
        self.connect_error: str | None = None
        #: Frames the bounded ``screencast`` capture will see buffered (#99).
        self.frame_count = CuratedHandler.frames
        CuratedHandler.instances.append(self)

    @property
    def available(self) -> bool:
        return True

    @property
    def screencast_frame_count(self) -> int:
        return self.frame_count

    def run(self) -> None:  # runs on a background thread; returns immediately
        return None

    def stop(self) -> None:
        self.stopped = True

    def _record_tool(self, name: str, arguments: dict) -> str:
        self.tool_calls.append((name, arguments))
        result = CuratedHandler.tool_responses.get(name, f"{name}-ok")
        if isinstance(result, LifecycleError):
            raise result
        return result

    def wait_idle(self, timeout_ms: int, idle_ms: int) -> str:
        return self._record_tool("wait_idle", {"timeout_ms": timeout_ms, "idle_ms": idle_ms})

    def wait_stable(self, timeout_ms: int, stable_ms: int) -> str:
        return self._record_tool("wait_stable", {"timeout_ms": timeout_ms, "stable_ms": stable_ms})

    def list_frames(self) -> str:
        return self._record_tool("list_frames", {})

    def select_frame(self, url_pattern: str) -> str:
        return self._record_tool("select_frame", {"url_pattern": url_pattern})

    def reset_frame(self) -> str:
        return self._record_tool("reset_frame", {})

    def frame_storage(self) -> str:
        return self._record_tool("get_frame_storage", {})

    def screencast_start(self, fmt: str, max_frames: int) -> str:
        return self._record_tool("screencast_start", {"format": fmt, "max_frames": max_frames})

    def screencast_stop(self, out_dir: str) -> str:
        return self._record_tool("screencast_stop", {"dir": out_dir})

    def _native_result[T](self, name: str, arguments: dict[str, Any], default: T) -> T:
        self.native_calls.append((name, arguments))
        result = self.native_responses.get(name, default)
        if isinstance(result, LifecycleError):
            raise result
        assert isinstance(result, type(default))
        return result

    def click(self, uid: str) -> str:
        return self._native_result("click", {"uid": uid}, "click-ok")

    def fill(self, uid: str, value: str) -> str:
        return self._native_result("fill", {"uid": uid, "value": value}, "fill-ok")

    def navigate(self, url: str) -> dict[str, Any]:
        return self._native_result("navigate", {"url": url}, {}).copy()

    def run_action(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._native_result(name, arguments, {}).copy()

    def snapshot(self) -> str:
        self.native_calls.append(("snapshot", {}))
        return CuratedHandler.tree

    def run_post_navigation_detection(self, max_retries: int | None = None) -> dict | None:
        self.detection_runs += 1
        self.detection_budgets.append(max_retries)
        return CuratedHandler.detection

    def page_visibility_state(self) -> str | None:
        return "visible"
