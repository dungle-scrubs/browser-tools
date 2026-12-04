"""A profile's saved logins are guarded before Chrome opens it (#264, #265).

A newer Chrome major gets a backup of the cookie file first (#264); a launch
outside the macOS desktop session, where Chrome cannot reach the login
keychain, is refused for a profile that holds cookies (#265). The session type
is faked: every test starts in a desktop session unless it says otherwise.

Every Chrome here is fake: an application bundle whose ``Info.plist`` carries
the version, or a small script that prints one for ``--version``. Profiles are
directories under ``tmp_path``; no real Chrome and no real profile is touched.
"""

from __future__ import annotations

import plistlib
import sqlite3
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
#: The real session probe, kept before the autouse fixture fakes it.
REAL_SESSION_TYPE = cookie_backup._session_type  # pyright: ignore[reportPrivateUsage]


@pytest.fixture(autouse=True)
def _desktop_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test in a macOS desktop session, whatever runs the suite.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(cookie_backup, "_session_type", lambda: "Aqua")
    monkeypatch.delenv(cookie_backup.ALLOW_NO_KEYCHAIN_ENV_VAR, raising=False)


def over_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake the session an SSH login runs in.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(cookie_backup, "_session_type", lambda: "Background")


def cookie_db(path: Path, rows: int) -> bytes:
    """Write a Chrome-shaped cookie database with ``rows`` rows and return its bytes.

    Args:
        path: Where to build the database.
        rows: How many cookie rows it holds.
    """
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, encrypted_value BLOB)")
    connection.executemany(
        "INSERT INTO cookies VALUES (?, ?, ?)",
        [(".example.com", f"c{i}", b"\x00") for i in range(rows)],
    )
    connection.commit()
    connection.close()
    return path.read_bytes()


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


