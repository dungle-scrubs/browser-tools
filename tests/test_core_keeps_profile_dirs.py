"""The core deletes only the session directories it created (#326).

Every launch runs the core's ``cleanup_sessions`` before it allocates a port,
and the core's ``cleanup`` used to ``rmtree`` whatever directory a dead entry
recorded. A named profile whose browser died without a clean exit, so that no
supervisor retired it, was therefore deleted by the next launch anywhere on the
machine, logins and all. ``lifecycle.cleanup`` deregistered such entries before
the core sweep, but the launch path had no such pre-pass, and the core's
``stop`` and ``deregister`` carried the same unguarded deletion.

The rule now sits in the core itself: a recorded directory is deleted only when
it resolves strictly inside ``SESSION_ROOT``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from browser_tools import keeper_restart, lifecycle, profiles
from browser_tools.core import launcher
from browser_tools.core import registry as core_registry
from browser_tools.usage import UsageError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: A port no test browser listens on, so a registered entry reads dead.
DEAD_PORT = 9399


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Point the session root at a temporary directory; return it and a profile root.

    Args:
        tmp_path: pytest's per-test directory.
        monkeypatch: pytest's attribute patcher.

    Returns:
        The session root and a profile root beside it.
    """
    sessions = tmp_path / "sessions"
    profiles = tmp_path / "profiles"
    sessions.mkdir()
    profiles.mkdir()
    monkeypatch.setattr(core_registry, "SESSION_ROOT", str(sessions))
    return sessions, profiles


def _register_dead(tmp_path: Path, user_data_dir: Path, name: str) -> tuple[str, str]:
    """Register a dead instance recording ``user_data_dir``.

    Args:
        tmp_path: pytest's per-test directory, which holds the registry.
        user_data_dir: The directory the entry records; created with a login.
        name: The working-directory name the instance is named after.

    Returns:
        The registry path and the registered instance name.
    """
    registry_path = str(tmp_path / "registry.json")
    user_data_dir.mkdir(parents=True, exist_ok=True)
    (user_data_dir / "Cookies").write_bytes(b"login-state")
    info = core_registry.register(
        working_dir=str(tmp_path / name),
        pid=424242,
        browser_version="Chrome/158.0.0.0",
        user_data_dir=str(user_data_dir),
        port_override=DEAD_PORT,
        registry_path=registry_path,
    )
    assert not core_registry.lookup(info.name, registry_path=registry_path).alive
    return registry_path, info.name


def _sweep_by_launch(registry_path: str, name: str) -> None:
    """Run the sweep every launch runs before it allocates a port.

    Args:
        registry_path: The registry to sweep.
        name: Unused; the sweep visits every entry.
    """
    del name
    launcher.cleanup_sessions(registry_path=registry_path)


def _core_cleanup(registry_path: str, name: str) -> None:
    """Run the core registry's own cleanup.

    Args:
        registry_path: The registry to sweep.
        name: Unused; cleanup visits every entry.
    """
    del name
    core_registry.cleanup(registry_path=registry_path)


def _core_stop(registry_path: str, name: str) -> None:
    """Stop the dead instance through the core registry.

    Args:
        registry_path: The registry holding the instance.
        name: The instance to stop.
    """
    core_registry.stop(name, registry_path=registry_path)


def _core_deregister(registry_path: str, name: str) -> None:
    """Deregister the instance through the core registry.

    Args:
        registry_path: The registry holding the instance.
        name: The instance to deregister.
    """
    core_registry.deregister(name, registry_path=registry_path)


REMOVALS: dict[str, Callable[[str, str], None]] = {
    "launch sweep": _sweep_by_launch,
    "core cleanup": _core_cleanup,
    "core stop": _core_stop,
    "core deregister": _core_deregister,
}


@pytest.mark.parametrize("removal", list(REMOVALS))
def test_a_dead_profile_keeps_its_directory(
    tmp_path: Path, roots: tuple[Path, Path], removal: str
) -> None:
    """A dead profile-bound entry is removed and its directory kept.

    Args:
        tmp_path: pytest's per-test directory.
        roots: The session root and profile root.
        removal: Which core path removes the entry.
    """
    _, profiles = roots
    profile_dir = profiles / "hiso"
    registry_path, name = _register_dead(tmp_path, profile_dir, "hiso-check")

    REMOVALS[removal](registry_path, name)

    assert name not in core_registry._load_registry(registry_path)  # pyright: ignore[reportPrivateUsage]
    assert (profile_dir / "Cookies").read_bytes() == b"login-state"


@pytest.mark.parametrize("removal", list(REMOVALS))
def test_a_dead_session_directory_is_still_deleted(
    tmp_path: Path, roots: tuple[Path, Path], removal: str
) -> None:
    """A throwaway session directory inside the session root is still reaped.

    Args:
        tmp_path: pytest's per-test directory.
        roots: The session root and profile root.
        removal: Which core path removes the entry.
    """
    sessions, _ = roots
    session_dir = sessions / "session-abc123"
    registry_path, name = _register_dead(tmp_path, session_dir, "throwaway")

    REMOVALS[removal](registry_path, name)

    assert not session_dir.exists()


