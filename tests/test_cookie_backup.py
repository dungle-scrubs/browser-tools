"""A profile's cookie file is backed up before a newer Chrome major opens it (#264).

Every Chrome here is fake: an application bundle whose ``Info.plist`` carries
the version, or a small script that prints one for ``--version``. Profiles are
directories under ``tmp_path``; no real Chrome and no real profile is touched.
"""

from __future__ import annotations

import plistlib
import time
from typing import TYPE_CHECKING, Any

import pytest

# The fixtures are re-exported under their own names (pyflakes' re-export
# form); the autouse guards keep the seam test off the real registration,
# codesign and Camoufox runner.
from onepassword_lifecycle_fixtures import _darwin as _darwin
from onepassword_lifecycle_fixtures import (
    _never_read_the_real_registration as _never_read_the_real_registration,
)
from onepassword_lifecycle_fixtures import _no_real_camoufox_runner as _no_real_camoufox_runner
from onepassword_lifecycle_fixtures import _no_real_codesign as _no_real_codesign
from onepassword_lifecycle_fixtures import profiles_root as profiles_root
from onepassword_lifecycle_fixtures import registry_path as registry_path

from browser_tools import cookie_backup, lifecycle
from browser_tools.core import registry as core_registry

if TYPE_CHECKING:
    from pathlib import Path

OLD = "157.0.8103.79"
NEW = "158.0.8127.89"


def fake_bundle(root: Path, version: str) -> Path:
    """Build a fake Chrome application bundle and return its inner binary.

    The binary exits non-zero if it is ever run, so a test that executed it
    instead of reading the plist would not read a version.

    Args:
        root: The directory to build the bundle in.
        version: The bundle's ``CFBundleShortVersionString``.
    """
    contents = root / "Fake Chrome.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleShortVersionString": version}, handle)
    binary = contents / "MacOS" / "Fake Chrome"
    binary.write_text("#!/bin/sh\nexit 1\n")
    binary.chmod(0o755)
    return binary


def fake_profile(
    root: Path, last_version: str | None, cookies: bytes | None, journal: bytes | None = None
) -> Path:
    """Build a profile directory and return it.

    Args:
        root: The profile's user-data-dir to create.
        last_version: The ``Last Version`` file's text, or None for no file.
        cookies: ``Default/Cookies`` bytes, or None for no file.
        journal: ``Default/Cookies-journal`` bytes, or None for no file.
    """
    (root / "Default").mkdir(parents=True)
    if last_version is not None:
        (root / "Last Version").write_text(last_version)
    if cookies is not None:
        (root / "Default" / "Cookies").write_bytes(cookies)
    if journal is not None:
        (root / "Default" / "Cookies-journal").write_bytes(journal)
    return root


