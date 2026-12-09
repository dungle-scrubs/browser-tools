"""On Linux, bt's idea of Chrome's default directory moves with Chrome's (#304).

Chromium's ``GetDefaultUserDataDirectory`` (``chrome/common/chrome_paths_linux.cc``)
takes ``CHROME_CONFIG_HOME``, then ``XDG_CONFIG_HOME``, then ``~/.config``, and
Chrome refuses remote debugging on that directory. bt used to compare against
``~/.config`` alone, so with either variable set the channel's directory was
read for a port file that Chrome never writes instead of being refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from browser_tools import chrome_discovery
from browser_tools.endpoint import EndpointUsageError


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, Path.home() / ".config/google-chrome"),
        ({"XDG_CONFIG_HOME": "/xdg"}, Path("/xdg/google-chrome")),
        ({"CHROME_CONFIG_HOME": "/cch"}, Path("/cch/google-chrome")),
        ({"CHROME_CONFIG_HOME": "/cch", "XDG_CONFIG_HOME": "/xdg"}, Path("/cch/google-chrome")),
    ],
)
def test_the_stable_channel_is_refused_wherever_chrome_puts_its_default(
    env: dict[str, str], expected: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--chrome-profile stable`` is refused on the directory Chrome computes.

    Args:
        env: The config-home variables set for the case.
        expected: Chrome's default stable directory under them.
        monkeypatch: Selects the Linux code path and sets the variables.
    """
    monkeypatch.setattr(chrome_discovery.sys, "platform", "linux")
    for name in ("CHROME_USER_DATA_DIR", "CHROME_CONFIG_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    directory = chrome_discovery.resolve_profile_directory("stable")
    assert directory == expected
    with pytest.raises(EndpointUsageError, match="non-default data directory") as caught:
        chrome_discovery.refuse_default_directory(directory, "stable")
    assert f"({expected})" in str(caught.value)


def test_a_chosen_user_data_dir_is_not_chromes_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """``CHROME_USER_DATA_DIR`` names a directory Chrome was told to use.

    Chrome does not count it as its default, so it debugs there and bt reads it.

    Args:
        monkeypatch: Selects the Linux code path and sets the variable.
    """
    monkeypatch.setattr(chrome_discovery.sys, "platform", "linux")
    monkeypatch.setenv("CHROME_USER_DATA_DIR", "/chosen")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/xdg")
    directory = chrome_discovery.resolve_profile_directory("stable")
    assert directory == Path("/chosen")
    chrome_discovery.refuse_default_directory(directory, "stable")
