"""Screencast capture state machine, extracted from CDPHandler.

Owns the Page.startScreencast frame buffer, the flow-control ack that keeps the
stream moving, and the write-to-dir on stop. CDPHandler holds one instance and
delegates capture start and stop to it.

The recorder is constructed without a CDP client and bound to one on each
start(); the frame callback the CDP read loop fires (:meth:`on_frame`) acks via
the bound client. Acks are scheduled with ``ensure_future`` rather than awaited,
because the read loop is what resolves the ack's response - awaiting inline
would deadlock. The recorder holds every in-flight ack task, because the event
loop keeps only a weak reference: an unheld task can be garbage-collected
mid-flight, and the ack then never happens, stalling the stream through CDP
flow control.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
from pathlib import Path
from typing import Any

from .lifecycle import LifecycleError

logger = logging.getLogger(__name__)


def _cdp_error_class() -> type[Exception]:
    """Import CDPError lazily.

    The import is deferred until a capture actually starts - the same trick
    cdp_handler uses.
    """
    from .cdp_client import CDPError

    return CDPError


class ScreencastRecorder:
    """Buffer painted frames between screencast_start and screencast_stop.

    Attributes:
        active: Whether a capture is in progress (set by start, cleared by stop
            or a failed start).
    """

    def __init__(self) -> None:
        self._active: bool = False
        self._frames: list[dict[str, Any]] = []
        self._max_frames: int = 600
        self._format: str = "jpeg"
        self._cdp: Any = None
        self._acks: set[asyncio.Task[None]] = set()

    @property
    def active(self) -> bool:
        """Whether a screencast capture is currently in progress."""
        return self._active

    @property
    def frame_count(self) -> int:
        """How many frames are buffered right now.

        A bounded capture (``bt screencast --dir DIR``) polls this so it can
        stop as soon as ``--max-frames`` is reached instead of waiting out the
        whole ``--duration`` against a stream CDP flow control has paused.
        """
        return len(self._frames)

    @property
    def pending_acks(self) -> int:
        """How many frame acks are in flight.

        Zero outside a capture, and zero again once :meth:`stop` returns.
        """
        return len(self._acks)

    def on_frame(self, params: dict[str, Any]) -> None:
        """Buffer one frame and ack it so the stream continues.

        Called from the CDP read loop, so this stays synchronous. Once the
        buffer is full we stop acking, which pauses the stream (CDP flow
        control) instead of growing memory without bound.
        """
        if not self._active:
            return
        if len(self._frames) >= self._max_frames:
            return
        self._frames.append(
            {
                "data": params.get("data", ""),
                "timestamp": params.get("metadata", {}).get("timestamp"),
            }
        )
        session_id = params.get("sessionId")
        cdp = self._cdp
        if session_id is not None and cdp is not None:
            task = asyncio.ensure_future(self._ack(cdp, session_id))
            self._acks.add(task)
            task.add_done_callback(self._acks.discard)

    async def _ack(self, cdp: Any, session_id: int) -> None:
        """Ack a frame; failures are best-effort (the stream will retry)."""
        try:
            await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:
            logger.debug("screencast ack failed", exc_info=True)

    async def _drain_acks(self) -> None:
        """Wait out every in-flight ack, so none outlives the capture.

        An ack still pending when the capture ends has nothing left to ack.
        Cancel it and collect it, rather than leave a task the loop will
        later report as destroyed while pending.
        """
        pending = list(self._acks)
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._acks.clear()

    def _unsubscribe(self, cdp: Any) -> None:
        """Tear down a started capture's subscription and active flag."""
        self._active = False
        cdp.off("Page.screencastFrame", self.on_frame)

    async def start(self, cdp: Any, fmt: str, max_frames: int) -> str:
        """Start buffering every painted frame via Page.startScreencast.

        Args:
            cdp: Connected CDPClient.
            fmt: Frame format, JPEG or PNG.
            max_frames: Maximum number of frames to buffer.

        Returns:
            Confirmation that recording started.

        Raises:
            LifecycleError: Recording is active, the format is invalid, or start failed.
        """
        if self._active:
            raise LifecycleError(
                "a screencast is already recording in this process. "
                "One 'screencast' invocation captures and writes its own frames; "
                "there is no separate start and stop."
            )

        fmt = fmt.lower()
        if fmt not in ("jpeg", "png"):
            raise LifecycleError("format must be 'jpeg' or 'png'")

        self._frames = []
        self._acks = set()
        self._format = fmt
        self._max_frames = max(1, max_frames)
        self._active = True
        self._cdp = cdp
        cdp.on("Page.screencastFrame", self.on_frame)

        params: dict[str, Any] = {
            "format": fmt,
            "everyNthFrame": 1,
        }
        if fmt == "jpeg":
            params["quality"] = 80

        try:
            await cdp.send("Page.startScreencast", params)
        except _cdp_error_class() as exc:
            self._unsubscribe(cdp)
            raise LifecycleError(f"Page.startScreencast failed: {exc}") from exc
        except Exception as exc:
            logger.exception("Unexpected error in Page.startScreencast")
            self._unsubscribe(cdp)
            raise LifecycleError("Page.startScreencast failed") from exc
        return (
            "Screencast recording. Frames are buffered in this process and written "
            "when the capture ends at its duration or its frame cap."
        )

    async def stop(self, cdp: Any, out_dir: str) -> str:
        """Stop the screencast and write buffered frames to a directory.

        Args:
            cdp: Connected CDPClient.
            out_dir: Directory for timestamped frames and the manifest.

        Returns:
            The capture summary and output location.

        Raises:
            LifecycleError: No capture is active, the directory is missing, or writing failed.
        """
        if not self._active:
            raise LifecycleError(
                "no screencast is recording in this process. The frame buffer is "
                "process-local, so a capture started elsewhere cannot be stopped here."
            )

        self._active = False
        with contextlib.suppress(Exception):
            await cdp.send("Page.stopScreencast")  # best-effort
        cdp.off("Page.screencastFrame", self.on_frame)
        await self._drain_acks()

        frames = self._frames
        self._frames = []
        truncated = len(frames) >= self._max_frames
        ext = "jpg" if self._format == "jpeg" else "png"

        lines = [f"Captured {len(frames)} frames."]
        if truncated:
            lines.append(
                f"Note: hit the frame cap of {self._max_frames}; "
                "capture may be truncated. Raise it with --max-frames N, or "
                "shorten the capture with --duration SECONDS."
            )

        out_dir = out_dir.strip()
        if not out_dir:
            raise LifecycleError("dir is required to write screencast frames")
        try:
            base = Path(out_dir).resolve()
            base.mkdir(parents=True, exist_ok=True)
            manifest = []
            for i, frame in enumerate(frames):
                fname = f"frame_{i:05d}.{ext}"
                (base / fname).write_bytes(base64.b64decode(frame["data"]))
                manifest.append({"file": fname, "timestamp": frame["timestamp"]})
            (base / "frames.json").write_text(json.dumps(manifest, indent=2))
            lines.append(f"Wrote {len(frames)} frames + frames.json to {base}")
        except Exception as exc:
            logger.exception("could not write screencast frames")
            raise LifecycleError("could not write frames") from exc
        return "\n".join(lines)


__all__ = ["ScreencastRecorder"]
