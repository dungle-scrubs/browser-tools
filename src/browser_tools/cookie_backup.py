"""Back up a profile's cookie file before a newer Chrome major opens it (#264).

Chrome records the version that last opened a user-data-dir in its
``Last Version`` file. A newer Chrome major can fail to decrypt the cookies an
older one wrote and deletes them on load, which signs the profile out of every
site. Before such a launch, the cookie file and its journal are copied into a
directory beside the profile, so the logins can be recovered by hand.
"""

from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_VERSION = re.compile(r"\d+\.\d+\.\d+\.\d+")
_VERSION_TIMEOUT_SECONDS = 5


def before_launch(user_data_dir: Path, binary: str | None) -> Path | None:
    """Copy the profile's cookie file when a newer Chrome major is about to open it.

    Never raises: a failed copy is reported on stderr and the launch goes on.

    Args:
        user_data_dir: The named profile's user-data-dir.
        binary: The Chrome binary the launch will run, or None when none was
            found; the caller resolves auto-detection, because this module
            importing the vendored launcher would join its import cycle.

    Returns:
        The backup directory, new or left by an earlier launch with the same
        ``Last Version``, or None when no backup applies.
    """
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
