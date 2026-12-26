"""Shared fakes and fixtures for the ``bt open-link`` tests.

Imported explicitly by the test modules; everything here is synthetic.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from browser_tools import login_ownership, open_link
from browser_tools.core import registry as core_registry
from browser_tools.core.errors import CDPError
from browser_tools.login_ownership import OwnershipSnapshot

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterator

ORIGIN = "https://link.example"
OWNER_PID = 2_000_000_000
OWNER_START = "START-TOKEN-1"
OWNER_DIR = "/recorded/session-dir"
CANARY = "CANARY-q7x91k2m"
LINK = f"{ORIGIN}/signin?token={CANARY}"
LINK_BYTES = LINK.encode("utf-8")


@contextlib.contextmanager
def descriptor(payload: bytes, *, hold_open: bool = False) -> Iterator[int]:
    """A pipe holding ``payload``, yielded as its read end.

    Args:
        payload: Bytes written to the pipe, possibly empty.
        hold_open: Keep the write end open (the writer never finished), for
            deadline tests.

    Yields:
        The read end of the pipe. The verb under test closes it; a second
        close here is suppressed.
    """
    read_fd, write_fd = os.pipe()
    if payload:
        os.write(write_fd, payload)
    if not hold_open:
        os.close(write_fd)
    try:
        yield read_fd
    finally:
        if hold_open:
            os.close(write_fd)
        with contextlib.suppress(OSError):
            os.close(read_fd)


class FakeCDP:
    """The open-link command surface, scriptable and logged.

    The session seam is mocked out, so the fake answers only the
    connected-browser identity check and the one navigation.
    """

    def __init__(self, log: list[tuple[str, Any]]) -> None:
        self.log = log
        self.process_info: dict[str, Any] | Exception = {
            "processInfo": [{"type": "browser", "id": OWNER_PID, "cpuTime": 0.5}]
        }
        self.navigate_reply: object = {"frameId": "F1", "loaderId": "L9"}
        self.navigate_seconds: float | None = None
        self.ws_url = "ws://localhost:9500/devtools/browser/invented"
        self.connected = True
        self.client_log_line: str | None = None

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> object:
        self.log.append((method, params))
        if method == "SystemInfo.getProcessInfo":
            if isinstance(self.process_info, Exception):
                raise self.process_info
            return self.process_info
        if method == "Page.navigate":
            if self.client_log_line is not None:
                logging.getLogger("browser_tools.core.cdp_client").error(
                    "Unexpected error in receive loop: %s", self.client_log_line
                )
            if self.navigate_seconds is not None:
                await asyncio.sleep(self.navigate_seconds)
            if isinstance(self.navigate_reply, Exception):
                raise self.navigate_reply
            return self.navigate_reply
        raise CDPError(-32000, f"unexpected method {method}")


@pytest.fixture
def registry(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> str:
    """An isolated registry holding one ownership-bearing Chrome instance.

    The row carries the evidence the real check requires; the recorded PID is
    deliberately nonexistent, so recorded-owner verification is mocked at the
    seam (login_ownership's own tests and the live module cover the real
    check) while the connected-browser check runs for real against the fake.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Sets the registry environment variable.

    Returns:
        The isolated registry path.
    """
    path = str(tmp_path / "registry.json")
    monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", path)
    core_registry._save_registry(  # pyright: ignore[reportPrivateUsage]
        {"web-01": {
            "port": 9500,
            "pid": OWNER_PID,
            "browser_version": "Chrome/1",
            "user_data_dir": OWNER_DIR,
            "pid_start": OWNER_START,
            "engine": "chrome",
        }},
        path,
    )
    return path


@pytest.fixture
def owned_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand past the recorded-owner check; the connected check stays real.

    Args:
        monkeypatch: Patches the ownership seam.
    """
    monkeypatch.setattr(
        login_ownership, "verify_recorded_owner",
        lambda entry, deadline: OwnershipSnapshot(
            pid=OWNER_PID, pid_start=OWNER_START, user_data_dir=OWNER_DIR, port=9500,
        ),
    )
    monkeypatch.setattr(
        login_ownership, "_identity_holds", lambda snapshot, deadline: None
    )


@pytest.fixture
def harness(
    monkeypatch: pytest.MonkeyPatch, registry: str, owned_instance: None
) -> Any:
    """An open-link run over the fake CDP, with the session seam mocked.

    Args:
        monkeypatch: Patches the session seam.
        registry: The isolated registry path.
        owned_instance: The ownership stand-in.

    Returns:
        The fake CDP, its log, the opened sessions, and a run helper.
    """
    log: list[tuple[str, Any]] = []
    fake = FakeCDP(log)
    opened_sessions: list[tuple[int, str | None, str | None]] = []

    @contextlib.asynccontextmanager
    async def fake_session(
        port: int, target_spec: str | None, target_by: str | None
    ) -> AsyncGenerator[tuple[FakeCDP, str]]:
        opened_sessions.append((port, target_spec, target_by))
        yield fake, "S1"

    monkeypatch.setattr(open_link, "one_shot_page_session", fake_session)

    def run(**overrides: Any) -> tuple[dict[str, Any], bool]:
        values: dict[str, Any] = {
            "instance": None,
            "link_fd": None,
            "origin": ORIGIN,
            "target": None,
            "timeout_ms": open_link.DEFAULT_OPEN_LINK_TIMEOUT_MS,
        }
        values.update(overrides)
        return open_link.open_link(
            argparse.Namespace(**values), registry_path=registry
        )

    return SimpleNamespace(fake=fake, log=log, opened_sessions=opened_sessions, run=run)