class TestKeychainSession:
    def test_a_profile_with_cookies_is_refused_outside_the_desktop_session(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        over_ssh(monkeypatch)
        binary = fake_bundle(tmp_path, NEW)
        rows = cookie_db(tmp_path / "db", 2)
        profile = fake_profile(tmp_path / "p", OLD, rows)

        with pytest.raises(cookie_backup.NoKeychainSessionError) as refused:
            cookie_backup.before_launch(profile, str(binary))

        message = str(refused.value)
        assert "Background" in message
        assert cookie_backup.ALLOW_NO_KEYCHAIN_ENV_VAR in message
        assert "desktop session" in message
        assert (profile / "Default" / "Cookies").read_bytes() == rows
        assert not (profile / f"Cookies-backup-{OLD}").exists()

    def test_the_override_opens_it_anyway(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        over_ssh(monkeypatch)
        monkeypatch.setenv(cookie_backup.ALLOW_NO_KEYCHAIN_ENV_VAR, "1")
        profile = fake_profile(tmp_path / "p", None, cookie_db(tmp_path / "db", 1))

        assert cookie_backup.before_launch(profile, None) is None

    @pytest.mark.parametrize("value", ["", "0", "yes", "true"])
    def test_only_1_is_an_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        over_ssh(monkeypatch)
        monkeypatch.setenv(cookie_backup.ALLOW_NO_KEYCHAIN_ENV_VAR, value)
        profile = fake_profile(tmp_path / "p", None, cookie_db(tmp_path / "db", 1))

        with pytest.raises(cookie_backup.NoKeychainSessionError):
            cookie_backup.before_launch(profile, None)

    @pytest.mark.parametrize("cookies", ["no file", "empty file", "no rows"])
    def test_a_profile_without_cookies_opens_with_a_warning(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        cookies: str,
    ) -> None:
        over_ssh(monkeypatch)
        content = {"no file": None, "empty file": b"", "no rows": cookie_db(tmp_path / "db", 0)}
        profile = fake_profile(tmp_path / "p", None, content[cookies])

        assert cookie_backup.before_launch(profile, None) is None

        err = capsys.readouterr().err
        assert "will not be saved" in err
        assert str(profile) in err

    def test_a_cookie_still_in_the_write_ahead_log_counts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Chrome killed before a checkpoint leaves its newest rows only in
        # Cookies-wal; Chrome reads them on the next load, so the guard must too.
        over_ssh(monkeypatch)
        profile = fake_profile(tmp_path / "p", None, None)
        source = tmp_path / "live" / "Cookies"
        source.parent.mkdir()
        connection = sqlite3.connect(source)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE cookies (host_key TEXT, name TEXT)")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("INSERT INTO cookies VALUES ('.example.com', 'only-in-wal')")
        connection.commit()
        for name in ("Cookies", "Cookies-wal"):
            (profile / "Default" / name).write_bytes((source.parent / name).read_bytes())
        connection.close()

        with pytest.raises(cookie_backup.NoKeychainSessionError):
            cookie_backup.before_launch(profile, None)

    def test_an_unreadable_cookie_file_counts_as_saved_logins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        over_ssh(monkeypatch)
        profile = fake_profile(tmp_path / "p", None, b"not a database")

        with pytest.raises(cookie_backup.NoKeychainSessionError):
            cookie_backup.before_launch(profile, None)

    @pytest.mark.parametrize("session", ["Aqua", None])
    def test_the_desktop_session_or_an_unknown_one_never_refuses(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        session: str | None,
    ) -> None:
        monkeypatch.setattr(cookie_backup, "_session_type", lambda: session)
        profile = fake_profile(tmp_path / "p", None, cookie_db(tmp_path / "db", 1))

        assert cookie_backup.before_launch(profile, None) is None
        assert capsys.readouterr().err == ""

    def test_other_platforms_are_never_checked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cookie_backup.sys, "platform", "linux")

        def never(*args: Any, **kwargs: Any) -> str:
            raise AssertionError("the session type was read off macOS")

        monkeypatch.setattr(cookie_backup, "_session_type", never)
        profile = fake_profile(tmp_path / "p", None, cookie_db(tmp_path / "db", 1))

        assert cookie_backup.before_launch(profile, None) is None

    def test_the_session_type_comes_from_launchctl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[list[str]] = []

        class Done:
            returncode = 0
            stdout = "Background\n"

        def fake_run(argv: list[str], **kwargs: Any) -> Done:
            calls.append(argv)
            return Done()

        monkeypatch.setattr(cookie_backup.subprocess, "run", fake_run)

        assert REAL_SESSION_TYPE() == "Background"
        assert calls == [["/bin/launchctl", "managername"]]

    def test_a_missing_launchctl_is_an_unknown_session(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def missing(*args: Any, **kwargs: Any) -> None:
            raise FileNotFoundError("/bin/launchctl")

        monkeypatch.setattr(cookie_backup.subprocess, "run", missing)

        assert REAL_SESSION_TYPE() is None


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
            monkeypatch.setattr(lifecycle.core_launcher, "find_chrome_binary", lambda: str(binary))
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

    def test_a_refusal_exits_1_before_chrome_starts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        profiles_root: Path,
        registry_path: str,
    ) -> None:
        over_ssh(monkeypatch)
        monkeypatch.setenv(lifecycle.CHROME_BINARY_ENV_VAR, str(fake_bundle(tmp_path, NEW)))
        monkeypatch.setenv(lifecycle.LEGACY_PROFILES_ENV_VAR, str(tmp_path / "legacy"))
        rows = cookie_db(tmp_path / "db", 3)
        profile = fake_profile(profiles_root / "work", NEW, rows)

        async def chrome_must_not_start(**kwargs: Any) -> object:
            raise AssertionError("Chrome started after the keychain refusal")

        monkeypatch.setattr(lifecycle.core_launcher, "launch_browser", chrome_must_not_start)

        with pytest.raises(lifecycle.LifecycleError) as refused:
            lifecycle.launch(profile="work", headless=True, registry_path=registry_path)

        assert cookie_backup.ALLOW_NO_KEYCHAIN_ENV_VAR in str(refused.value)
        assert (profile / "Default" / "Cookies").read_bytes() == rows
        assert lifecycle.read_instances(registry_path) == []
