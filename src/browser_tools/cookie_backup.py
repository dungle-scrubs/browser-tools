"""Guard a profile's saved logins before Chrome opens it (#264, #265).

Chrome deletes the cookies it cannot decrypt when it loads a profile, which
signs the profile out of every site. Two launches lead there.

A newer Chrome major can fail to decrypt the cookies an older one wrote.
Chrome records the version that last opened a user-data-dir in its
``Last Version`` file; before such a launch, the cookie file and its journal
are copied into a directory beside the profile, so the logins can be
recovered by hand.

On macOS, a Chrome started outside the user's desktop session, such as from an
SSH login, cannot reach the login keychain that holds the decryption key. A
launch from there into a profile with saved cookies is refused unless
``BROWSER_TOOLS_ALLOW_NO_KEYCHAIN=1`` is set; into a profile without any, it
goes on with a warning that its logins will not be saved.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

_VERSION = re.compile(r"\d+\.\d+\.\d+\.\d+")
_VERSION_TIMEOUT_SECONDS = 5

#: Set to ``1`` to open a profile with saved logins outside the desktop session.
ALLOW_NO_KEYCHAIN_ENV_VAR = "BROWSER_TOOLS_ALLOW_NO_KEYCHAIN"
#: The launchd session type of a logged-in macOS desktop session.
_DESKTOP_SESSION = "Aqua"


class NoKeychainSessionError(RuntimeError):
    """Chrome would open a profile's saved logins without the login keychain (#265)."""


def before_launch(user_data_dir: Path, binary: str | None) -> Path | None:
    """Refuse a launch without the keychain, then back up for a newer Chrome major.

    A failed copy is reported on stderr and the launch goes on.

    Args:
        user_data_dir: The named profile's user-data-dir.
        binary: The Chrome binary the launch will run, or None when none was
            found; the caller resolves auto-detection, because this module
            importing the vendored launcher would join its import cycle.

    Returns:
        The backup directory, new or left by an earlier launch with the same
        ``Last Version``, or None when no backup applies.

    Raises:
        NoKeychainSessionError: On macOS outside the desktop session, when the
            profile holds saved cookies and the override is not set.
    """
    refuse_without_keychain(user_data_dir)
    last_version = _profile_version(user_data_dir)
    if last_version is None:
        return None
    if binary is None:
        return None
    binary_version = _binary_version(Path(binary))
    if binary_version is None or _major(last_version) >= _major(binary_version):
        return None
    cookies = user_data_dir / "Default" / "Cookies"
    try:
        if cookies.stat().st_size == 0:
            return None
    except OSError:
        return None
    backup = user_data_dir / f"Cookies-backup-{last_version}"
    if backup.exists():
        return backup
    # The copy goes into a staging directory of its own, renamed into place
    # only when complete: an interrupted copy (an error, Ctrl-C) never leaves
    # a directory the next launch would take for a finished backup, and two
    # overlapping calls never write into each other's copy.
    staging: Path | None = None
    try:
        staging = Path(tempfile.mkdtemp(prefix=f".{backup.name}.partial-", dir=user_data_dir))
        shutil.copy2(cookies, staging / "Cookies")
        journal = cookies.with_name("Cookies-journal")
        if journal.exists():
            shutil.copy2(journal, staging / "Cookies-journal")
        staging.rename(backup)
    except BaseException as exc:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        if not isinstance(exc, OSError):
            raise
        if backup.is_dir():
            return backup  # an overlapping call finished first; keep its copy
        print(f"bt: could not back up the cookie file to {backup}: {exc}", file=sys.stderr)
        return None
    print(
        f"bt: profile last opened by Chrome {last_version}; Chrome {binary_version} "
        "may not read its saved logins and may delete them. "
        f"Cookie file backed up to {backup}",
        file=sys.stderr,
    )
    return backup


