"""JavaScript CPU profiling as a Bounded Capture: the ``cpu-profile`` verb.

The profiler used to be a second console script that took a debugging port.
Its default port could belong to another browser, and a caller had to read
the right one out of ``bt status`` first (#287). This is the same capture
over the invocation's attached session, so it takes an instance, a page
selector and ``--endpoint`` like ``trace`` and ``heap``. The CLI front opens
that session and hands it in, which keeps this module out of the import
cycle ``curated`` sits in.

Two modes, each of which starts, collects and exits in one invocation:

- a fixed window of ``--duration`` seconds;
- ``--watch``, which starts the profiler, waits for the page's main thread
  to become busy, and then records for ``--duration`` seconds more.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from typing import TYPE_CHECKING, Any

from . import cli_verbs
from .lifecycle import LifecycleError
from .one_shot import cli_cdp_errors, domains_enabled
from .usage import UsageError

if TYPE_CHECKING:
    import argparse
    from contextlib import AbstractContextManager

#: Seconds recorded when ``--duration`` is not given.
DEFAULT_DURATION = 5.0
#: Seconds ``--watch`` waits for a busy main thread when ``--timeout`` is not given.
DEFAULT_WATCH_TIMEOUT = 60.0
#: How many functions the document lists, by self time.
TOP_FUNCTIONS = 20
FORMATS = ("json", "text")

#: ``--watch`` reads the page's cumulative task time this often.
POLL_SECONDS = 0.5
#: Task time added between two reads that counts as a busy main thread. It
#: equals the poll interval, so the thread was running tasks for all of it.
BUSY_SECONDS = 0.5
#: Bound on each protocol call. A page whose main thread is blocked answers
#: late, and a watch exists to catch exactly that page.
SEND_TIMEOUT = 120.0


def add_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """Add the ``cpu-profile`` verb.

    Args:
        sub: The CLI's subparsers.
    """
    parser = sub.add_parser(
        "cpu-profile", help="Profile the page's JavaScript CPU time for a bounded window"
    )
    parser.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=DEFAULT_DURATION,
        metavar="SECONDS",
        help=f"Record for this many seconds (default: {DEFAULT_DURATION:g})",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Wait for the main thread to become busy, then record for --duration",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help=f"With --watch, stop waiting after this long (default: {DEFAULT_WATCH_TIMEOUT:g})",
    )
    parser.add_argument(
        "--format",
        choices=FORMATS,
        default="json",
        help="json (default) prints one document; text prints a table",
    )
    parser.add_argument(
        "--target", metavar="SPEC", help="Select the page target (1-based index or id)"
    )
    cli_verbs.add_endpoint(parser)


def check(duration: float, watch: bool, timeout: float | None) -> None:
    """Reject a capture that cannot run, without opening a connection.

    Args:
        duration: The ``--duration`` value, in seconds.
        watch: Whether ``--watch`` was given.
        timeout: The ``--timeout`` value in seconds, or None.

    Raises:
        UsageError: A value is not a positive finite number, or ``--timeout``
            was given without ``--watch`` (exit 2).
    """
    if not math.isfinite(duration) or duration <= 0:
        raise UsageError("cpu-profile --duration must be finite and positive")
    if timeout is None:
        return
    if not watch:
        raise UsageError("cpu-profile --timeout applies to --watch; without it, use --duration")
    if not math.isfinite(timeout) or timeout <= 0:
        raise UsageError("cpu-profile --timeout must be finite and positive")


def analyze_profile(profile: dict[str, Any], top_n: int = TOP_FUNCTIONS) -> list[dict[str, Any]]:
    """The functions of a CDP CPU profile that took the most self time.

    Args:
        profile: The ``profile`` object ``Profiler.stop`` returns.
        top_n: How many functions to return.

    Returns:
        One row per function, longest self time first: ``name``, ``url``,
        ``line`` (1-based), ``selfTime`` in milliseconds and ``hitCount``.
    """
    samples = profile.get("samples") or []
    time_deltas = profile.get("timeDeltas") or []
    self_micros: dict[int, int] = {}
    for index, node_id in enumerate(samples):
        delta = time_deltas[index] if index < len(time_deltas) else 0
        self_micros[node_id] = self_micros.get(node_id, 0) + delta

    rows: list[dict[str, Any]] = []
    for node in profile.get("nodes") or []:
        micros = self_micros.get(node["id"], 0)
        hits = node.get("hitCount", 0)
        if micros <= 0 and hits <= 0:
            continue
        frame = node.get("callFrame", {})
        rows.append(
            {
                "name": frame.get("functionName") or "(anonymous)",
                "url": frame.get("url", ""),
                "line": frame.get("lineNumber", 0) + 1,
                "selfTime": micros / 1000,
                "hitCount": hits,
            }
        )
    rows.sort(key=lambda row: row["selfTime"], reverse=True)
    return rows[:top_n]


def render(document: dict[str, Any], fmt: str) -> str:
    """What the verb prints on stdout.

    Args:
        document: What :func:`capture` returned.
        fmt: ``json`` or ``text``.

    Returns:
        The document as indented JSON, like every other verb's output, or
        the table of :func:`text_report`.
    """
    return text_report(document) if fmt == "text" else json.dumps(document, indent=2)


def text_report(document: dict[str, Any]) -> str:
    """The table ``--format text`` prints.

    Args:
        document: What :func:`capture` returned.

    Returns:
        The report, without a trailing newline.
    """
    lines: list[str] = []
    watch = document.get("watch")
    if watch is not None and not watch["triggered"]:
        lines.append(
            f"The main thread did not become busy within {watch['waited']:g}s; "
            "this is the profile of the whole wait.\n"
        )
    functions = document["functions"]
    if not functions:
        lines.append("No profile data collected")
        return "\n".join(lines)
    lines.append("Top functions by self-time:\n")
    lines.append(f"{'Function':<40} {'Time (ms)':<12} {'Hits':<8} Location")
    lines.append("-" * 100)
    for row in functions:
        name = row["name"][:38] + ".." if len(row["name"]) > 40 else row["name"]
        file_name = row["url"].split("/")[-1] if row["url"] else ""
        location = f"{file_name}:{row['line']}" if file_name else ""
        lines.append(f"{name:<40} {row['selfTime']:<12.2f} {row['hitCount']:<8} {location}")
    return "\n".join(lines)


async def _task_seconds(cdp: Any, session_id: str) -> float | None:
    """The page's cumulative main-thread task time, or None when not reported.

    Args:
        cdp: The browser connection.
        session_id: The page session.

    Returns:
        ``TaskDuration`` from ``Performance.getMetrics``, in seconds.
    """
    result = await cdp.send(
        "Performance.getMetrics", {}, session_id=session_id, timeout=SEND_TIMEOUT
    )
    for metric in result.get("metrics", []):
        if metric.get("name") == "TaskDuration":
            return float(metric["value"])
    return None


async def _wait_until_busy(cdp: Any, session_id: str, timeout: float) -> dict[str, Any]:
    """Poll task time until the main thread is busy or ``timeout`` passes.

    Args:
        cdp: The browser connection.
        session_id: The page session.
        timeout: Seconds to wait.

    Returns:
        ``triggered``, and ``waited`` in seconds.
    """
    started = time.monotonic()
    previous: float | None = None
    while time.monotonic() - started < timeout:
        current = await _task_seconds(cdp, session_id)
        if previous is not None and current is not None and current - previous > BUSY_SECONDS:
            return {"triggered": True, "waited": round(time.monotonic() - started, 3)}
        previous = current
        await asyncio.sleep(POLL_SECONDS)
    return {"triggered": False, "waited": round(time.monotonic() - started, 3)}


async def _capture(
    cdp: Any, session_id: str, duration: float, watch_timeout: float | None
) -> dict[str, Any]:
    """Record one profile on an attached page session.

    Args:
        cdp: The browser connection.
        session_id: The page session.
        duration: Seconds to record, after the busy period under a watch.
        watch_timeout: Seconds to wait for a busy main thread first, or None
            for a fixed window.

    Returns:
        The capture's document; see :func:`capture`.
    """
    domains = ["Profiler"] if watch_timeout is None else ["Profiler", "Performance"]
    document: dict[str, Any] = {}
    async with domains_enabled(cdp, session_id, domains):
        await cdp.send("Profiler.start", {}, session_id=session_id, timeout=SEND_TIMEOUT)
        started = time.monotonic()
        try:
            if watch_timeout is not None:
                document["watch"] = await _wait_until_busy(cdp, session_id, watch_timeout)
            if watch_timeout is None or document["watch"]["triggered"]:
                await asyncio.sleep(duration)
        except BaseException:
            # Stop what was started, and report the failure that got here: a
            # stop that fails too must not replace it.
            with contextlib.suppress(Exception):
                await cdp.send("Profiler.stop", {}, session_id=session_id, timeout=SEND_TIMEOUT)
            raise
        stopped = await cdp.send("Profiler.stop", {}, session_id=session_id, timeout=SEND_TIMEOUT)
        profile: dict[str, Any] = stopped.get("profile") or {}
    return {
        "duration": round(time.monotonic() - started, 3),
        "samples": len(profile.get("samples") or []),
        **document,
        "functions": analyze_profile(profile),
    }


@cli_cdp_errors
def capture(
    args: argparse.Namespace, session: AbstractContextManager[Any]
) -> dict[str, Any]:
    """Profile the selected page and return the report document.

    Args:
        args: The parsed ``cpu-profile`` invocation.
        session: Opens the invocation's page session, as
            ``curated.capture_session`` does. It is entered here, so a usage
            error is raised before anything connects.

    Returns:
        ``duration`` (seconds the profiler ran), ``samples``, ``functions``
        (the rows of :func:`analyze_profile`), and under ``--watch`` a
        ``watch`` object with ``triggered`` and ``waited``.

    Raises:
        UsageError: See :func:`check` (exit 2).
        LifecycleError: The page could not be reached, a protocol call
            failed, or the page did not answer one within
            :data:`SEND_TIMEOUT` (exit 1).
    """
    check(args.duration, args.watch, args.timeout)
    watch_timeout = None
    if args.watch:
        watch_timeout = DEFAULT_WATCH_TIMEOUT if args.timeout is None else args.timeout
    with session as opened:
        cdp, session_id = opened.require_session()
        try:
            return opened.submit(_capture(cdp, session_id, args.duration, watch_timeout))
        except TimeoutError as exc:
            # The client raises a bare TimeoutError, which no caller above
            # turns into a diagnostic.
            raise LifecycleError(
                f"cpu-profile: the page did not answer a profiler call within "
                f"{SEND_TIMEOUT:g}s. Its main thread may be blocked; no profile was read."
            ) from exc
