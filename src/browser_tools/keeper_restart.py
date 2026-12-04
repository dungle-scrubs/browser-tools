"""Restart a missing keeper, so a pageless browser cannot run forever (#273).

A retained instance is exempt from the idle timeout, and its keeper still
closes it once it has no page (Windowless Close). When that keeper is gone --
it died, or an older ``bt`` launched the instance -- nothing closes the
browser, and a windowless Chrome sits in the Dock until someone runs
``bt stop``.

The fix is to start a new keeper for the instance's current lease. The
keeper already enforces idle expiry (``auto``) and Windowless Close (``auto``
and ``retained``), so there is no second closing path. ``bt cleanup`` runs
the restart every time; ``bt launch`` runs it as best-effort housekeeping
after its own launch or reuse has succeeded, and never lets it change the
launch's result. ``bt status`` stays read-only and marks the instance
instead.

The scope is a live Chrome instance whose lease is ``auto`` or ``retained``
and whose recorded keeper is gone. Camoufox, an entry with no lease, a lease
that is closing, and a keeper that is alive or whose process state cannot be
read are all left alone. A restarted keeper starts with Windowless Close
armed: it is not watching a fresh launch, so a browser with no page closes
after the usual 10 seconds rather than waiting for a first window.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from . import identity as process
from . import lifecycle, task_lease

if TYPE_CHECKING:
    from .identity import ProcessIdentity

#: The lease states whose keeper is restarted.
WATCHED_STATES = ("auto", "retained")

#: The status row field that marks an instance whose keeper is missing.
ATTENTION_FIELD = "attention"

#: What the attention field says, naming the fix.
ATTENTION = "keeper missing; nothing closes this browser: bt cleanup restarts its keeper"


def _missing_keeper_generation(entry: dict[str, Any]) -> str | None:
    """The lease generation to restart a keeper for, ignoring liveness.

    Args:
        entry: One raw registry entry.

    Returns:
        The lease generation when the entry is a Chrome instance whose lease
        is ``auto`` or ``retained`` and whose recorded keeper is gone, or
        None when its keeper must not be restarted.
    """
    engine, _ = lifecycle.read_engine_profile(entry)
    if engine != "chrome":
        return None
    try:
        lease = task_lease.Lease.parse(entry.get("lease"))
    except ValueError:
        return None
    if lease.state not in WATCHED_STATES:
        return None
    # Only a keeper observed gone is missing. One whose process cannot be
    # read may still be running, and a second keeper is never started.
    if lease.keeper is not None and process.observe(lease.keeper) != "gone":
        return None
    return lease.generation


def _restart(name: str, generation: str, registry_path: str | None) -> bool:
    """Start a keeper for one instance, re-checking under the registry lock.

    The check that the keeper is missing and the record of the new keeper
    happen under one lock, the way ``task_lease.establish`` records a
    keeper, so two concurrent commands cannot both restart it.

    Args:
        name: The instance.
        generation: The lease generation that was found keeperless.
        registry_path: The registry that holds it.

    Returns:
        True when a keeper was started, False when the entry changed and no
        longer needs one.

    Raises:
        LifecycleError: The registry lock timed out or the registry cannot
            be read or parsed.
        OSError: The keeper could not be started.
        RuntimeError: It did not report ready, or its identity is unverified.
    """
    with lifecycle.registry_lock(registry_path):
        path, registry = task_lease.load_registry(registry_path)
        entry = registry.get(name)
        if not isinstance(entry, dict) or _missing_keeper_generation(entry) != generation:
            return False

        def record(keeper: ProcessIdentity) -> None:
            _, current = task_lease.load_registry(registry_path)
            current[name]["lease"]["keeper"] = keeper.record()
            task_lease.save_registry(path, current)

        task_lease.start_keeper(name, generation, path, record, armed=True)
    return True


def restart_missing(registry_path: str | None) -> tuple[list[str], dict[str, str]]:
    """Restart the keeper of every live instance whose keeper is missing.

    Liveness is probed without the registry lock, because a probe takes time
    and every command waits for that lock; each restart re-checks the lease
    under it. A restart that fails leaves the browser running: it is
    reported, never stopped.

    Args:
        registry_path: The registry to read.

    Returns:
        The instances whose keeper was restarted, and the error of each one
        whose restart failed.

    Raises:
        LifecycleError: The registry cannot be parsed.
    """
    _, registry = task_lease.load_registry(registry_path)
    candidates: dict[str, str] = {}
    for name, entry in registry.items():
        if not isinstance(entry, dict):
            continue
        generation = _missing_keeper_generation(entry)  # pyright: ignore[reportUnknownArgumentType]
        if generation is None:
            continue
        instance = lifecycle._entry_to_ext(name, entry)  # pyright: ignore[reportPrivateUsage, reportUnknownArgumentType]
        if lifecycle.instance_is_live(instance):
            candidates[name] = generation
    restarted: list[str] = []
    failed: dict[str, str] = {}
    for name, generation in candidates.items():
        try:
            if _restart(name, generation, registry_path):
                restarted.append(name)
        except (lifecycle.LifecycleError, OSError, RuntimeError) as exc:
            failed[name] = str(exc) or type(exc).__name__
    return restarted, failed


def cleanup(registry_path: str | None) -> dict[str, Any]:
    """Run ``bt cleanup``: remove stale entries, then restart missing keepers.

    Args:
        registry_path: The registry to clean.

    Returns:
        The JSON payload: ``removed``, ``keepers_restarted`` and
        ``keepers_failed`` (instance name to error).

    Raises:
        LifecycleError: The cleanup itself failed (CLI exit 1).
    """
    removed = lifecycle.cleanup(registry_path=registry_path)
    if not lifecycle.registry_is_parseable(registry_path):
        return {"removed": removed, "keepers_restarted": [], "keepers_failed": {}}
    restarted, failed = restart_missing(registry_path)
    return {"removed": removed, "keepers_restarted": restarted, "keepers_failed": failed}


def after_launch(document: dict[str, Any], registry_path: str | None) -> dict[str, Any]:
    """Restart missing keepers after a launch, without touching its result.

    The launch has already succeeded, so nothing here may change what it
    prints or its exit code: every failure is swallowed, with one line on
    stderr.

    Args:
        document: The launch document, returned unchanged.
        registry_path: The registry the launch used.

    Returns:
        ``document``.
    """
    try:
        _, failed = restart_missing(registry_path)
        notes = [f"could not restart the keeper of {name}: {err}" for name, err in failed.items()]
    except Exception as exc:  # housekeeping never fails a launch
        notes = [f"keeper housekeeping failed: {str(exc) or type(exc).__name__}"]
    try:
        for note in notes:
            print(f"bt: {note}", file=sys.stderr)
    except Exception:  # a closed or unencodable stderr must not fail it either
        pass
    return document


def mark_attention(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark each ``bt status`` row whose live instance has no keeper.

    The row's lease block already says the keeper is missing; this names
    the consequence and the fix, for exactly the instances ``bt cleanup``
    would restart a keeper for.

    Args:
        rows: The status rows, each with ``alive``, ``engine`` and, for a
            managed instance, a ``lease`` block.

    Returns:
        The same rows, a keeperless live one carrying ``attention``.
    """
    for row in rows:
        lease = row.get("lease")
        if (
            row.get("alive") is True
            and row.get("engine") == "chrome"
            and isinstance(lease, dict)
            and lease.get("state") in WATCHED_STATES  # pyright: ignore[reportUnknownMemberType]
            and lease.get("keeper_observation") == "gone"  # pyright: ignore[reportUnknownMemberType]
        ):
            row[ATTENTION_FIELD] = ATTENTION
    return rows
