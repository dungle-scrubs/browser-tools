"""A headed launch keeps rendering while its window is covered (#282).

The CLI cases run through the entry point with the vendored launcher replaced
(``browser_double``), so each one reads the browser arguments the launcher was
handed and no browser starts.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from idle_fixtures import browser_double as browser_double
from idle_fixtures import registry as registry

from browser_tools import cli, lifecycle
from browser_tools.launch_window import BACKGROUND_RENDERING_FLAGS, launch_browser_args

if TYPE_CHECKING:
    from idle_fixtures import Launches

FLAGS = list(BACKGROUND_RENDERING_FLAGS)


def launch(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any], str]:
    capsys.readouterr()
    code = cli.main(["launch", *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else {}), captured.err


def test_the_flags_are_the_three_chrome_switches() -> None:
    assert FLAGS == [
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
    ]


def test_a_headed_launch_gets_the_flags_before_the_callers_arguments() -> None:
    result = launch_browser_args(
        ["--x=1", "https://example.test/"], headless=False, background_throttling=False
    )
    assert result == [*FLAGS, "--x=1", "https://example.test/"]


def test_a_flag_the_caller_already_gave_is_not_repeated() -> None:
    given = ["--disable-renderer-backgrounding", "--x=1"]
    result = launch_browser_args(given, headless=False, background_throttling=False)
    assert result == [
        "--disable-backgrounding-occluded-windows",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--x=1",
    ]


@pytest.mark.parametrize(
    ("headless", "background_throttling"),
    [(True, False), (False, True), (True, True)],
    ids=["headless", "background-throttling", "both"],
)
def test_a_headless_or_throttled_launch_keeps_the_callers_arguments(
    headless: bool, background_throttling: bool
) -> None:
    given = ["--x=1"]
    result = launch_browser_args(
        given, headless=headless, background_throttling=background_throttling
    )
    assert result == ["--x=1"]
    assert result is not given


def test_bt_launch_hands_the_launcher_the_flags(
    registry: str, browser_double: Launches, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = launch(capsys)
    assert code == cli.EXIT_OK, err
    assert browser_double[0]["headless"] is False
    assert browser_double[0]["extra_args"] == FLAGS


def test_bt_launch_keeps_the_callers_arguments_after_the_flags(
    registry: str, browser_double: Launches, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = launch(capsys, "--", "--x=1", "https://example.test/")
    assert code == cli.EXIT_OK, err
    assert browser_double[0]["extra_args"] == [*FLAGS, "--x=1", "https://example.test/"]


def test_background_throttling_starts_chrome_without_the_flags(
    registry: str, browser_double: Launches, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = launch(capsys, "--background-throttling")
    assert code == cli.EXIT_OK, err
    assert browser_double[0]["extra_args"] is None


def test_a_headless_launch_starts_chrome_without_the_flags(
    registry: str, browser_double: Launches, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = launch(capsys, "--headless", "--", "https://example.test/")
    assert code == cli.EXIT_OK, err
    assert browser_double[0]["headless"] is True
    assert browser_double[0]["extra_args"] == ["https://example.test/"]


@pytest.mark.parametrize(
    "claim",
    [
        *FLAGS,
        "Do not pass these flags after --; launch adds them.",
        "--background-throttling starts Chrome without them.",
        "A headless launch gets none.",
        "under --background-throttling Chrome marks a covered window hidden",
        "--no-window-border, --background-throttling and --engine camoufox refuse the reuse",
    ],
)
def test_the_manual_states_the_default_and_the_opt_out(claim: str) -> None:
    assert claim in " ".join(lifecycle.guide_text().split())
