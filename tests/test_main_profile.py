"""A visible Chrome launch uses the Main Profile; ``--temp`` opts out (#250).

``profiles.resolve_launch_profile`` decides which Named Profile a ``bt launch``
uses, and the CLI hands its answer to ``lifecycle.launch``, whose
``profile=None`` still means a throwaway session. The 1Password cases run the
real eligibility check behind the CLI, with the vendored launcher replaced.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

# The fixtures are re-exported under their own names (the explicit `x as x`
# alias is pyflakes' re-export form), so pytest resolves them from this module
# while lint stays clean. The autouse guards keep these tests off the real
# registration, codesign and Camoufox runner.
from onepassword_lifecycle_fixtures import _darwin as _darwin
from onepassword_lifecycle_fixtures import (
    _never_read_the_real_registration as _never_read_the_real_registration,
)
from onepassword_lifecycle_fixtures import _no_real_camoufox_runner as _no_real_camoufox_runner
from onepassword_lifecycle_fixtures import _no_real_codesign as _no_real_codesign
from onepassword_lifecycle_fixtures import fake_browser_launch as fake_browser_launch
from onepassword_lifecycle_fixtures import profiles_root as profiles_root
from onepassword_lifecycle_fixtures import registry_path as registry_path
from onepassword_lifecycle_fixtures import valid_installation as valid_installation

from browser_tools import cli, lifecycle, profiles
from browser_tools.usage import UsageError

if TYPE_CHECKING:
    from pathlib import Path


class TestResolveLaunchProfile:
    def test_a_visible_chrome_launch_uses_main(self) -> None:
        resolved = profiles.resolve_launch_profile(
            engine="chrome", headless=False, profile=None, temp=False
        )
        assert resolved == profiles.MAIN_PROFILE == "main"

    def test_a_headless_launch_stays_throwaway(self) -> None:
        resolved = profiles.resolve_launch_profile(
            engine="chrome", headless=True, profile=None, temp=False
        )
        assert resolved is None

    @pytest.mark.parametrize("headless", [False, True])
    def test_a_camoufox_launch_stays_throwaway(self, headless: bool) -> None:
        resolved = profiles.resolve_launch_profile(
            engine="camoufox", headless=headless, profile=None, temp=False
        )
        assert resolved is None

    @pytest.mark.parametrize("headless", [False, True])
    def test_temp_is_a_throwaway_session(self, headless: bool) -> None:
        resolved = profiles.resolve_launch_profile(
            engine="chrome", headless=headless, profile=None, temp=True
        )
        assert resolved is None

    @pytest.mark.parametrize(("engine", "headless"), [("chrome", False), ("chrome", True)])
    def test_an_explicit_profile_wins(self, engine: str, headless: bool) -> None:
        resolved = profiles.resolve_launch_profile(
            engine=engine, headless=headless, profile="work", temp=False
        )
        assert resolved == "work"

    def test_temp_with_a_profile_is_a_usage_error_naming_both_flags(self) -> None:
        with pytest.raises(UsageError) as raised:
            profiles.resolve_launch_profile(
                engine="chrome", headless=False, profile="work", temp=True
            )
        assert "--temp" in str(raised.value)
        assert "--profile" in str(raised.value)


class TestLaunchDispatch:
    @pytest.fixture
    def launched(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, registry_path: str
    ) -> list[dict[str, object]]:
        """Replace ``lifecycle.launch``; record each call's keyword arguments.

        Args:
            monkeypatch: Replaces the launch.
            tmp_path: Holds the fake instance's directory.
            registry_path: The isolated registry the CLI reads.

        Returns:
            One entry per launch, in order.
        """
        calls: list[dict[str, object]] = []

        def fake_launch(**kwargs: object) -> lifecycle.ExtendedInstance:
            calls.append(kwargs)
            profile = kwargs["profile"]
            return lifecycle.ExtendedInstance(
                name="work-01",
                port=9450,
                pid=4321,
                browser_version="Chrome/9",
                user_data_dir=str(tmp_path / "session"),
                launched=None,
                pid_start=None,
                engine=str(kwargs["engine"]),
                profile=profile if isinstance(profile, str) else None,
            )

        monkeypatch.setattr(lifecycle, "launch", fake_launch)
        monkeypatch.setenv(lifecycle.REGISTRY_ENV_VAR, registry_path)
        return calls

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            (["launch"], "main"),
            (["launch", "--headless"], None),
            (["launch", "--temp"], None),
            (["launch", "--headless", "--temp"], None),
            (["launch", "--profile", "work"], "work"),
            (["launch", "--engine", "camoufox"], None),
        ],
    )
    def test_the_resolved_profile_reaches_the_launch(
        self,
        launched: list[dict[str, object]],
        capsys: pytest.CaptureFixture[str],
        argv: list[str],
        expected: str | None,
    ) -> None:
        assert cli.main(argv) == cli.EXIT_OK
        assert [call["profile"] for call in launched] == [expected]
        assert json.loads(capsys.readouterr().out)["profile"] == expected

    def test_temp_with_a_profile_exits_2_before_any_launch(
        self, launched: list[dict[str, object]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["launch", "--temp", "--profile", "x"]) == cli.EXIT_USAGE
        error = capsys.readouterr().err
        assert "--temp" in error and "--profile" in error
        assert launched == []


class TestOnePasswordOnMain:
    def test_a_visible_launch_provisions_main(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        registry_path: str,
        profiles_root: Path,
        valid_installation: Path,
        fake_browser_launch: dict[str, object],
    ) -> None:
        monkeypatch.setenv(lifecycle.REGISTRY_ENV_VAR, registry_path)

        assert cli.main(["launch", "--1password"]) == cli.EXIT_OK

        main = profiles_root / profiles.MAIN_PROFILE
        assert fake_browser_launch["user_data_dir"] == str(main)
        assert json.loads(capsys.readouterr().out)["profile"] == "main"
        manifest = main / "NativeMessagingHosts" / "com.1password.1password.json"
        assert json.loads(manifest.read_text())["path"] == str(valid_installation)

    def test_a_headless_launch_without_a_profile_is_still_a_usage_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        registry_path: str,
        profiles_root: Path,
        fake_browser_launch: dict[str, object],
    ) -> None:
        monkeypatch.setenv(lifecycle.REGISTRY_ENV_VAR, registry_path)

        assert cli.main(["launch", "--headless", "--1password"]) == cli.EXIT_USAGE

        assert "--1password provisions a named profile" in capsys.readouterr().err
        assert fake_browser_launch == {}
        assert list(profiles_root.glob("*")) == []
