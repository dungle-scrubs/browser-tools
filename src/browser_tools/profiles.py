"""Profile CLI rules: which profile a launch uses, ``profile list`` and ``profile delete``.

The profile root, name validation and holder lookup stay in
:mod:`browser_tools.lifecycle`, which ``launch`` needs; this module builds the
CLI's profile rules on top of them. ``lifecycle`` never imports this module.
"""

from __future__ import annotations

import fnmatch
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import lifecycle, user_settings
from .usage import UsageError

if TYPE_CHECKING:
    import argparse

#: The Named Profile a visible Chrome launch uses when neither ``--profile``
#: nor ``--temp`` is given. A constant: no setting changes it.
MAIN_PROFILE = "main"


@dataclass(frozen=True)
class DirectoryRule:
    """The ``profiles_by_directory`` rule that chose a launch's profile."""

    #: The rule's pattern, as written in ``settings.json``.
    pattern: str
    #: The name of the directory the launch ran in, which the pattern matched.
    directory: str
    #: The Named Profile the rule maps to.
    profile: str

    def document(self) -> dict[str, str]:
        """The ``profile_rule`` object of the launch document."""
        return {"pattern": self.pattern, "directory": self.directory, "profile": self.profile}


def directory_rule(
    directory: str | None = None, settings: Path | None = None
) -> DirectoryRule | None:
    """The first ``profiles_by_directory`` rule that matches a directory name.

    Every rule is checked before any is applied, so a malformed rule is
    reported whichever directory the launch runs in.

    Args:
        directory: The directory name, or None for the current directory's.
        settings: The settings file, or None for the default.

    Returns:
        The first rule, in file order, whose pattern matches ``directory`` by
        ``fnmatch`` with case kept; None when none does.

    Raises:
        UsageError: A rule is malformed or maps to a name that is not a
            profile name (exit 2). The message gives the file and the entry.
    """
    path = settings or user_settings.settings_path()
    rules = user_settings.profile_rules(path)
    for pattern, profile in rules:
        try:
            lifecycle.validate_profile_name(profile)
        except lifecycle.ProfileNameError as exc:
            raise UsageError(
                f"{path}: {user_settings.PROFILES_BY_DIRECTORY_KEY} entry "
                f"\"{pattern}\": \"{profile}\" is not a profile name. {exc}"
            ) from exc
    name = Path.cwd().name if directory is None else directory
    for pattern, profile in rules:
        if fnmatch.fnmatchcase(name, pattern):
            return DirectoryRule(pattern=pattern, directory=name, profile=profile)
    return None


def launch_directory_rule(
    *, headless: bool, profile: str | None, temp: bool
) -> DirectoryRule | None:
    """The rule that chooses this launch's profile, when a rule may.

    A rule stands in for the Main Profile only: ``--profile`` and ``--temp``
    override it, and a headless launch stays a throwaway session.

    Args:
        headless: Whether the launch is headless.
        profile: The ``--profile`` value, or None when it was not given.
        temp: Whether ``--temp`` was given.

    Returns:
        The matching rule, or None.

    Raises:
        UsageError: See :func:`directory_rule` (exit 2).
    """
    if profile is not None or temp or headless:
        return None
    return directory_rule()


def resolve_launch_profile(
    *,
    headless: bool,
    profile: str | None,
    temp: bool,
    rule: DirectoryRule | None = None,
) -> str | None:
    """The Named Profile a ``bt launch`` uses, or None for a throwaway session.

    The default lives here, at the CLI boundary, so ``lifecycle.launch`` keeps
    reading ``profile=None`` as a throwaway session for library callers.

    Args:
        headless: Whether the launch is headless.
        profile: The ``--profile`` value, or None when it was not given.
        temp: Whether ``--temp`` was given.
        rule: What :func:`launch_directory_rule` answered for this launch.

    Returns:
        ``profile`` when given; None for ``--temp`` or a headless launch;
        otherwise the rule's profile, or :data:`MAIN_PROFILE` without a rule.

    Raises:
        UsageError: ``--temp`` and ``--profile`` were both given, or a profile
            root lies inside the core's session root (exit 2). Every launch
            checks the roots, ``--temp`` included, because its startup sweep
            would otherwise reach profiles kept there.
    """
    lifecycle.profiles_root()
    lifecycle.legacy_profiles_root()
    if temp and profile is not None:
        raise UsageError(
            "--temp starts a throwaway session and --profile NAME a named one; "
            "pass one of them, not both."
        )
    if profile is not None:
        return profile
    if temp:
        return None
    if headless:
        return None
    return MAIN_PROFILE if rule is None else rule.profile


def profile_list(registry_path: str | None = None) -> list[dict[str, Any]]:
    """Report every named profile in the resolved root.

    Reads the root through :func:`lifecycle.profiles_root`, never a constant, so a
    changed ``BROWSER_TOOLS_PROFILES_DIR`` is honoured with no code change and
    the root move in #81 needs none here either.

    Needs no running instance. A root that does not exist, or holds nothing, is
    an empty list rather than a failure: no profiles is a true answer.

    Args:
        registry_path: The registry to read holders from, or None for the
            default one.

    Returns:
        One entry per profile, sorted by name, each with ``name``, ``path``,
        and ``held_by`` -- the live instance holding it, or None when it is
        free. A profile is held by at most one live instance.
    """
    root = lifecycle.profiles_root()
    legacy = lifecycle.legacy_profiles_root()
    found: list[tuple[Path, bool]] = []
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
            found.append((child, is_legacy))
    holders = _profile_holders(seen, registry_path)
    profiles: list[dict[str, Any]] = [
        {
            "name": child.name,
            "path": str(child),
            "held_by": holders.get(child.name),
            "legacy": is_legacy,
        }
        for child, is_legacy in found
    ]
    profiles.sort(key=lambda entry: entry["name"])
    return profiles


def _profile_holders(names: set[str], registry_path: str | None) -> dict[str, str]:
    """Name the live holder of each profile in ``names``, reading the registry once.

    The answer for each profile is the one :func:`lifecycle.find_profile_holder`
    gives -- the first live instance in registry order bound to it -- but the
    registry is enumerated once for every profile rather than once per profile,
    and only instances bound to a listed profile are probed for liveness.

    Args:
        names: The profiles to find holders for.
        registry_path: The registry to read, or None for the default one.

    Returns:
        Each held profile's holder name; a free profile is absent.
    """
    holders: dict[str, str] = {}
    if not names:
        return holders
    for inst in lifecycle.read_instances(registry_path=registry_path):
        if (
            inst.profile in names
            and inst.profile not in holders
            and lifecycle.instance_is_live(inst)
        ):
            holders[inst.profile] = inst.name
    return holders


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


def dispatch(args: argparse.Namespace, registry_path: str | None) -> object:
    """Run ``profile list``, ``profile delete NAME`` or ``profile migrate``.

    Args:
        args: The parsed ``profile`` invocation.
        registry_path: The registry to read, or None for the default.

    Returns:
        The document the sub-action prints.

    Raises:
        UsageError: No sub-action was named (exit 2).
    """
    action = getattr(args, "profile_action", None)
    if action == "list":
        return profile_list(registry_path=registry_path)
    if action == "delete":
        return profile_delete(args.name, registry_path=registry_path)
    if action == "migrate":
        return lifecycle.migrate_profiles(
            back=args.back, dry_run=args.dry_run, registry_path=registry_path
        )
    raise UsageError("profile takes one sub-action: list, delete NAME, or migrate")