def refuse_without_keychain(user_data_dir: Path) -> None:
    """Stop a Chrome outside the desktop session from deleting saved logins (#265).

    Only macOS is checked, and only a session that ``launchctl`` reports as
    something other than the desktop's: when the session type cannot be read,
    the launch goes on.

    Args:
        user_data_dir: The named profile's user-data-dir.

    Raises:
        NoKeychainSessionError: When the profile holds saved cookies and
            ``BROWSER_TOOLS_ALLOW_NO_KEYCHAIN`` is not ``1``.
    """
    if sys.platform != "darwin":
        return
    session = _session_type()
    if session is None or session == _DESKTOP_SESSION:
        return
    if not _holds_cookies(user_data_dir / "Default" / "Cookies"):
        print(
            f"bt: this process runs outside the Mac's desktop session (launchd session "
            f"{session}), where Chrome cannot reach the login keychain; logins made in "
            f"this browser will not be saved to {user_data_dir}.",
            file=sys.stderr,
        )
        return
    if os.environ.get(ALLOW_NO_KEYCHAIN_ENV_VAR) == "1":
        return
    raise NoKeychainSessionError(
        f"the profile at {user_data_dir} holds saved logins, and this process runs "
        f"outside the Mac's desktop session (launchd session {session}, as in an SSH "
        "login), where Chrome cannot reach the login keychain to decrypt them; Chrome "
        "would delete them. Run bt from the Mac's own desktop session, or set "
        f"{ALLOW_NO_KEYCHAIN_ENV_VAR}=1 to open the profile anyway and lose them."
    )


def _session_type() -> str | None:
    """The launchd session type of this process, such as ``Aqua``, or None."""
    try:
        completed = subprocess.run(
            ["/bin/launchctl", "managername"],
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    name = completed.stdout.strip()
    return name if completed.returncode == 0 and name else None


def _holds_cookies(cookies: Path) -> bool:
    """Whether a Chrome cookie database has any row.

    A file that exists but cannot be read as one counts as holding cookies, so
    an unreadable profile is refused rather than opened.

    Args:
        cookies: The profile's ``Default/Cookies`` file.
    """
    try:
        if not cookies.is_file() or cookies.stat().st_size == 0:
            return False
        # Read-only, not immutable: an immutable open skips Cookies-wal, where
        # a Chrome killed before a checkpoint leaves its newest rows.
        connection = sqlite3.connect(f"{cookies.as_uri()}?mode=ro", uri=True)
        try:
            row = connection.execute("SELECT EXISTS (SELECT 1 FROM cookies)").fetchone()
        finally:
            connection.close()
    except (sqlite3.Error, OSError):
        return True
    return bool(row and row[0])


def _profile_version(user_data_dir: Path) -> str | None:
    """The version in the profile's ``Last Version`` file, or None.

    Args:
        user_data_dir: The profile's user-data-dir.
    """
    try:
        text = (user_data_dir / "Last Version").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if _VERSION.fullmatch(text) else None


def _binary_version(binary: Path) -> str | None:
    """The Chrome binary's four-part version, or None when it cannot be read.

    An application bundle's binary is never executed: its version comes from
    the bundle's ``Info.plist``. Any other binary is asked with ``--version``.

    Args:
        binary: The Chrome executable.
    """
    contents = binary.parent.parent
    if (
        binary.parent.name == "MacOS"
        and contents.name == "Contents"
        and contents.parent.suffix == ".app"
    ):
        try:
            with (contents / "Info.plist").open("rb") as handle:
                info = plistlib.load(handle)
        except (OSError, plistlib.InvalidFileException, ValueError):
            return None
        text = info.get("CFBundleShortVersionString") if isinstance(info, dict) else None
    else:
        try:
            completed = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                text=True,
                timeout=_VERSION_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        text = completed.stdout
    if not isinstance(text, str):
        return None
    found = _VERSION.search(text)
    return found.group(0) if found else None


def _major(version: str) -> int:
    """The major component of a four-part version string.

    Args:
        version: A version matched by ``_VERSION``.
    """
    return int(version.split(".", 1)[0])