class TestBeforeLaunch:
    def test_a_newer_major_backs_up_the_cookie_file_and_journal(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        binary = fake_bundle(tmp_path, NEW)
        profile = fake_profile(tmp_path / "p", OLD, b"cookie rows", b"journal rows")

        backup = cookie_backup.before_launch(profile, str(binary))

        assert backup == profile / f"Cookies-backup-{OLD}"
        assert backup is not None
        assert (backup / "Cookies").read_bytes() == b"cookie rows"
        assert (backup / "Cookies-journal").read_bytes() == b"journal rows"
        err = capsys.readouterr().err
        assert OLD in err
        assert NEW in err
        assert str(backup) in err

    def test_no_journal_is_copied_when_there_is_none(self, tmp_path: Path) -> None:
        binary = fake_bundle(tmp_path, NEW)
        profile = fake_profile(tmp_path / "p", OLD, b"cookie rows")

        backup = cookie_backup.before_launch(profile, str(binary))

        assert backup is not None
        assert sorted(p.name for p in backup.iterdir()) == ["Cookies"]

    @pytest.mark.parametrize(
        ("last_version", "cookies", "binary_version"),
        [
            pytest.param("158.0.1.1", b"rows", NEW, id="same-major"),
            pytest.param("159.0.1.1", b"rows", NEW, id="newer-profile-major"),
            pytest.param(None, b"rows", NEW, id="no-last-version"),
            pytest.param("not a version", b"rows", NEW, id="unparsable-last-version"),
            pytest.param(OLD, b"", NEW, id="empty-cookies"),
            pytest.param(OLD, None, NEW, id="no-cookies"),
            pytest.param(OLD, b"rows", "unknown", id="unknown-binary-version"),
        ],
    )
    def test_no_backup(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        last_version: str | None,
        cookies: bytes | None,
        binary_version: str,
    ) -> None:
        binary = fake_bundle(tmp_path, binary_version)
        profile = fake_profile(tmp_path / "p", last_version, cookies)

        assert cookie_backup.before_launch(profile, str(binary)) is None
        assert not list(profile.glob("Cookies-backup-*"))
        assert capsys.readouterr().err == ""

    def test_an_earlier_backup_is_never_overwritten(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        binary = fake_bundle(tmp_path, NEW)
        profile = fake_profile(tmp_path / "p", OLD, b"first rows")
        first = cookie_backup.before_launch(profile, str(binary))
        capsys.readouterr()
        (profile / "Default" / "Cookies").write_bytes(b"second rows")

        second = cookie_backup.before_launch(profile, str(binary))

        assert second == first
        assert first is not None
        assert (first / "Cookies").read_bytes() == b"first rows"

    def test_a_plain_binary_is_read_through_version(self, tmp_path: Path) -> None:
        script = tmp_path / "chromium"
        script.write_text("#!/bin/sh\necho 'Chromium 158.0.1.2'\n")
        script.chmod(0o755)
        profile = fake_profile(tmp_path / "p", OLD, b"rows")

        backup = cookie_backup.before_launch(profile, str(script))

        assert backup == profile / f"Cookies-backup-{OLD}"

    def test_no_binary_found_means_no_backup(self, tmp_path: Path) -> None:
        profile = fake_profile(tmp_path / "p", OLD, b"rows")

        assert cookie_backup.before_launch(profile, None) is None

    def test_a_failed_copy_is_reported_and_leaves_no_partial_backup(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        binary = fake_bundle(tmp_path, NEW)
        profile = fake_profile(tmp_path / "p", OLD, b"rows")

        def failing_copy(*args: Any, **kwargs: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(cookie_backup.shutil, "copy2", failing_copy)

        assert cookie_backup.before_launch(profile, str(binary)) is None
        assert not (profile / f"Cookies-backup-{OLD}").exists()
        assert "disk full" in capsys.readouterr().err

    def test_an_interrupted_copy_leaves_no_backup_and_the_next_launch_makes_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        binary = fake_bundle(tmp_path, NEW)
        profile = fake_profile(tmp_path / "p", OLD, b"rows", b"journal")
        real_copy = cookie_backup.shutil.copy2
        calls: list[str] = []

        def interrupted_on_the_journal(src: Any, dst: Any, **kwargs: Any) -> Any:
            calls.append(str(src))
            if str(src).endswith("Cookies-journal"):
                raise KeyboardInterrupt
            return real_copy(src, dst, **kwargs)

        monkeypatch.setattr(cookie_backup.shutil, "copy2", interrupted_on_the_journal)
        with pytest.raises(KeyboardInterrupt):
            cookie_backup.before_launch(profile, str(binary))
        assert not (profile / f"Cookies-backup-{OLD}").exists()

        monkeypatch.setattr(cookie_backup.shutil, "copy2", real_copy)
        backup = cookie_backup.before_launch(profile, str(binary))

        assert backup is not None
        assert backup == profile / f"Cookies-backup-{OLD}"
        assert (backup / "Cookies").read_bytes() == b"rows"
        assert (backup / "Cookies-journal").read_bytes() == b"journal"
        assert sorted(e.name for e in profile.glob(".Cookies-backup-*")) == []

    def test_overlapping_calls_never_publish_each_others_partial_copy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        binary = fake_bundle(tmp_path, NEW)
        profile = fake_profile(tmp_path / "p", OLD, b"rows", b"journal")
        real_copy = cookie_backup.shutil.copy2
        overlapped: list[Path | None] = []

        def second_call_runs_during_the_first(src: Any, dst: Any, **kwargs: Any) -> Any:
            if str(src).endswith("Cookies-journal") and not overlapped:
                monkeypatch.setattr(cookie_backup.shutil, "copy2", real_copy)
                overlapped.append(cookie_backup.before_launch(profile, str(binary)))
            return real_copy(src, dst, **kwargs)

        monkeypatch.setattr(cookie_backup.shutil, "copy2", second_call_runs_during_the_first)

        first = cookie_backup.before_launch(profile, str(binary))

        backup = profile / f"Cookies-backup-{OLD}"
        assert overlapped == [backup]
        assert first == backup
        assert (backup / "Cookies").read_bytes() == b"rows"
        assert (backup / "Cookies-journal").read_bytes() == b"journal"
        assert sorted(e.name for e in profile.glob(".Cookies-backup-*")) == []

    def test_a_version_probe_that_never_exits_is_cut_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        script = tmp_path / "chromium"
        script.write_text("#!/bin/sh\nsleep 30\n")
        script.chmod(0o755)
        profile = fake_profile(tmp_path / "p", OLD, b"rows")
        monkeypatch.setattr(cookie_backup, "_VERSION_TIMEOUT_SECONDS", 0.5)

        started = time.monotonic()
        backup = cookie_backup.before_launch(profile, str(script))

        assert backup is None
        assert time.monotonic() - started < 5


class TestLaunchSeam:
    @pytest.mark.parametrize("found_by", ["override", "auto-detection"])
    def test_a_named_profile_is_backed_up_before_chrome_starts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        profiles_root: Path,
        registry_path: str,
        found_by: str,
    ) -> None:
        binary = fake_bundle(tmp_path, NEW)
        if found_by == "override":
            monkeypatch.setenv(lifecycle.CHROME_BINARY_ENV_VAR, str(binary))
        else:
            # No override and no --channel: the launcher auto-detects, the
            # path a user's own launch takes.
            monkeypatch.delenv(lifecycle.CHROME_BINARY_ENV_VAR, raising=False)
            monkeypatch.setattr(
                lifecycle.core_launcher, "find_chrome_binary", lambda: str(binary)
            )
        monkeypatch.setenv(lifecycle.LEGACY_PROFILES_ENV_VAR, str(tmp_path / "legacy"))
        profile = fake_profile(profiles_root / "work", OLD, b"cookie rows")
        backup = profile / f"Cookies-backup-{OLD}"
        seen: dict[str, bool] = {}

        async def fake_launch_browser(**kwargs: Any) -> object:
            seen["backup_existed"] = (backup / "Cookies").is_file()
            info = core_registry.register(
                working_dir=str(kwargs.get("working_dir")),
                pid=4321,
                browser_version="Chrome/9",
                user_data_dir=str(kwargs.get("user_data_dir")),
                port_override=9450,
                registry_path=str(kwargs.get("registry_path")),
                pid_start="tok",
            )
            return core_registry.lookup(info.name, registry_path=str(kwargs.get("registry_path")))

        monkeypatch.setattr(lifecycle.core_launcher, "launch_browser", fake_launch_browser)

        lifecycle.launch(profile="work", headless=True, registry_path=registry_path)

        assert seen == {"backup_existed": True}, (
            "the cookie file was not backed up before Chrome started"
        )