def test_a_path_that_escapes_the_session_root_is_kept(
    tmp_path: Path, roots: tuple[Path, Path]
) -> None:
    """A recorded path that resolves outside the root is not a session directory.

    Args:
        tmp_path: pytest's per-test directory.
        roots: The session root and profile root.
    """
    sessions, profiles = roots
    profile_dir = profiles / "main"
    profile_dir.mkdir()
    link = sessions / "session-link"
    link.symlink_to(profile_dir)

    assert not core_registry.is_session_dir(str(sessions / ".." / "profiles" / "main"))
    assert not core_registry.is_session_dir(str(link))
    assert not core_registry.is_session_dir(str(sessions))
    assert not core_registry.is_session_dir("")
    assert not core_registry.is_session_dir(str(sessions / "profiles" / "main"))
    assert not core_registry.is_session_dir(str(sessions / "session-x" / "nested"))
    assert not core_registry.is_session_dir(str(sessions / "other"))
    assert core_registry.is_session_dir(str(sessions / "session-x"))
    assert os.path.isdir(profile_dir)


@pytest.mark.parametrize("inside", ["", "profiles", "session-profiles"])
def test_a_profile_root_inside_the_session_root_is_refused(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, inside: str
) -> None:
    """A profile root the session sweep could reach is a usage error.

    Args:
        roots: The session root and profile root.
        monkeypatch: pytest's environment patcher.
        inside: The profile root's path below the session root.
    """
    sessions, _ = roots
    monkeypatch.setenv(lifecycle.PROFILES_ENV_VAR, str(sessions / inside))

    with pytest.raises(UsageError):
        lifecycle.profiles_root()


def test_a_profile_root_beside_the_session_root_is_accepted(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A durable root outside the session root still resolves.

    Args:
        roots: The session root and profile root.
        monkeypatch: pytest's environment patcher.
    """
    _, profiles = roots
    monkeypatch.setenv(lifecycle.PROFILES_ENV_VAR, str(profiles))

    assert lifecycle.profiles_root() == profiles


def test_a_profile_root_inside_the_session_root_survives_a_launch(
    tmp_path: Path, roots: tuple[Path, Path]
) -> None:
    """A profile root pointed inside the session root keeps every profile.

    Args:
        tmp_path: pytest's per-test directory.
        roots: The session root and profile root.
    """
    sessions, _ = roots
    tracked = sessions / "profiles" / "main"
    untracked = sessions / "profiles" / "work"
    registry_path, _ = _register_dead(tmp_path, tracked, "inside-root")
    untracked.mkdir(parents=True)
    (untracked / "Cookies").write_bytes(b"login-state")

    launcher.cleanup_sessions(registry_path=registry_path)

    assert (tracked / "Cookies").read_bytes() == b"login-state"
    assert (untracked / "Cookies").read_bytes() == b"login-state"


@pytest.mark.parametrize("claimants", [set(), {"/another/browser"}])
def test_stopping_a_live_profile_keeps_its_directory(
    tmp_path: Path,
    roots: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    claimants: set[str],
) -> None:
    """Both live branches of the core's stop keep a profile directory.

    An empty claimant set takes the Browser.close branch; a foreign claimant
    takes the branch for a port that serves a different browser.

    Args:
        tmp_path: pytest's per-test directory.
        roots: The session root and profile root.
        monkeypatch: pytest's attribute patcher.
        claimants: The user-data directories the recorded port reports.
    """
    _, profiles = roots
    profile_dir = profiles / "hiso"
    registry_path, name = _register_dead(tmp_path, profile_dir, "hiso-live")
    dead = core_registry.lookup(name, registry_path=registry_path)
    live = core_registry.InstanceInfo(
        name=dead.name,
        port=dead.port,
        pid=dead.pid,
        browser_version=dead.browser_version,
        user_data_dir=dead.user_data_dir,
        alive=True,
        pid_start=dead.pid_start,
    )
    monkeypatch.setattr(core_registry, "lookup", lambda **_: live)
    monkeypatch.setattr(core_registry, "_cdp_port_claimants", lambda **_: claimants)

    core_registry.stop(name, registry_path=registry_path)

    assert name not in core_registry._load_registry(registry_path)  # pyright: ignore[reportPrivateUsage]
    assert (profile_dir / "Cookies").read_bytes() == b"login-state"


@pytest.mark.parametrize("env_var", [lifecycle.PROFILES_ENV_VAR, lifecycle.LEGACY_PROFILES_ENV_VAR])
@pytest.mark.parametrize("entry", ["temp launch", "cleanup"])
def test_every_sweep_entry_refuses_a_root_inside_the_session_root(
    tmp_path: Path,
    roots: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    entry: str,
) -> None:
    """A launch of any kind, and cleanup, check the roots before sweeping.

    A ``--temp`` launch names no profile, yet its startup sweep would reach a
    profile called ``session-work`` kept in a root inside the session root.

    Args:
        tmp_path: pytest's per-test directory.
        roots: The session root and profile root.
        monkeypatch: pytest's environment patcher.
        env_var: The root override pointed inside the session root.
        entry: Which entry point runs.
    """
    sessions, _ = roots
    monkeypatch.setenv(env_var, str(sessions))
    profile_dir = sessions / "session-work"
    registry_path, name = _register_dead(tmp_path, profile_dir, "session-work")
    lifecycle.annotate_entry(name, profile="session-work", registry_path=registry_path)

    with pytest.raises(UsageError):
        if entry == "temp launch":
            profiles.resolve_launch_profile(headless=True, profile=None, temp=True)
        else:
            keeper_restart.cleanup(registry_path)

    assert (profile_dir / "Cookies").read_bytes() == b"login-state"
