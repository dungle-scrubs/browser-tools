"""OmniWM workspace placement for visible launches.

OmniWM names each workspace by a raw name (``34``) and a display name (``X``)
and each window by an opaque id (``ow_...``) and a numeric window id. These
tests run placement against :class:`omniwm_fake.FakeOmniWM`, whose names all
differ, so sending or comparing the wrong one fails.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from idle_fixtures import browser_double as browser_double
from idle_fixtures import live as live
from idle_fixtures import registry as registry
from omniwm_fake import FakeOmniWM

from browser_tools import cli, user_settings, workspace
from browser_tools.usage import UsageError

if TYPE_CHECKING:
    from idle_fixtures import Launches

#: The pid ``browser_double`` registers for every launch.
DOUBLE_PID = 2000000000


@pytest.fixture
def wm(monkeypatch: pytest.MonkeyPatch) -> FakeOmniWM:
    """Install a fake ``omniwmctl`` on the path.

    Args:
        monkeypatch: Replaces the executable lookup and the call.

    Returns:
        The fake, which records every call.
    """
    fake = FakeOmniWM()
    monkeypatch.setattr(workspace.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(workspace, "_call", fake)
    return fake


@pytest.mark.parametrize(("name", "raw"), [("X", "34"), ("34", "34"), ("0", "10"), ("1", "1")])
def test_a_request_resolves_by_display_or_raw_name(wm: FakeOmniWM, name: str, raw: str) -> None:
    """Either name of a workspace resolves to its raw name.

    Args:
        wm: The fake window manager.
        name: The requested name.
        raw: The raw name it must resolve to.
    """
    destination = workspace.destination(name, headless=False)
    assert destination is not None
    assert (destination.name, destination.raw_name) == (name, raw)


def test_an_unknown_name_is_a_usage_error(wm: FakeOmniWM) -> None:
    """A name no workspace has is refused before anything starts.

    Args:
        wm: The fake window manager.
    """
    with pytest.raises(UsageError, match="no workspace named 'Q'"):
        workspace.destination("Q", headless=False)


def test_a_name_two_workspaces_answer_to_is_ambiguous(wm: FakeOmniWM) -> None:
    """A display name equal to another workspace's raw name is refused.

    Args:
        wm: The fake window manager.
    """
    wm.workspaces["35"] = "34"
    with pytest.raises(UsageError, match="ambiguous"):
        workspace.destination("34", headless=False)


def test_missing_omniwmctl_is_a_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without ``omniwmctl`` a workspace request is refused, naming OmniWM.

    Args:
        monkeypatch: Hides the executable.
    """
    monkeypatch.setattr(workspace.shutil, "which", lambda name: None)
    with pytest.raises(UsageError, match="OmniWM"):
        workspace.destination("X", headless=False)


@pytest.mark.parametrize("name", ["", " ", "-x"])
def test_a_malformed_request_is_a_usage_error(wm: FakeOmniWM, name: str) -> None:
    """An empty or option-like name is refused without asking OmniWM.

    Args:
        wm: The fake window manager.
        name: The malformed name.
    """
    with pytest.raises(UsageError):
        workspace.destination(name, headless=False)
    assert wm.calls == []


def test_a_headless_request_is_a_usage_error(wm: FakeOmniWM) -> None:
    """A headless launch has no window to place.

    Args:
        wm: The fake window manager.
    """
    with pytest.raises(UsageError):
        workspace.destination("X", headless=True)
    assert wm.calls == []


def test_no_request_asks_nothing(wm: FakeOmniWM) -> None:
    """Without a workspace there is no destination and no OmniWM call.

    Args:
        wm: The fake window manager.
    """
    assert workspace.destination(None, headless=False) is None
    assert wm.calls == []


