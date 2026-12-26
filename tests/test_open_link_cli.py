"""The ``bt open-link`` verb at the CLI boundary: exit codes, output and no leaks.

The fakes stand in for the browser session, so each test proves what a shell
would see.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import traceback
from typing import TYPE_CHECKING, Any

import pytest

from browser_tools import cli, login_ownership, open_link
from browser_tools.core import registry as core_registry
from browser_tools.core.errors import CDPError
from browser_tools.credential_relay import Secret
from browser_tools.login_ownership import OwnershipError, OwnershipSnapshot

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

from open_link_fixtures import (
    CANARY,
    LINK,
    LINK_BYTES,
    ORIGIN,
    OWNER_DIR,
    OWNER_PID,
    OWNER_START,
    FakeCDP,
    descriptor,
)
from open_link_fixtures import harness as harness
from open_link_fixtures import owned_instance as owned_instance
from open_link_fixtures import registry as registry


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

        from browser_tools import profile_reuse, task_lease

        touched: list[str] = []
        monkeypatch.setattr(login_ownership, "verify_recorded_owner", refuse)
        # Nothing of the browser is asked, and no activity is recorded, for
        # an instance that was not proven.
        monkeypatch.setattr(
            profile_reuse, "refuse_ambiguous_shared_page",
            lambda name, registry_path: touched.append("pages"),
        )
        monkeypatch.setattr(
            task_lease, "begin", lambda name, registry_path: touched.append("lease")
        )
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "the recorded browser process is not running" in captured.err
        assert harness.opened_sessions == []
        assert touched == []

    def test_a_budget_spent_proving_the_owner_asks_the_browser_nothing(
        self,
        registry: str,
        harness: Any,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import time

        from browser_tools import profile_reuse

        def slow(entry: object, deadline: object) -> OwnershipSnapshot:
            time.sleep(0.3)
            return OwnershipSnapshot(
                pid=OWNER_PID, pid_start=OWNER_START, user_data_dir=OWNER_DIR,
                port=9500,
            )

        touched: list[str] = []
        monkeypatch.setattr(login_ownership, "verify_recorded_owner", slow)
        monkeypatch.setattr(
            profile_reuse, "refuse_ambiguous_shared_page",
            lambda name, registry_path: touched.append("pages"),
        )
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN,
                 "--timeout-ms", "250"]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "within its deadline. Nothing was opened." in captured.err
        assert touched == []
        assert harness.opened_sessions == []

    def test_the_client_s_own_log_lines_are_not_emitted(
        self,
        registry: str,
        harness: Any,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        # The CDP client logs an unexpected receive failure with its text,
        # which can quote the browser. Nothing but fixed sentences is printed.
        harness.fake.client_log_line = f"browser said {CANARY}"
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 0
        captured = capsys.readouterr()
        assert CANARY not in captured.err
        assert CANARY not in captured.out
        # No handler at any level sees the record, stderr's or anyone's.
        assert CANARY not in caplog.text

    def test_a_session_close_that_fails_prints_no_browser_text(
        self,
        registry: str,
        harness: Any,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        @contextlib.asynccontextmanager
        async def closes_badly(
            port: int, target_spec: str | None, target_by: str | None
        ) -> AsyncGenerator[tuple[FakeCDP, str]]:
            yield harness.fake, "S1"
            raise ConnectionError(f"SENTINEL-close {LINK}")

        monkeypatch.setattr(open_link, "one_shot_page_session", closes_badly)
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out)["status"] == "unconfirmed"
        assert "SENTINEL" not in captured.out + captured.err
        assert CANARY not in captured.out + captured.err

    def test_an_unknown_instance_is_not_echoed(
        self, registry: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", f"nope-{CANARY}", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "no browser instance with that name is registered" in captured.err
        assert CANARY not in captured.err

    def test_a_shared_instance_with_several_tabs_prints_no_tab(
        self,
        registry: str,
        harness: Any,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The shared-page refusal lists every tab's URL and title, and an
        # earlier open-link can have left its link in one of them.
        from browser_tools import profile_reuse

        saved = core_registry._load_registry(registry)  # pyright: ignore[reportPrivateUsage]
        saved["web-01"][profile_reuse.SHARED_FIELD] = True
        core_registry._save_registry(saved, registry)  # pyright: ignore[reportPrivateUsage]
        tabs = [
            {"type": "page", "id": "AAAA1111", "url": LINK, "title": f"t {CANARY}"},
            {"type": "page", "id": "BBBB2222", "url": "about:blank", "title": ""},
        ]
        monkeypatch.setattr(profile_reuse, "fetch_devtools_json", lambda *a, **k: tabs)
        with descriptor(LINK_BYTES) as fd:
            assert cli.main(
                ["open-link", "--link-fd", str(fd), "--origin", ORIGIN]
            ) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "name one with --target. Nothing was opened." in captured.err
        assert CANARY not in captured.err
        assert harness.opened_sessions == []

    def test_a_shared_instance_with_one_tab_pins_that_tab(
        self, registry: str, harness: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from browser_tools import profile_reuse

        saved = core_registry._load_registry(registry)  # pyright: ignore[reportPrivateUsage]
        saved["web-01"][profile_reuse.SHARED_FIELD] = True
        core_registry._save_registry(saved, registry)  # pyright: ignore[reportPrivateUsage]
        # All digits: read as a tab index, this id would name no tab.
        tabs = [{"type": "page", "id": "40021", "url": "about:blank", "title": ""}]
        monkeypatch.setattr(profile_reuse, "fetch_devtools_json", lambda *a, **k: tabs)
        with descriptor(LINK_BYTES) as fd:
            _document, opened = harness.run(link_fd=fd)
        assert opened is True
        assert harness.opened_sessions == [(9500, "40021", "id")]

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
            plain.write_text(LINK)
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
