"""The ``bt open-link`` verb: grammar, private read, outcomes, and no leaks.

Everything here runs through ``cli.main`` or the module entry point with fakes
standing in for the browser session, so a test proves what a shell would see:
the exit code, the JSON on stdout, the fixed diagnostic on stderr, and the
absence of the link's canary token in every output channel and in every raised
exception, whatever the outcome.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import socket
import time
import traceback
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from browser_tools import cli, login_ownership, open_link
from browser_tools.core import registry as core_registry
from browser_tools.core.errors import CDPError
from browser_tools.credential_relay import Secret
from browser_tools.login_ownership import OwnershipError, OwnershipSnapshot
from browser_tools.open_link import OpenLinkError
from browser_tools.usage import UsageError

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


def _stub_recording(seen: dict[str, Any]) -> Any:
    """A dispatch stub that records the namespace it received.

    Args:
        seen: The dict the stub records into.

    Returns:
        The stub, matching the dispatch call shape.
    """

    def stub(
        args: argparse.Namespace, *, registry_path: str | None
    ) -> tuple[dict[str, Any], bool]:
        seen.update(vars(args))
        seen["registry_path"] = registry_path
        return ({"status": "opened", "instance": "web-01", "origin": ORIGIN}, True)

    return stub


class TestGrammar:
    def test_the_verb_parses_and_dispatches(
        self, registry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}
        monkeypatch.setattr(open_link, "open_link", _stub_recording(seen))
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 0
        assert seen["instance"] is None
        assert seen["timeout_ms"] == open_link.DEFAULT_OPEN_LINK_TIMEOUT_MS
        assert seen["origin"] == ORIGIN
        assert seen["target"] is None
        assert seen["registry_path"] == registry

    def test_leading_instance_syntax_dispatches(
        self, registry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}
        monkeypatch.setattr(open_link, "open_link", _stub_recording(seen))
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["web-01", "open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 0
        assert seen["instance"] == "web-01"

    def test_target_chooses_index_or_id_prefix(
        self, registry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}
        monkeypatch.setattr(open_link, "open_link", _stub_recording(seen))
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN, "--target", "2"]
            ) == 0
        assert seen["target"] == "2"

    def test_open_link_is_a_known_verb_for_instance_disambiguation(self) -> None:
        assert "open-link" in cli.KNOWN_VERBS

    def test_no_secret_or_endpoint_flags_exist(self, registry: str) -> None:
        for flag in ("--endpoint", "--text"):  # argparse-owned: SystemExit
            with pytest.raises(SystemExit) as excinfo:
                cli.main(["open-link", "--link-fd", "5", "--origin", ORIGIN, flag, "v"])
            assert excinfo.value.code == 2, flag
        # --chrome-profile is refused after parsing: the verb has no endpoint.
        assert cli.main(
            ["open-link", "--link-fd", "5", "--origin", ORIGIN,
             "--chrome-profile", "v"]
        ) == 2


class TestUsageErrors:
    """Exit 2, before anything is read and before any browser is touched."""

    def test_missing_fd_is_an_argparse_error(self, registry: str) -> None:
        with pytest.raises(SystemExit) as excinfo:
            cli.main(["open-link", "--origin", ORIGIN])
        assert excinfo.value.code == 2

    def test_missing_origin_is_an_argparse_error(self, registry: str) -> None:
        with pytest.raises(SystemExit) as excinfo:
            cli.main(["open-link", "--link-fd", "5"])
        assert excinfo.value.code == 2

    def test_a_non_integer_fd_is_an_argparse_error(self, registry: str) -> None:
        with pytest.raises(SystemExit) as excinfo:
            cli.main(["open-link", "--link-fd", "abc", "--origin", ORIGIN])
        assert excinfo.value.code == 2

    @pytest.mark.parametrize("bad", ["0", "1", "2", "-3"])
    def test_fd_below_three_is_exit_2(
        self, registry: str, capsys: pytest.CaptureFixture[str], bad: str
    ) -> None:
        assert cli.main(["open-link", "--link-fd", bad, "--origin", ORIGIN]) == 2
        assert "3 or more" in capsys.readouterr().err

    def test_a_boolean_fd_is_refused_at_the_boundary(self, registry: str) -> None:
        args = argparse.Namespace(
            instance=None, link_fd=True, origin=ORIGIN, target=None,
            timeout_ms=30_000,
        )
        with pytest.raises(UsageError, match="3 or more"):
            open_link.open_link(args, registry_path=registry)

    @pytest.mark.parametrize(
        "bad",
        [
            "https://EXAMPLE.com",       # not a lower-case host
            "https://example.com/path",  # path
            "https://example.com/",      # a trailing slash is a path
            "https://example.com?q=1",   # query
            "https://example.com#f",     # fragment
            "https://user@example.com",  # userinfo
            "https://example.com:notaport",
            "https://example.com:",
            "https://example.com:0",
            "https://example.com:70000",
            "ftp://example.com",
            "example.com",
            "http://example.com",        # http outside loopback
            "http://127.0.0.1.evil.example",
            "https://",
            "https://[::1",              # unterminated IPv6
            "https://[::1]:notaport",
        ],
    )
    def test_bad_origin_shapes_are_exit_2(
        self, registry: str, capsys: pytest.CaptureFixture[str], bad: str
    ) -> None:
        assert cli.main(["open-link", "--link-fd", "5", "--origin", bad]) == 2
        assert "--origin" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "good",
        [
            "https://example.com",
            "https://example.com:8443",
            "http://127.0.0.1",
            "http://127.0.0.1:3000",
            "http://localhost:3000",
            "https://[::1]:8443",
        ],
    )
    def test_accepted_origin_shapes_pass_validation(self, good: str) -> None:
        assert open_link.validate_origin(good) is None

    @pytest.mark.parametrize("bad", ["0", "-5", "1" + "0" * 400])
    def test_the_timeout_follows_login_s_validation(
        self, registry: str, capsys: pytest.CaptureFixture[str], bad: str
    ) -> None:
        assert cli.main(
            ["open-link", "--link-fd", "5", "--origin", ORIGIN, "--timeout-ms", bad]
        ) == 2
        assert "timeout-ms" in capsys.readouterr().err

    def test_a_usage_error_reads_nothing(self, registry: str) -> None:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, LINK_BYTES)
        os.close(write_fd)
        args = argparse.Namespace(
            instance=None, link_fd=read_fd, origin="https://Bad.example",
            target=None, timeout_ms=30_000,
        )
        with pytest.raises(UsageError, match="--origin"):
            open_link.open_link(args, registry_path=registry)
        assert os.read(read_fd, 64) == LINK_BYTES  # nothing was consumed
        os.close(read_fd)


class TestReadRefusals:
    """Every read refusal: fixed diagnostic, no session, fd closed."""

    def test_a_regular_file_descriptor_is_not_a_pipe(
        self, harness: Any, tmp_path: Any
    ) -> None:
        plain = tmp_path / "plain.txt"
        plain.write_text(LINK)
        fd = os.open(plain, os.O_RDONLY)
        with pytest.raises(OpenLinkError, match="not a pipe or a socket"):
            harness.run(link_fd=fd)
        assert harness.opened_sessions == []
        with pytest.raises(OSError):  # the verb closed it: every path does
            os.close(fd)

    def test_a_socket_pair_end_is_read_like_a_pipe(self, harness: Any) -> None:
        # Node hands a child a socket pair end for an extra stdio entry.
        ours, theirs = socket.socketpair()
        ours.sendall(LINK_BYTES)
        ours.close()
        document, opened = harness.run(link_fd=theirs.detach())
        assert opened is True
        assert document["status"] == "opened"
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 1

    def test_a_closed_descriptor_is_refused(self, harness: Any) -> None:
        fd = os.open(os.devnull, os.O_RDONLY)
        os.close(fd)
        with pytest.raises(OpenLinkError, match="not a pipe"):
            harness.run(link_fd=fd)
        with pytest.raises(OSError):
            os.close(fd)

    def test_an_empty_value_is_refused(self, harness: Any) -> None:
        with pytest.raises(OpenLinkError, match="held no link"), descriptor(b"") as fd:
            harness.run(link_fd=fd)
        assert harness.opened_sessions == []

    def test_overflow_discards_and_never_truncates(self, harness: Any) -> None:
        with (
            pytest.raises(OpenLinkError, match="exceeded the 8192-byte bound"),
            descriptor(b"a" * 8193) as fd,
        ):
            harness.run(link_fd=fd)
        assert harness.opened_sessions == []

    def test_bad_utf8_is_refused(self, harness: Any) -> None:
        with (
            pytest.raises(OpenLinkError, match="not valid UTF-8"),
            descriptor(b"https://link.example/\xff\xfe") as fd,
        ):
            harness.run(link_fd=fd)
        assert harness.opened_sessions == []

    @pytest.mark.parametrize(
        "payload",
        [
            f"{ORIGIN}/a b".encode(),        # space
            f"{ORIGIN}/a\tb".encode(),       # tab
            (LINK + "\n").encode(),          # trailing newline is not trimmed
            f"{ORIGIN}/a\x01b".encode(),     # control character
            f"{ORIGIN}/a\x7fb".encode(),     # DEL
            f"{ORIGIN}/caf\u00e9".encode(),  # non-ASCII
            f"{ORIGIN}/a\\b".encode(),       # backslash
        ],
    )
    def test_forbidden_characters_are_refused(
        self, harness: Any, payload: bytes
    ) -> None:
        with pytest.raises(OpenLinkError, match="printable ASCII"), descriptor(payload) as fd:
            harness.run(link_fd=fd)
        assert harness.opened_sessions == []

    def test_a_link_off_the_origin_is_refused(self, harness: Any) -> None:
        with (
            pytest.raises(OpenLinkError, match="does not start with"),
            descriptor(b"https://other.example/x") as fd,
        ):
            harness.run(link_fd=fd)
        assert harness.opened_sessions == []

    @pytest.mark.parametrize(
        "trick",
        [
            b"https://claude.ai.evil.example/x",
            b"https://claude.ai@evil.example/x",
        ],
    )
    def test_origin_prefix_tricks_are_refused(self, harness: Any, trick: bytes) -> None:
        with pytest.raises(OpenLinkError, match="does not start with"), descriptor(trick) as fd:
            harness.run(link_fd=fd, origin="https://claude.ai")
        assert harness.opened_sessions == []

    def test_the_read_is_bounded_by_the_deadline(self, harness: Any) -> None:
        with (
            pytest.raises(OpenLinkError, match="did not arrive before the deadline"),
            descriptor(b"https://link.example/na", hold_open=True) as fd,
        ):
            started = time.monotonic()
            harness.run(link_fd=fd, timeout_ms=250)
            assert time.monotonic() - started < 5
        assert harness.opened_sessions == []

    @pytest.mark.parametrize(
        "payload",
        [b"", b"a" * 8193, b"https://other.example/x"],
    )
    def test_the_descriptor_is_closed_on_every_refusal_path(
        self, harness: Any, payload: bytes
    ) -> None:
        with pytest.raises(OpenLinkError), descriptor(payload) as fd:
            harness.run(link_fd=fd)
        with pytest.raises(OSError):  # already closed by the verb
            os.close(fd)

    def test_the_descriptor_is_closed_on_the_success_path(self, harness: Any) -> None:
        with descriptor(LINK_BYTES) as fd:
            harness.run(link_fd=fd)
        with pytest.raises(OSError):  # already closed by the verb
            os.close(fd)


class TestOutcomes:
    """The outcomes: exact documents, the recorded port, one navigation."""

    def test_an_accepted_reply_prints_opened(self, harness: Any) -> None:
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd)
        assert (document, opened) == (
            {"status": "opened", "instance": "web-01", "origin": ORIGIN}, True
        )
        assert harness.opened_sessions == [(9500, None, None)]
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 1

    def test_the_target_reaches_the_session(self, harness: Any) -> None:
        with descriptor(LINK_BYTES) as fd:
            harness.run(link_fd=fd, target="2")
        assert harness.opened_sessions == [(9500, "2", "index")]

    def test_an_error_text_reply_is_unconfirmed(self, harness: Any) -> None:
        harness.fake.navigate_reply = {"errorText": "net::ERR_ABORTED"}
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd)
        assert (document, opened) == (
            {"status": "unconfirmed", "instance": "web-01", "origin": ORIGIN}, False
        )
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 1

    def test_a_transport_failure_at_the_send_is_unconfirmed(self, harness: Any) -> None:
        harness.fake.navigate_reply = CDPError(-32000, "SENTINEL-transport")
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd)
        assert document["status"] == "unconfirmed" and opened is False
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 1

    def test_a_hang_past_the_deadline_is_unconfirmed(self, harness: Any) -> None:
        harness.fake.navigate_seconds = 1.0
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd, timeout_ms=250)
        assert document["status"] == "unconfirmed" and opened is False
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 1

    def test_a_malformed_reply_is_unconfirmed(self, harness: Any) -> None:
        harness.fake.navigate_reply = None
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd)
        assert document["status"] == "unconfirmed" and opened is False

    def test_exactly_8192_bytes_is_not_overflow(self, harness: Any) -> None:
        base = f"{ORIGIN}/signin?token={CANARY}"
        link = base + "a" * (8192 - len(base))
        with descriptor(link.encode()) as fd:
            document, opened = harness.run(link_fd=fd)
        assert document["status"] == "opened" and opened is True

    def test_a_connected_identity_mismatch_is_refused(self, harness: Any) -> None:
        harness.fake.process_info = {
            "processInfo": [{"type": "browser", "id": OWNER_PID + 1}]
        }
        with (
            pytest.raises(OpenLinkError, match="not the registered instance"),
            descriptor(LINK_BYTES) as fd,
        ):
            harness.run(link_fd=fd)
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 0


class TestCliOutcomes:
    """What a shell sees: exact stdout, stderr class, and exit code."""

    def test_opened_exits_zero_with_the_document_only(
        self, registry: str, harness: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 0
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {
            "status": "opened", "instance": "web-01", "origin": ORIGIN,
        }
        assert captured.err == ""

    def test_unconfirmed_exits_one_with_document_and_fixed_sentence(
        self, registry: str, harness: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        harness.fake.navigate_reply = {"errorText": "net::ERR_ABORTED"}
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {
            "status": "unconfirmed", "instance": "web-01", "origin": ORIGIN,
        }
        assert "error:" in captured.err
        assert "may have been opened and was not sent again" in captured.err

    def test_a_failure_before_the_send_prints_nothing_on_stdout(
        self, registry: str, harness: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "ghost", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "error:" in captured.err
        assert "Nothing was opened." in captured.err

    def test_ownership_refused_opens_no_session(
        self,
        registry: str,
        harness: Any,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def refuse(entry: object, deadline: object) -> OwnershipSnapshot:
            raise OwnershipError("the recorded browser process is not running")

        monkeypatch.setattr(login_ownership, "verify_recorded_owner", refuse)
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "the recorded browser process is not running" in captured.err
        assert harness.opened_sessions == []

    def test_an_empty_registry_says_nothing_was_opened(
        self,
        tmp_path: Any,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = str(tmp_path / "empty-registry.json")
        monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", path)
        core_registry._save_registry({}, path)  # pyright: ignore[reportPrivateUsage]
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Launch one with: bt launch. Nothing was opened." in captured.err

    def test_a_dead_session_is_exit_1_with_a_fixed_sentence(
        self,
        registry: str,
        owned_instance: None,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        @contextlib.asynccontextmanager
        async def dead_session(
            port: int, target_spec: str | None, target_by: str | None
        ) -> AsyncGenerator[tuple[FakeCDP, str]]:
            raise ConnectionError("SENTINEL-dead")
            yield None  # unreachable: the trap fails before it hands over

        monkeypatch.setattr(open_link, "one_shot_page_session", dead_session)
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "could not connect to the browser" in captured.err
        assert "SENTINEL" not in captured.out + captured.err
        assert "Traceback" not in captured.err


class TestNoLeaks:
    """The canary appears nowhere, whatever the outcome."""

    @pytest.mark.parametrize(
        "scenario",
        [
            "opened",
            "unconfirmed-error-text",
            "unconfirmed-transport",
            "unconfirmed-timeout",
            "unknown-instance",
            "ownership-refused",
            "wrong-origin",
            "not-a-pipe",
        ],
    )
    def test_the_canary_appears_nowhere(
        self,
        harness: Any,
        tmp_path: Any,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        scenario: str,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        kwargs: dict[str, Any] = {"origin": ORIGIN}
        hold_open = False
        payload = LINK_BYTES
        if scenario == "unconfirmed-error-text":
            harness.fake.navigate_reply = {"errorText": "net::ERR_ABORTED"}
        elif scenario == "unconfirmed-transport":
            harness.fake.navigate_reply = CDPError(-32000, "SENTINEL-transport")
        elif scenario == "unconfirmed-timeout":
            harness.fake.navigate_seconds = 1.0
            kwargs["timeout_ms"] = 250
        elif scenario == "unknown-instance":
            kwargs["instance"] = "ghost"
        elif scenario == "ownership-refused":
            def refuse(entry: object, deadline: object) -> OwnershipSnapshot:
                raise OwnershipError("the recorded browser process is not running")

            monkeypatch.setattr(login_ownership, "verify_recorded_owner", refuse)
        elif scenario == "wrong-origin":
            kwargs["origin"] = "https://other.example"
        elif scenario == "not-a-pipe":
            pass  # the descriptor will be a regular file, opened below

        pieces: list[str] = []
        if scenario == "not-a-pipe":
            plain = tmp_path / "plain.txt"
            plain.write_text("nothing here")
            fd = os.open(plain, os.O_RDONLY)
        else:
            read_fd, write_fd = os.pipe()
            os.write(write_fd, payload)
            if not hold_open:
                os.close(write_fd)
            fd = read_fd
        try:
            try:
                document, _opened = harness.run(link_fd=fd, **kwargs)
                pieces.append(repr(document))
            except BaseException as exc:
                pieces += [str(exc), repr(exc), traceback.format_exc()]
                assert exc.__cause__ is None
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

        captured = capsys.readouterr()
        everything = captured.out + captured.err + caplog.text + "".join(pieces)
        assert CANARY not in everything

    def test_the_canary_never_rides_the_command_line(
        self, registry: str, harness: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with descriptor(LINK_BYTES) as fd:
            argv = ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            assert all(CANARY not in token for token in argv)
            assert cli.main(argv) == 0
        assert CANARY not in capsys.readouterr().out

    def test_the_value_type_hides_its_repr(self) -> None:
        held = Secret(CANARY.encode())
        assert repr(held) == "<redacted relay value>"
        assert CANARY not in repr(held)
