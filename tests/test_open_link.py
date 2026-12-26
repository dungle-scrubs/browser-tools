"""The ``bt open-link`` verb: grammar, private read, outcomes, and no leaks.

Everything here runs through ``cli.main`` or the module entry point with fakes
standing in for the browser session, so a test proves what a shell would see:
the exit code, the JSON on stdout, the fixed diagnostic on stderr, and the
absence of the link's canary token in every output channel and in every raised
exception, whatever the outcome.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import socket
import time
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
from open_link_fixtures import (
    CANARY,
    LINK,
    LINK_BYTES,
    ORIGIN,
    OWNER_PID,
    FakeCDP,
    descriptor,
)
from open_link_fixtures import harness as harness
from open_link_fixtures import owned_instance as owned_instance
from open_link_fixtures import registry as registry

from browser_tools import cli, open_link
from browser_tools.core.errors import CDPError
from browser_tools.open_link import OpenLinkError
from browser_tools.usage import UsageError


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

    @pytest.mark.parametrize("spelling", [["--chrome-profile="], ["--chrome-profile", ""]])
    def test_an_empty_chrome_profile_is_still_refused(
        self, registry: str, capsys: pytest.CaptureFixture[str], spelling: list[str]
    ) -> None:
        assert cli.main(
            ["open-link", "--link-fd", "5", "--origin", ORIGIN, *spelling]
        ) == 2
        assert "open-link does not take --chrome-profile" in capsys.readouterr().err

    def test_missing_origin_is_an_argparse_error(self, registry: str) -> None:
        with pytest.raises(SystemExit) as excinfo:
            cli.main(["open-link", "--link-fd", "5"])
        assert excinfo.value.code == 2

    def test_a_non_integer_fd_is_an_argparse_error(self, registry: str) -> None:
        with pytest.raises(SystemExit) as excinfo:
            cli.main(["open-link", "--link-fd", "abc", "--origin", ORIGIN])
        assert excinfo.value.code == 2

    @pytest.mark.parametrize("flag", ["--link-fd", "--timeout-ms"])
    def test_a_link_given_to_a_number_flag_is_not_echoed(
        self, registry: str, capsys: pytest.CaptureFixture[str], flag: str
    ) -> None:
        argv = ["open-link", "--link-fd", "5", "--origin", ORIGIN]
        if flag == "--link-fd":
            argv[2] = LINK
        else:
            argv += [flag, LINK]
        with pytest.raises(SystemExit) as excinfo:
            cli.main(argv)
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert f"open-link {flag} must be an integer" in captured.err
        assert LINK not in captured.err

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
            "https://[::1%25eth0]",
            "https://a..example",
            "https://a.-b.example",
            "https://a-.b.example",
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
        assert "open-link --timeout-ms" in capsys.readouterr().err

    @pytest.mark.parametrize("bad", ["https://link.example:\u00b2", "https://link.example:123456"])
    def test_a_port_that_is_not_ascii_digits_is_exit_2(self, bad: str) -> None:
        with pytest.raises(UsageError, match="--origin"):
            open_link.validate_origin(bad)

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
        with pytest.raises(OpenLinkError, match="not a pipe or a stream socket"):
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

    def test_a_packet_socket_is_refused(self, harness: Any) -> None:
        # One read of a packet socket drops what did not fit, so the size and
        # character checks would pass a link they never saw whole.
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        ours.send(LINK_BYTES)
        ours.close()
        with pytest.raises(OpenLinkError, match="not a pipe or a stream socket"):
            harness.run(link_fd=theirs.detach())
        assert harness.opened_sessions == []

    def test_a_descriptor_above_the_select_limit_is_read(self, harness: Any) -> None:
        # select refuses descriptors of 1024 and above; the read must not.
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < 1200:
            if hard != resource.RLIM_INFINITY and hard < 1200:
                pytest.skip("the descriptor limit cannot reach 1200")
            resource.setrlimit(resource.RLIMIT_NOFILE, (1200, hard))
        try:
            with descriptor(LINK_BYTES) as low:
                high = 1100
                os.dup2(low, high)
                document, opened = harness.run(link_fd=high)
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        assert opened is True and document["status"] == "opened"

    def test_a_very_long_timeout_still_reads_the_link(self, harness: Any) -> None:
        # poll cannot represent every wait a valid --timeout-ms allows.
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd, timeout_ms=10**13)
        assert opened is True and document["status"] == "opened"

    def test_a_descriptor_too_large_for_the_os_is_refused(self, harness: Any) -> None:
        with pytest.raises(OpenLinkError, match="Nothing was opened"):
            harness.run(link_fd=2**31)
        assert harness.opened_sessions == []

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
        started = time.monotonic()
        with (
            pytest.raises(OpenLinkError, match="did not arrive before the deadline"),
            descriptor(b"https://link.example/na", hold_open=True) as fd,
        ):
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

    @pytest.mark.parametrize(
        "ws_url",
        [
            "ws://localhost:9501/devtools/browser/invented",
            "ws://192.0.2.7:9500/devtools/browser/invented",
            "wss://localhost:9500/devtools/browser/invented",
            "ws://localhost:notaport/devtools/browser/invented",
        ],
    )
    def test_a_session_off_the_recorded_port_gets_no_link(
        self, harness: Any, ws_url: str
    ) -> None:
        harness.fake.ws_url = ws_url
        with pytest.raises(OpenLinkError) as excinfo, descriptor(LINK_BYTES) as fd:
            harness.run(link_fd=fd)
        assert "recorded local port. Nothing was opened." in str(excinfo.value)
        assert harness.fake.log == []

    def test_a_connection_already_closed_is_a_confirmed_failure(
        self, harness: Any
    ) -> None:
        harness.fake.connected = False
        with pytest.raises(OpenLinkError) as excinfo, descriptor(LINK_BYTES) as fd:
            harness.run(link_fd=fd)
        assert "closed before the link was sent. Nothing was opened." in str(
            excinfo.value
        )
        assert [method for method, _ in harness.fake.log] == [
            "SystemInfo.getProcessInfo"
        ]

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

    @pytest.mark.parametrize("reply", [{}, {"frameId": ""}, {"frameId": 7}, {"loaderId": "L9"}])
    def test_a_reply_that_names_no_frame_is_unconfirmed(
        self, harness: Any, reply: object
    ) -> None:
        # The transport turns a response with no result into {}.
        harness.fake.navigate_reply = reply
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd)
        assert document["status"] == "unconfirmed" and opened is False

    def test_a_budget_spent_before_the_send_is_a_confirmed_failure(
        self, harness: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The deadline runs out after the identity check and before the
        # navigation: nothing was sent, so the outcome is not unconfirmed.
        from browser_tools.login_contract import Deadline, DeadlineExpiredError

        real = Deadline.command_timeout
        calls = {"n": 0}

        def spent_on_the_second_draw(self: Deadline) -> float:
            calls["n"] += 1
            if calls["n"] >= 2:
                raise DeadlineExpiredError("spent")
            return real(self)

        monkeypatch.setattr(Deadline, "command_timeout", spent_on_the_second_draw)
        with pytest.raises(OpenLinkError, match="Nothing was opened"), descriptor(LINK_BYTES) as fd:
            harness.run(link_fd=fd)
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 0

    def test_a_session_close_that_fails_after_the_send_is_unconfirmed(
        self, harness: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        @contextlib.asynccontextmanager
        async def closes_badly(
            port: int, target_spec: str | None, target_by: str | None
        ) -> AsyncGenerator[tuple[FakeCDP, str]]:
            yield harness.fake, "S1"
            raise ConnectionError("SENTINEL-close")

        monkeypatch.setattr(open_link, "one_shot_page_session", closes_badly)
        with descriptor(LINK_BYTES) as fd:
            document, opened = harness.run(link_fd=fd)
        assert document["status"] == "unconfirmed" and opened is False
        assert harness.fake.log.count(("Page.navigate", {"url": LINK})) == 1

    def test_a_link_that_reaches_the_browser_counts_as_activity(
        self, harness: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        begun: list[str] = []
        monkeypatch.setattr(
            open_link.task_lease, "begin", lambda name, registry_path: begun.append(name)
        )
        with descriptor(LINK_BYTES) as fd:
            harness.run(link_fd=fd)
        assert begun == ["web-01"]

    def test_frame_logging_is_quiet_while_the_link_is_sent(self, harness: Any) -> None:
        # A DEBUG websockets logger would echo the navigate frame, link included.
        logger = logging.getLogger("websockets.client")
        logger.setLevel(logging.DEBUG)
        seen: list[int] = []
        send = harness.fake.send

        async def watching(method: str, *args: Any, **kwargs: Any) -> object:
            if method == "Page.navigate":
                seen.append(logger.getEffectiveLevel())
            return await send(method, *args, **kwargs)

        harness.fake.send = watching
        try:
            with descriptor(LINK_BYTES) as fd:
                harness.run(link_fd=fd)
        finally:
            logger.setLevel(logging.NOTSET)
        assert seen == [logging.WARNING]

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
