"""On Linux, bt's idea of Chrome's default directory moves with Chrome's (#304).

Chromium's ``GetDefaultUserDataDirectory`` (``chrome/common/chrome_paths_linux.cc``)
takes ``CHROME_CONFIG_HOME``, then ``XDG_CONFIG_HOME``, then ``~/.config``, and
Chrome refuses remote debugging on that directory. bt used to compare against
``~/.config`` alone, so with either variable set the channel's directory was
read for a port file that Chrome never writes instead of being refused.
"""

from __future__ import annotations

import os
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


def _linux_with(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    """Select the Linux code path with only the given Chrome directory variables.

    Args:
        monkeypatch: Sets the platform and the variables.
        **env: The variables to set.
    """
    monkeypatch.setattr(chrome_discovery.sys, "platform", "linux")
    for name in ("CHROME_USER_DATA_DIR", "CHROME_CONFIG_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_an_empty_chrome_config_home_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chrome takes a set ``CHROME_CONFIG_HOME`` even when it is empty.

    Its default is then ``google-chrome`` relative to its working directory,
    so ``/xdg/google-chrome`` is an ordinary directory Chrome debugs on.

    Args:
        monkeypatch: Selects the Linux code path and sets the variables.
    """
    _linux_with(monkeypatch, CHROME_CONFIG_HOME="", XDG_CONFIG_HOME="/xdg")
    assert chrome_discovery.resolve_profile_directory("stable") == Path("google-chrome")
    chrome_discovery.refuse_default_directory(Path("/xdg/google-chrome"), "/xdg/google-chrome")


@pytest.mark.parametrize(
    "raw", [b"/bad\xff", "/non\ufdd0char".encode()], ids=["malformed", "nonchar"]
)
def test_a_chrome_config_home_chromium_rejects_is_ignored(
    monkeypatch: pytest.MonkeyPatch, raw: bytes
) -> None:
    """Chrome skips a ``CHROME_CONFIG_HOME`` its UTF-8 check rejects, for XDG.

    Args:
        monkeypatch: Selects the Linux code path and sets the variables.
        raw: The rejected value, as bytes.
    """
    _linux_with(monkeypatch, XDG_CONFIG_HOME="/xdg")
    monkeypatch.setitem(os.environb, b"CHROME_CONFIG_HOME", raw)
    assert chrome_discovery.resolve_profile_directory("stable") == Path("/xdg/google-chrome")


@pytest.mark.parametrize(
    ("override", "profile"),
    [(None, "stable"), ("cfg/google-chrome", "stable"), (None, "cfg/google-chrome"), (None, "ABS")],
)
def test_a_relative_default_is_never_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, override: str | None, profile: str
) -> None:
    """A relative default cannot be told apart from a chosen directory.

    With ``XDG_CONFIG_HOME=cfg`` Chrome's default is ``cfg/google-chrome``,
    compared as written. Chrome refuses it when it fell back to that default,
    but canonicalizes a ``--user-data-dir`` or ``CHROME_USER_DATA_DIR`` naming
    the same directory and debugs there. bt cannot see which, so it refuses
    neither spelling and lets the port file answer.

    Args:
        monkeypatch: Selects the Linux code path, the variables and the cwd.
        tmp_path: The working directory the relative default sits in.
        override: ``CHROME_USER_DATA_DIR``, if set.
        profile: What ``--chrome-profile`` names; ``ABS`` is the absolute path.
    """
    monkeypatch.chdir(tmp_path)
    env = {"XDG_CONFIG_HOME": "cfg"}
    if override is not None:
        env["CHROME_USER_DATA_DIR"] = override
    _linux_with(monkeypatch, **env)
    if profile == "ABS":
        profile = str(tmp_path / "cfg/google-chrome")
    directory = chrome_discovery.resolve_profile_directory(profile)
    chrome_discovery.refuse_default_directory(directory, profile)
