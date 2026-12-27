"""``bt progress``: what it stores, what it refuses, and when a card is over.

The tabs come from a stand-in for Chrome's list, so no browser runs here.
``tests/test_progress_card_live.py`` draws the card in a real one.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from browser_tools import cli, progress, progress_store
from browser_tools.core.instance_status import PageTarget

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

TAB = "A1" * 16
OTHER_TAB = "B2" * 16


def _page(target_id: str, index: int) -> PageTarget:
    return PageTarget(target_id=target_id, short_id=target_id[:8], index=index, url="", title="")


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """One running instance, ``web-01``, with one open tab.

    Args:
        tmp_path: Holds the registry.
        monkeypatch: Stands in for the registry lookup and Chrome's tab list.

    Returns:
        The registry's path.
    """
    path = str(tmp_path / "registry.json")
    monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", path)
    monkeypatch.setattr(
        progress.registry, "lookup", lambda _name, _path: SimpleNamespace(port=1, alive=True)
    )
    _tabs(monkeypatch, TAB)
    return path


def _tabs(monkeypatch: pytest.MonkeyPatch, *ids: str) -> None:
    pages = [_page(target_id, index) for index, target_id in enumerate(ids, start=1)]
    monkeypatch.setattr(progress, "query_targets", lambda *, port: pages)


def _run(*argv: str) -> int:
    return cli.main(["progress", "web-01", *argv])


def _lines(path: str, tab: str = TAB) -> list[tuple[str, str]]:
    return [(s.state, s.text) for s in progress_store.read_cards("web-01", path)[tab].steps]


class TestSteps:
    def test_a_new_step_ends_the_one_before(self, registry: str, capsys: Any) -> None:
        assert _run("--step", "Waiting for the email", "--title", "Signing in to Claude") == 0
        assert json.loads(capsys.readouterr().out) == {
            "instance": "web-01", "target": TAB, "state": "running",
        }
        assert _run("--step", "Opening the link") == 0
        assert _lines(registry) == [
            ("done", "Waiting for the email"), ("running", "Opening the link"),
        ]
        assert progress_store.read_cards("web-01", registry)[TAB].title == "Signing in to Claude"

    def test_done_and_failed_end_the_running_step_their_own_way(self, registry: str) -> None:
        _run("--step", "Opening the link")
        _run("--done", "Signed in")
        assert _lines(registry) == [("done", "Opening the link"), ("done", "Signed in")]

        _run("--step", "Waiting for the email")
        _run("--failed", "No email came")
        assert _lines(registry) == [
            ("failed", "Waiting for the email"), ("failed", "No email came"),
        ]

    def test_reporting_the_running_step_again_does_not_repeat_it(self, registry: str) -> None:
        _run("--step", "Waiting for the email")
        _run("--step", "Waiting for the email")
        assert _lines(registry) == [("running", "Waiting for the email")]

    def test_the_card_keeps_only_the_latest_lines(self, registry: str) -> None:
        for letter in "abcdefgh":
            _run("--step", f"Step {letter}")
        assert [text for _, text in _lines(registry)] == [f"Step {x}" for x in "cdefgh"]

    def test_a_step_after_the_end_starts_a_new_card(self, registry: str) -> None:
        _run("--step", "One", "--title", "First")
        _run("--done", "Signed in")
        _run("--step", "Two")
        assert _lines(registry) == [("running", "Two")]
        card = progress_store.read_cards("web-01", registry)[TAB]
        assert card.title == progress.DEFAULT_TITLE

    def test_clear_removes_the_card_and_the_file(self, registry: str) -> None:
        _run("--step", "One")
        assert _run("--clear") == 0
        assert progress_store.read_cards("web-01", registry) == {}
        assert not progress_store.state_path("web-01", registry).exists()


class TestExpiry:
    @pytest.mark.parametrize(("flag", "state"), [("--step", "running"), ("--done", "done"),
                                                 ("--failed", "failed")])
    def test_a_card_ends_by_the_state_of_its_last_line(
        self, registry: str, monkeypatch: pytest.MonkeyPatch, flag: str, state: Any
    ) -> None:
        monkeypatch.setattr(progress.time, "time", lambda: 1000.0)
        _run(flag, "Something")
        end = 1000.0 + progress_store.LIFETIME_SECONDS[state]
        assert TAB in progress_store.read_cards("web-01", registry, now=end - 0.1)
        assert progress_store.read_cards("web-01", registry, now=end) == {}


class TestRefusals:
    @pytest.mark.parametrize(
        "text",
        [
            "https://claude.ai/magic", "claude.ai/magic-link#abc", "www.example.com", "code 123456",
            "code 123 456", "12-34-56", "123.456", "1a2b3c4", "//login.example?token=sample",
            "login.example?token=sample", "a\\b", "user@example.com", "x#y",
            "٤٥٦٧", "", "   ", "two\nlines", "x" * 61, "a\u202eb",
        ],
    )
    @pytest.mark.parametrize("flag", ["--step", "--title"])
    def test_a_link_a_code_or_a_bad_line_is_refused_without_repeating_it(
        self, registry: str, capsys: pytest.CaptureFixture[str], text: str, flag: str
    ) -> None:
        argv = ["--step", text] if flag == "--step" else ["--step", "Fine", "--title", text]
        assert _run(*argv) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert not text.strip() or text not in captured.err
        assert progress_store.read_cards("web-01", registry) == {}

    @pytest.mark.parametrize("text", ["Opening the link on claude.ai", "Try 2 of 10", "Wait 300 s"])
    def test_ordinary_text_is_accepted(self, registry: str, text: str) -> None:
        assert _run("--step", text) == 0

    def test_a_browser_that_is_not_running_is_refused(
        self, registry: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(
            progress.registry, "lookup", lambda _name, _path: SimpleNamespace(port=1, alive=False)
        )
        assert _run("--step", "One") == 1
        assert "not running" in capsys.readouterr().err

    def test_a_name_that_is_no_instance_is_not_repeated(
        self, registry: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.undo()
        monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", registry)
        assert cli.main(["progress", "123456", "--step", "One"]) == 1
        captured = capsys.readouterr()
        assert "123456" not in captured.out + captured.err

    def test_an_unknown_instance_is_an_ordinary_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", str(tmp_path / "registry.json"))
        assert _run("--step", "One") == 1
        assert "no such instance" in capsys.readouterr().err


class TestTabs:
    def test_several_tabs_need_a_target(
        self, registry: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _tabs(monkeypatch, TAB, OTHER_TAB)
        assert _run("--step", "One") == 1
        assert "--target" in capsys.readouterr().err
        assert _run("--step", "One", "--target", OTHER_TAB) == 0
        assert _run("--step", "Two", "--target", "1") == 0
        assert set(progress_store.read_cards("web-01", registry)) == {TAB, OTHER_TAB}

    def test_a_whole_id_of_digits_is_an_id(
        self, registry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        digits = "7" * 32
        _tabs(monkeypatch, TAB, digits)
        assert _run("--step", "One", "--target", digits) == 0
        assert set(progress_store.read_cards("web-01", registry)) == {digits}

    @pytest.mark.parametrize("ids", [(), (TAB,)])
    def test_no_such_tab(
        self, registry: str, monkeypatch: pytest.MonkeyPatch, ids: tuple[str, ...]
    ) -> None:
        _tabs(monkeypatch, *ids)
        assert _run("--step", "One", "--target", OTHER_TAB) == 1


class TestStoredFile:
    @pytest.mark.parametrize(
        "content",
        [
            "", "[]", "{", '{"T": 1}',
            '{"T": {"title": "x", "steps": [], "expires_at": 9e9}}',
            '{"T": {"title": "x", "steps": [["odd", "y"]], "expires_at": 9e9}}',
            '{"T": {"title": "x", "steps": [["done"]], "expires_at": 9e9}}',
            '{"T": {"title": "x", "steps": [["done", "y"]], "expires_at": Infinity}}',
            '{"T": {"title": "x", "steps": [["done", "y"]], "expires_at": NaN}}',
            '{"T": {"title": "x", "steps": [["done", "y"]], "expires_at": 1' + "0" * 400 + "}}",
            '{"T": {"title": "x", "steps": [["done", "y"]], "expires_at": 9e9}}',
        ],
    )
    def test_a_file_that_is_not_ours_shows_no_card(self, registry: str, content: str) -> None:
        path = progress_store.state_path("web-01", registry)
        path.parent.mkdir(parents=True)
        path.write_text(content)
        assert progress_store.read_cards("web-01", registry) == {}
        assert _run("--step", "One") == 0
        assert _lines(registry) == [("running", "One")]

    @pytest.mark.parametrize(("title", "text"), [("123456", "y"), ("x", "https://a.example/b")])
    def test_text_the_verb_refuses_is_refused_in_the_file_too(
        self, registry: str, title: str, text: str
    ) -> None:
        path = progress_store.state_path("web-01", registry)
        path.parent.mkdir(parents=True)
        row = {"title": title, "steps": [["running", text]], "expires_at": time.time() + 60}
        path.write_text(json.dumps({TAB: row}))
        assert progress_store.read_cards("web-01", registry) == {}

    def test_a_file_that_would_block_or_lead_elsewhere_is_not_read(
        self, registry: str, tmp_path: Path
    ) -> None:
        _run("--step", "One")
        path = progress_store.state_path("web-01", registry)
        elsewhere = tmp_path / "elsewhere.json"
        path.rename(elsewhere)
        path.symlink_to(elsewhere)
        assert progress_store.read_cards("web-01", registry) == {}
        path.unlink()
        os.mkfifo(path)
        assert progress_store.read_cards("web-01", registry) == {}
        path.unlink()
        path.write_text(" " * (progress_store.MAX_FILE_BYTES + 1))
        assert progress_store.read_cards("web-01", registry) == {}

    def test_a_folder_or_lock_that_leads_elsewhere_is_refused(
        self, registry: str, tmp_path: Path
    ) -> None:
        folder = progress_store.state_path("web-01", registry).parent
        kept = tmp_path / "kept"
        kept.write_text("mine")
        folder.mkdir()
        (folder / ".lock").symlink_to(kept)
        assert _run("--step", "One") == 1
        assert kept.read_text() == "mine"
        (folder / ".lock").unlink()
        folder.rmdir()
        other = tmp_path / "other"
        other.mkdir()
        folder.symlink_to(other)
        assert _run("--step", "One") == 1
        assert list(other.iterdir()) == []
        row = {"title": "x", "steps": [["running", "y"]], "expires_at": time.time() + 60}
        (other / "web-01.json").write_text(json.dumps({TAB: row}))
        assert progress_store.read_cards("web-01", registry) == {}

    def test_a_card_stored_while_another_report_waited_is_kept(
        self, registry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The wait for the file must not make the other card look too new.
        _tabs(monkeypatch, TAB, OTHER_TAB)
        clock = [1000.0]
        monkeypatch.setattr(progress.time, "time", lambda: clock[0])
        changing = progress.changing

        @contextlib.contextmanager
        def slow(path: Path) -> Generator[dict[str, dict[str, Any]]]:
            monkeypatch.setattr(progress, "changing", changing)
            clock[0] += 5
            assert _run("--step", "Other", "--target", OTHER_TAB) == 0
            with changing(path) as data:
                yield data

        monkeypatch.setattr(progress, "changing", slow)
        assert _run("--step", "One", "--target", TAB) == 0
        assert set(progress_store.read_cards("web-01", registry)) == {TAB, OTHER_TAB}

    def test_a_card_stored_just_before_the_file_is_read_is_shown(
        self, registry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(progress_store.time, "time", lambda: clock[0])
        load = progress_store._load  # pyright: ignore[reportPrivateUsage]

        def late(path: Path) -> dict[str, dict[str, Any]]:
            monkeypatch.setattr(progress_store, "_load", load)
            clock[0] += 1
            assert _run("--step", "One") == 0
            return load(path)

        monkeypatch.setattr(progress_store, "_load", late)
        assert set(progress_store.read_cards("web-01", registry)) == {TAB}

    def test_what_is_stored_can_be_read_back_however_many_tabs(self, registry: str) -> None:
        path = progress_store.state_path("web-01", registry)
        text = "\U0001f600" * progress_store.MAX_TEXT
        steps = [["running", text]] * progress_store.MAX_STEPS
        row = {"title": text, "steps": steps, "expires_at": time.time() + 60}
        with progress_store.changing(path) as data:
            data.update({f"{n:032X}": row for n in range(300)})
        assert len(progress_store.read_cards("web-01", registry)) == 300
        with pytest.raises(OSError, match="too many"), progress_store.changing(path) as data:
            data.update({f"{n:032X}": row for n in range(3000)})
        assert len(progress_store.read_cards("web-01", registry)) == 300
