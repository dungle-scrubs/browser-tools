"""Persistent user settings, kept across launches and read by live supervisors.

One JSON object in ``$XDG_CONFIG_HOME/browser-tools/settings.json``
(``~/.config/browser-tools/settings.json`` when ``XDG_CONFIG_HOME`` is unset).
A missing, unreadable, or malformed file means every setting has its default.

Settings:

- ``window_border`` (``"on"`` | ``"off"``, default ``"on"``) -- whether the
  window marker draws its border and corner badge inside the page. The border
  sits on top of the page's outer edge and the badge on its top-left corner,
  so a person who needs to see that UI turns it off. The supervisor of every
  running instance re-reads this setting every second and adds or removes the
  border on its open tabs to match, so a change applies to running browsers
  as well as later launches. The tab-title prefix is not affected: it lives in
  the tab strip and covers nothing.
- ``background_tabs`` (``true`` | ``false``, default ``false``) -- whether a
  one-shot session may turn on focus emulation for the page target it resolved
  when that target is a background tab. Off by default because it changes how
  Chrome schedules the page the person is reading; on, only the attached
  session is affected and detaching releases it.
- ``workspace`` (optional string) names an OmniWM workspace, by raw or
  display name, for visible launches.
- ``profiles_by_directory`` (object, default empty) -- maps a pattern on the
  name of the directory a launch runs in to a Named Profile, for example
  ``{"progression-*": "progression"}``. ``profiles`` reads it when a visible
  Chrome launch names no profile. A malformed entry is a usage error there,
  where the other settings fall back to their defaults: a rule that silently
  did not apply would open the wrong saved logins.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .usage import UsageError

BACKGROUND_TABS_KEY = "background_tabs"
PROFILES_BY_DIRECTORY_KEY = "profiles_by_directory"
WINDOW_BORDER_KEY = "window_border"
ON = "on"
OFF = "off"


def settings_path() -> Path:
    """The settings file path under the XDG config directory."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config_home) / "browser-tools" / "settings.json"


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def window_border_enabled(path: Path | None = None) -> bool:
    """Whether the in-page border and badge are on (default: on)."""
    return _load(path or settings_path()).get(WINDOW_BORDER_KEY) != OFF


def background_tabs_enabled(path: Path | None = None) -> bool:
    """Read the opt-in for background tabs.

    Args:
        path: Settings override for isolated callers.
    """
    return _load(path or settings_path()).get(BACKGROUND_TABS_KEY) is True


def set_window_border(enabled: bool, path: Path | None = None) -> Path:
    """Store the border setting, keeping any other settings. Returns the path.

    The write is atomic (temp file + rename) so a supervisor reading the file
    every second never sees a half-written object.
    """
    path = path or settings_path()
    data = _load(path)
    data[WINDOW_BORDER_KEY] = ON if enabled else OFF
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def profile_rules(path: Path | None = None) -> list[tuple[str, str]]:
    """The ``profiles_by_directory`` rules, in the order the file gives them.

    Args:
        path: The settings file, or None for :func:`settings_path`.

    Returns:
        ``(pattern, profile)`` pairs. Empty when the setting is absent.

    Raises:
        UsageError: The file is not a JSON object or repeats a key, the
            setting is not an object, or an entry is not a non-empty pattern
            mapped to a string (exit 2). The message gives the file and the
            entry.
    """
    path = path or settings_path()

    def no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # JSON's last-wins rule would hide a repeated rule, or a repeated
        # setting, behind its later copy, and move a repeated pattern out of
        # the order the file gives (the login policy refuses them too).
        seen: dict[str, Any] = {}
        for key, value in pairs:
            if key in seen:
                raise UsageError(f"{path}: the settings file repeats the key {json.dumps(key)}.")
            seen[key] = value
        return seen

    try:
        data = json.loads(path.read_text(), object_pairs_hook=no_duplicate_keys)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise UsageError(f"{path}: the settings file is not a JSON object: {exc}") from exc
    if not isinstance(data, dict):
        raise UsageError(f"{path}: the settings file is not a JSON object.")
    if PROFILES_BY_DIRECTORY_KEY not in data:
        return []
    rules = data[PROFILES_BY_DIRECTORY_KEY]  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(rules, dict):
        raise UsageError(
            f"{path}: {PROFILES_BY_DIRECTORY_KEY} must be an object that maps a "
            f"directory-name pattern to a profile name, not {json.dumps(rules)}."
        )
    found: list[tuple[str, str]] = []
    for pattern, profile in rules.items():  # pyright: ignore[reportUnknownVariableType]
        if not pattern or not isinstance(profile, str):
            raise UsageError(
                f"{path}: {PROFILES_BY_DIRECTORY_KEY} entry {json.dumps(pattern)}: "
                f"{json.dumps(profile)} must map a non-empty pattern to a profile name."
            )
        found.append((str(pattern), profile))  # pyright: ignore[reportUnknownArgumentType]
    return found


def launch_workspace() -> str | None:
    value = _load(settings_path()).get("workspace")
    return value if isinstance(value, str) and value else None