def test_an_unanswered_query_is_a_workspace_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """An OmniWM that fails its query is an operational failure.

    Args:
        monkeypatch: Replaces the call with a failing one.
    """

    def refuse(executable: str, *args: str) -> str:
        raise subprocess.CalledProcessError(1, [executable, *args])

    monkeypatch.setattr(workspace.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(workspace, "_call", refuse)
    with pytest.raises(workspace.WorkspaceError, match="Could not list OmniWM workspaces"):
        workspace.destination("X", headless=False)


@pytest.mark.parametrize(
    "reply",
    [
        {"kind": "query", "ok": False, "code": "invalid_arguments"},
        {"kind": "query", "ok": True, "result": {"payload": {}}},
        [],
    ],
)
def test_an_unreadable_reply_is_a_value_error(reply: Any) -> None:
    """A failed or malformed reply is never read as an empty listing.

    Args:
        reply: The reply document.
    """
    with pytest.raises(ValueError, match="OmniWM query"):
        workspace._rows(json.dumps(reply), "windows")  # pyright: ignore[reportPrivateUsage]


def test_windows_maps_opaque_ids_to_raw_names_for_one_process(wm: FakeOmniWM) -> None:
    """The listing keeps one process's windows, keyed by opaque id.

    Args:
        wm: The fake window manager.
    """
    mine = wm.add(7, "34")
    wm.add(8, "34")
    destination = workspace.Destination("/fake/omniwmctl", "X", "34")
    assert destination.windows(7) == {mine: "34"}
    fields = wm.calls[-1][wm.calls[-1].index("--fields") + 1]
    assert fields == "id,pid,workspace"


def test_place_moves_the_new_window_by_opaque_id_to_the_raw_name(wm: FakeOmniWM) -> None:
    """A new window moves to the raw name and the requested name is reported.

    Args:
        wm: The fake window manager.
    """
    old = wm.add(7, "1")
    new = wm.add(7, "1")
    document: dict[str, Any] = {"pid": 7}
    workspace.Destination("/fake/omniwmctl", "X", "34").place(document, {old})
    assert document == {"pid": 7, "workspace": "X"}
    assert wm.moves == [(new, "34")]
    assert wm.raw_of(old) == "1"


def test_place_refuses_to_guess_between_new_windows(wm: FakeOmniWM) -> None:
    """Two new windows leave every window where it is.

    Args:
        wm: The fake window manager.
    """
    wm.add(7, "1")
    wm.add(7, "1")
    document: dict[str, Any] = {"pid": 7}
    workspace.Destination("/fake/omniwmctl", "X", "34").place(document, set())
    assert document["workspace_error"] == "Multiple new windows. No window moved."
    assert wm.moves == []


def test_place_reports_a_move_that_did_not_take(
    wm: FakeOmniWM, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move OmniWM accepted but did not apply is reported, not assumed.

    Args:
        wm: The fake window manager.
        monkeypatch: Replaces the call with one that ignores moves.
    """
    wm.add(7, "1")

    def ignore_moves(executable: str, *args: str) -> str:
        if args[:2] == ("window", "move-to-workspace"):
            return ""
        return wm(executable, *args)

    monkeypatch.setattr(workspace, "_call", ignore_moves)
    document: dict[str, Any] = {"pid": 7}
    workspace.Destination("/fake/omniwmctl", "X", "34").place(document, set())
    assert document["workspace_error"] == "Could not verify placement on X"
    assert "workspace" not in document


def launch(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any], str]:
    """Run ``bt launch`` and read what it printed.

    Args:
        capsys: Reads stdout and stderr.
        *argv: The arguments after ``launch``.

    Returns:
        The exit code, the launch document (empty when none was printed) and stderr.
    """
    capsys.readouterr()
    code = cli.main(["launch", *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else {}), captured.err


def test_a_fresh_launch_lands_on_the_display_name(
    registry: str,
    browser_double: Launches,
    live: None,
    wm: FakeOmniWM,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``bt launch --workspace X`` moves the new window to raw workspace 34.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Makes every instance live.
        wm: The fake window manager.
        capsys: Captures the launch document.
    """
    window = wm.add(DOUBLE_PID, "1")
    code, document, err = launch(capsys, "--workspace", "X")
    assert code == cli.EXIT_OK, err
    assert document["workspace"] == "X"
    assert wm.moves == [(window, "34")]


def test_an_unknown_workspace_starts_no_browser(
    registry: str,
    browser_double: Launches,
    wm: FakeOmniWM,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unknown workspace is exit 2 before any browser starts.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        wm: The fake window manager.
        capsys: Captures stderr.
    """
    code, _, err = launch(capsys, "--workspace", "Q")
    assert code == cli.EXIT_USAGE, err
    assert "no workspace named 'Q'" in err
    assert browser_double == []


def test_an_unreachable_omniwm_fails_before_any_browser_starts(
    registry: str,
    browser_double: Launches,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An OmniWM that does not answer is exit 1, and no browser starts.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        monkeypatch: Replaces the call with a failing one.
        capsys: Captures stderr.
    """

    def refuse(executable: str, *args: str) -> str:
        raise subprocess.TimeoutExpired([executable, *args], 3)

    monkeypatch.setattr(workspace.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(workspace, "_call", refuse)
    code, _, err = launch(capsys, "--workspace", "X")
    assert code == cli.EXIT_OPERATIONAL, err
    assert "Could not list OmniWM workspaces" in err
    assert browser_double == []


def test_a_launch_without_a_workspace_never_calls_omniwm(
    registry: str,
    browser_double: Launches,
    live: None,
    wm: FakeOmniWM,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no setting and no flag, placement stays with the window manager.

    Args:
        registry: The registry.
        browser_double: Registers launches without a browser.
        live: Makes every instance live.
        wm: The fake window manager.
        monkeypatch: Clears the workspace setting.
        capsys: Captures the launch document.
    """
    monkeypatch.setattr(user_settings, "launch_workspace", lambda: None)
    code, document, err = launch(capsys)
    assert code == cli.EXIT_OK, err
    assert "workspace" not in document
    assert "workspace_error" not in document
    assert wm.calls == []
