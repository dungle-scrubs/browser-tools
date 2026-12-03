"""A visible launch with no ``--profile`` opens the Main Profile, and keeps its logins (#250).

Drives the CLI entry point against a real browser, with the isolated registry
and profile root the suite gives every test. The first launch creates
``<root>/main``; a persistent cookie set there is read back after ``bt stop``
and a second visible launch.
"""

from __future__ import annotations

import json
import os

import pytest
from idle_fixtures import registry as registry
from live_cookies import persistent_cookie, saved_cookies, set_cookie

from browser_tools import cli, lifecycle, profiles

#: Backgrounding flags the browser-tools skill passes on every headed launch.
BACKGROUNDING = [
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
]

COOKIE = persistent_cookie("bt-main-profile", "main-profile.test")


def _launch(capsys: pytest.CaptureFixture[str], argv: list[str]) -> dict[str, object]:
    """Run ``bt launch`` through the CLI entry point and parse its document.

    Args:
        capsys: Reads the launch document from stdout.
        argv: The arguments after ``launch``.

    Returns:
        The launch document.
    """
    capsys.readouterr()
    assert cli.main(["launch", *argv, "--", *BACKGROUNDING, "about:blank"]) == cli.EXIT_OK
    return json.loads(capsys.readouterr().out)


@pytest.mark.live
def test_a_visible_launch_uses_main_and_keeps_its_cookie_across_a_stop(
    registry: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    main = lifecycle.profiles_root() / profiles.MAIN_PROFILE
    assert not main.exists()
    names: list[str] = []
    try:
        first = _launch(capsys, ["--name", "main-first"])
        names.append(str(first["name"]))
        assert first["profile"] == "main"
        assert main.is_dir()
        assert cli.main(["profile", "list"]) == cli.EXIT_OK
        listed = json.loads(capsys.readouterr().out)
        assert [entry["name"] for entry in listed] == ["main"]
        port = first["port"]
        assert isinstance(port, int)
        set_cookie(port, COOKIE)

        assert cli.main(["stop", str(first["name"])]) == cli.EXIT_OK
        names.remove(str(first["name"]))

        second = _launch(capsys, ["--name", "main-second"])
        names.append(str(second["name"]))
        assert second["profile"] == "main"
        port = second["port"]
        assert isinstance(port, int)
        assert saved_cookies(port, COOKIE["domain"]) == [(COOKIE["name"], COOKIE["value"])]
    finally:
        for name in names:
            if lifecycle.instance_is_registered(name, registry):
                lifecycle.stop(name, registry_path=registry)


@pytest.mark.live
@pytest.mark.parametrize("flags", [["--headless"], ["--temp"]], ids=["headless", "temp"])
def test_a_throwaway_session_directory_is_gone_after_stop(
    registry: str, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    """A headless launch without ``--profile``, and ``--temp``, leave nothing behind.

    Args:
        registry: The isolated registry.
        capsys: Captures the launch document.
        flags: The launch flags that make the session a throwaway.
    """
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip(
            "no Chrome outside an application bundle was found; run "
            "`python -m playwright install chromium`"
        )
    document = _launch(capsys, ["--name", "throwaway", *flags])
    name = str(document["name"])
    try:
        assert document["profile"] is None
        session = str(document["user_data_dir"])
        assert os.path.isdir(session)
        assert cli.main(["stop", name]) == cli.EXIT_OK
        assert not os.path.exists(session)
    finally:
        if lifecycle.instance_is_registered(name, registry):
            lifecycle.stop(name, registry_path=registry)
