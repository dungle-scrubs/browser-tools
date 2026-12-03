"""Profile CLI rules: which profile a launch uses, ``profile list`` and ``profile delete``.

The profile root, name validation and holder lookup stay in
:mod:`browser_tools.lifecycle`, which ``launch`` needs; this module builds the
CLI's profile rules on top of them. ``lifecycle`` never imports this module.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Any

from . import lifecycle
from .usage import UsageError

if TYPE_CHECKING:
    from pathlib import Path

#: The Named Profile a visible Chrome launch uses when neither ``--profile``
#: nor ``--temp`` is given. A constant: no setting changes it.
MAIN_PROFILE = "main"


def resolve_launch_profile(
    *, engine: str, headless: bool, profile: str | None, temp: bool
) -> str | None:
    """The Named Profile a ``bt launch`` uses, or None for a throwaway session.

    The default lives here, at the CLI boundary, so ``lifecycle.launch`` keeps
    reading ``profile=None`` as a throwaway session for library callers.

    Args:
        engine: The launch engine, ``chrome`` or ``camoufox``.
        headless: Whether the launch is headless.
        profile: The ``--profile`` value, or None when it was not given.
        temp: Whether ``--temp`` was given.

    Returns:
        ``profile`` when given; None for ``--temp``, a headless launch or a
        Camoufox launch; otherwise :data:`MAIN_PROFILE`.

    Raises:
        UsageError: ``--temp`` and ``--profile`` were both given (exit 2).
    """
    if temp and profile is not None:
        raise UsageError(
            "--temp starts a throwaway session and --profile NAME a named one; "
            "pass one of them, not both."
        )
    if profile is not None:
        return profile
    if temp:
        return None
    if engine == "chrome" and not headless:
        return MAIN_PROFILE
    return None


def profile_list(registry_path: str | None = None) -> list[dict[str, Any]]:
    """Report every named profile in the resolved root.

    Reads the root through :func:`lifecycle.profiles_root`, never a constant, so a
    changed ``BROWSER_TOOLS_PROFILES_DIR`` is honoured with no code change and
    the root move in #81 needs none here either.

    Needs no running instance. A root that does not exist, or holds nothing, is
    an empty list rather than a failure: no profiles is a true answer.

    Returns:
        One entry per profile, sorted by name, each with ``name``, ``path``,
        and ``held_by`` -- the live instance holding it, or None when it is
        free. A profile is held by at most one live instance.
    """
    root = lifecycle.profiles_root()
    legacy = lifecycle.legacy_profiles_root()
    profiles: list[dict[str, Any]] = []
    seen: set[str] = set()

    # A profile is a real directory the tool created under the root. A symlink
    # is not one, and listing it would name something `profile delete` then
    # refuses for leaving the root -- one rule, two verbs. The name pattern
    # excludes the root's own `.locks`, because a profile name cannot begin
    # with a dot.
    for is_legacy, source in ((False, root), (True, legacy)):
        if is_legacy and source.resolve() == root.resolve():
            continue
        children = lifecycle._migratable_profiles(source)  # pyright: ignore[reportPrivateUsage]
        for child in children:
            if child.name in seen:
                continue
            seen.add(child.name)
            profiles.append(
                {
                    "name": child.name,
                    "path": str(child),
                    "held_by": lifecycle.find_profile_holder(
                        child.name, registry_path=registry_path
                    ),
                    "legacy": is_legacy,
                }
            )
    profiles.sort(key=lambda entry: entry["name"])
    return profiles


def profile_delete(name: str, registry_path: str | None = None) -> dict[str, Any]:
    """Remove one profile directory, or refuse and say why.

    Three checks, in this order, before anything is removed:

    1. The name is validated against :data:`lifecycle.PROFILE_NAME_PATTERN` (exit 2).
    2. The resolved path is required to sit directly inside the resolved root
       (exit 2). Containment is decided on the resolved path, not the string,
       so a symlink planted in the root cannot carry a delete outside it.
    3. A live holder refuses the delete (exit 1), naming the instance and
       saying to stop it first. Removing a running browser's user-data-dir out
       from under it loses the session it is still writing.

    Returns:
        ``{"deleted": name, "path": str}`` for the directory that was removed.

    Raises:
        ProfileNameError: The name or its resolved path is not usable (exit 2).
        LifecycleError: No such profile, or a live instance holds it (exit 1).
    """
    lifecycle.validate_profile_name(name)

    # The legacy root is searched too, so a profile that has not been migrated
    # yet can still be deleted by name (#81). Containment is checked against
    # whichever root holds it, never against the string.
    roots = [lifecycle.profiles_root()]
    if lifecycle.legacy_profiles_root().resolve() != lifecycle.profiles_root().resolve():
        roots.append(lifecycle.legacy_profiles_root())

    target: Path | None = None
    for candidate_root in roots:
        resolved_root = candidate_root.resolve()
        candidate = (candidate_root / name).resolve()
        if candidate.parent != resolved_root:
            raise lifecycle.ProfileNameError(
                f"'{name}' resolves to {candidate}, which is outside the "
                f"profile root {resolved_root}. Nothing was deleted. List the "
                "profiles that exist with: bt profile list"
            )
        if candidate.is_dir():
            target = candidate
            break

    if target is None:
        raise lifecycle.LifecycleError(
            f"No profile named '{name}' in {lifecycle.profiles_root()}. List what is "
            "there with: bt profile list"
        )

    holder = lifecycle.find_profile_holder(name, registry_path=registry_path)
    if holder is not None:
        raise lifecycle.LifecycleError(
            f"Profile '{name}' is held by live instance '{holder}'. Stop it first: bt stop {holder}"
        )

    shutil.rmtree(target)
    return {"deleted": name, "path": str(target)}
