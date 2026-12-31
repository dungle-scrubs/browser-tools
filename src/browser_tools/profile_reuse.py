"""Profile Reuse and the Shared Instance (#251).

A launch into a Named Profile that a live Chrome instance of the same mode
already holds does not fail: it opens a new page in that browser and marks
the instance shared. Once an instance is shared, several agents may hold pages
in it, so a page verb that names no page refuses rather than guess, and a plain
``bt stop`` refuses rather than close every agent's work.

``lifecycle.launch`` keeps refusing a held profile for library callers; the
reuse decision lives here, at the CLI boundary, the way the Main Profile
default lives in ``profiles``.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import subprocess
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import (
    idle,
    keeper_restart,
    launch_window,
    lease_cli,
    lifecycle,
    profiles,
    task_lease,
    user_settings,
    workspace,
)
from .core.instance_status import TARGET_ID_LENGTH
from .devtools_http import fetch_devtools_json
from .lifecycle import LifecycleError
from .usage import UsageError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

#: Seconds a launch waits for a holder in lease state ``closing`` to retire.
CLOSING_WAIT = 20.0

#: Seconds between two reads of a closing holder.
_CLOSING_POLL = 0.25

#: The registry entry field that marks a Shared Instance.
SHARED_FIELD = "shared"


@dataclass(frozen=True)
class LaunchRequest:
    """What ``bt launch`` was asked for, as the flags were given.

    Built once at the CLI boundary. A reuse reads it to refuse the options a
    running browser cannot take, and a fresh launch hands it to
    ``lifecycle.launch``, whose keyword signature stays as library callers
    know it.
    """

    #: The ``--profile`` value, or None.
    profile: str | None = None
    #: Whether ``--temp`` was given.
    temp: bool = False
    #: Whether ``--1password`` was given.
    onepassword: bool = False
    #: The ``--channel`` value, or None.
    channel: str | None = None
    #: Whether ``--headless`` was given.
    headless: bool = False
    #: The ``--port`` value, or None.
    port: int | None = None
    #: The ``--fingerprint`` value, or None.
    fingerprint: str | None = None
    #: Whether ``--no-window-border`` was given.
    no_window_border: bool = False
    #: Whether ``--background-throttling`` was given.
    background_throttling: bool = False
    #: What argparse collected after the options: ``--`` and the browser
    #: arguments.
    remainder: list[str] | None = None
    #: The ``--name`` value, or None. A reuse ignores it.
    name: str | None = None
    #: The ``--owner`` value, or None.
    owner: int | None = None
    #: The idle timeout in seconds.
    idle_timeout: int = idle.DEFAULT_IDLE_TIMEOUT
    #: Whether ``--idle-timeout`` was given.
    idle_timeout_given: bool = False
    workspace: str | None = None
    new_window: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> LaunchRequest:
        """Read the request from a parsed ``bt launch`` command line.

        Args:
            args: The parsed command line, after ``lease_cli`` has set
                ``idle_timeout_seconds`` on it.

        Returns:
            The request.
        """
        return cls(
            profile=args.profile,
            workspace=args.workspace,
            new_window=args.new_window,
            temp=args.temp,
            onepassword=args.onepassword,
            channel=args.channel,
            headless=args.headless,
            port=args.port,
            fingerprint=args.fingerprint,
            no_window_border=args.no_window_border,
            background_throttling=args.background_throttling,
            remainder=args.browser_args,
            name=args.name,
            owner=args.owner,
            idle_timeout=args.idle_timeout_seconds,
            idle_timeout_given=args.idle_timeout is not None,
        )

    def refused_options(self) -> list[str]:
        """The launch options a reused launch cannot apply, as the flags were spelled.

        Returns:
            Each refused flag that was given, in the manual's order.
        """
        given = {
            "--port": self.port is not None,
            "--channel": self.channel is not None,
            "--fingerprint": self.fingerprint is not None,
            "--owner": self.owner is not None,
            "--idle-timeout": self.idle_timeout_given,
            "--1password": self.onepassword,
            "--no-window-border": self.no_window_border,
            "--background-throttling": self.background_throttling,
        }
        return [flag for flag, present in given.items() if present]

    def launch(
        self, profile: str | None, browser_args: list[str], registry_path: str | None
    ) -> lifecycle.ExtendedInstance:
        """Launch a fresh browser for this request.

        Args:
            profile: The Named Profile the launch resolved to, or None.
            browser_args: The arguments after ``--``.
            registry_path: The registry to use.

        Returns:
            The launched instance.

        Raises:
            LifecycleError: The launch failed (exit 1); ``ProfileHeldError``
                when a live instance holds the profile.
        """
        return lifecycle.launch(
            profile=profile,
            onepassword=self.onepassword,
            channel=self.channel,
            headless=self.headless,
            port=self.port,
            fingerprint=self.fingerprint,
            window_border=not self.no_window_border,
            browser_args=launch_window.launch_browser_args(
                browser_args,
                headless=self.headless,
                background_throttling=self.background_throttling,
            ),
            registry_path=registry_path,
            name=self.name,
            owner=self.owner,
            idle_timeout=self.idle_timeout,
        )


def browser_args_from_remainder(remainder: list[str] | None) -> list[str]:
    """Return the verbatim BROWSER_ARGS that follow ``--``, or reject the remainder.

    ``launch`` takes no positional arguments. argparse.REMAINDER starts
    collecting at the first bare token and swallows every option after it, so
    ``bt launch e2e-01 --headless`` would silently hand ``e2e-01 --headless``
    to Chrome: Chrome opens ``http://e2e-01/`` and runs headless while
    browser-tools believes the launch is headed (spawning the supervisor,
    marking the window). A remainder that does not start with ``--`` is
    therefore a usage error, not browser args.

    Args:
        remainder: What argparse collected after the launch options.

    Returns:
        The arguments after ``--``.

    Raises:
        UsageError: The remainder does not start with ``--`` (exit 2).
    """
    if not remainder:
        return []
    if remainder[0] == "--":
        return remainder[1:]
    raise UsageError(
        f"launch takes no positional arguments (got {remainder[0]!r}); name the "
        f"instance with --name NAME or bind a profile with --profile NAME. Flags "
        f"for the browser itself go after '--', e.g. "
        f"bt launch --headless -- --proxy-server=host:port"
    )


def _split_browser_args(browser_args: list[str]) -> tuple[str, list[str]]:
    """Read a reused launch's browser arguments: one URL, the rest ignored.

    Args:
        browser_args: The arguments after ``--``.

    Returns:
        The URL to open (``about:blank`` when none was given) and the flags that
        a running browser cannot take, in the order given.

    Raises:
        UsageError: More than one URL was given (exit 2).
    """
    ignored = [arg for arg in browser_args if arg.startswith("-")]
    urls = [arg for arg in browser_args if not arg.startswith("-")]
    if len(urls) > 1:
        raise UsageError(
            f"A launch that reuses a running browser opens one window, so it takes "
            f"one URL after '--'; got {len(urls)}: {', '.join(urls)}"
        )
    return (urls[0] if urls else "about:blank"), ignored


def _open_window(port: int, url: str, *, tab: bool = False) -> str:
    """Open a page in the browser on ``port``.

    ``background`` is set, as every ``Target.createTarget`` this tool sends
    sets it, so the new window does not rise over the person's work.

    Args:
        port: The holder's debugging port.
        url: The page to open.
        tab: Reuse the window when true.

    Returns:
        The new page's full target ID.

    Raises:
        LifecycleError: The browser could not be reached or opened no page.
    """

    async def _create() -> str:
        from .core.cdp_client import CDPClient, get_ws_url_async

        browser_ws = await get_ws_url_async(port=port, target_type="browser")
        async with CDPClient(ws_url=browser_ws) as cdp:
            result = await cdp.send(
                method="Target.createTarget",
                params={"url": url, "newWindow": not tab, "background": True},
            )
            return str(result.get("targetId") or "")

    try:
        target = asyncio.run(_create())
    except Exception as exc:
        raise LifecycleError(f"Could not open a window in the running browser: {exc}") from exc
    if not target:
        raise LifecycleError("The running browser opened no window for this launch.")
    return target


def _launch_document(
    instance: lifecycle.ExtendedInstance, registry_path: str | None
) -> dict[str, Any]:
    """The document ``bt launch`` prints for an instance.

    Args:
        instance: The launched or reused instance.
        registry_path: The registry that holds it.

    Returns:
        The launch document's fields, lease fields included.
    """
    return {
        "name": instance.name,
        "port": instance.port,
        "pid": instance.pid,
        "engine": instance.engine,
        "profile": instance.profile,
        "browser_version": instance.browser_version,
        "user_data_dir": instance.user_data_dir,
        **lease_cli.launch_fields(instance.name, registry_path),
    }


def _decide(
    profile: str,
    *,
    headless: bool,
    destination: workspace.Destination | None,
    prefer_tab: bool,
    refused: list[str],
    browser_args: list[str],
    registry_path: str | None,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> dict[str, Any] | None:
    """Reuse the profile's live holder, or return None when the profile is free.

    A holder is read again under the registry lock and the profile's launch
    lock, taken in the order ``lifecycle.launch`` takes them, and both are
    released before the window opens or the caller launches. A holder in
    lease state ``closing`` is waited for, outside the locks, for up to
    :data:`CLOSING_WAIT` seconds.

    Args:
        profile: The Named Profile the launch resolved to.
        headless: Whether the launch is headless.
        destination: Requested workspace for visible windows.
        prefer_tab: Reuse a window on the destination workspace.
        refused: The launch options a reuse cannot apply.
        browser_args: The arguments after ``--``.
        registry_path: The registry to read and write.
        clock: A monotonic clock, in seconds.
        sleep: Waits the given seconds.

    Returns:
        The holder's launch document with ``reused`` and ``target``, or None
        when no live instance holds the profile.

    Raises:
        LifecycleError: The holder's mode is missing or incompatible, it took
            too long to close, failed to close, or closed while the window opened.
            Also raised if the launch options cannot apply to a running browser (exit 1).
        UsageError: A reuse was given more than one URL (exit 2).
    """
    deadline: float | None = None
    while True:
        # A free profile takes no lock and writes nothing here: the launch then
        # refuses a bad option combination before any filesystem work, and
        # takes the locks itself. A holder that appears meanwhile is the race
        # ``launch_or_reuse`` decides once more.
        if lifecycle.find_profile_holder(profile, registry_path=registry_path) is None:
            return None
        with lifecycle.registry_lock(registry_path), lifecycle.profile_launch_lock(profile):
            holder = lifecycle.find_profile_holder(profile, registry_path=registry_path)
            if holder is None:
                return None
            _, registry = task_lease.load_registry(registry_path)
            entry = registry.get(holder) or {}
            raw_lease = entry.get("lease")
            lease: dict[str, Any] = raw_lease if isinstance(raw_lease, dict) else {}
            state = lease.get("state")
            if state != "closing":
                if state == "close_failed":
                    raise lifecycle.ProfileHeldError(profile, holder)
                # The entry is already in hand: convert it alone, rather than
                # re-reading the registry and observing every supervisor.
                instance = lifecycle._entry_to_ext(holder, entry)  # pyright: ignore[reportPrivateUsage]
                mode = lease.get("mode")
                wanted = "headless" if headless else "headed"
                if mode not in ("headed", "headless"):
                    raise lifecycle.ProfileHeldError(profile, holder)
                if mode != wanted:
                    raise LifecycleError(
                        f"Profile '{profile}' is already held by live instance "
                        f"'{holder}', which runs {mode}; a {wanted} launch cannot reuse "
                        f"it. Stop it first, or launch a different profile."
                    )
                if refused:
                    raise LifecycleError(
                        f"Profile '{profile}' is held by live instance '{holder}', so "
                        f"this launch would reuse that browser, and launch options "
                        f"cannot change a running browser: {', '.join(refused)}. Drop "
                        f"them, or launch with --temp or a different --profile."
                    )
                url, ignored = _split_browser_args(browser_args)
                generation = lease.get("generation")
                # Count the reuse as activity before the window opens, so a
                # keeper tick meanwhile cannot idle-close the holder under it.
                task_lease.begin(holder, registry_path)
                break
        if deadline is None:
            deadline = clock() + CLOSING_WAIT
        if clock() >= deadline:
            raise lifecycle.ProfileHeldError(profile, holder)
        sleep(_CLOSING_POLL)

    # The window opens outside both locks: every bt command and every keeper
    # tick waits on the registry lock, and a wedged browser can hold this round
    # trip for seconds (task_lease.watch_once reads DevTools outside it too).
    try:
        try:
            before = destination.windows(instance.pid) if destination else {}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise LifecycleError(f"Could not list OmniWM windows: {exc}") from exc
        # Chrome chooses the window for a new tab. Never let that choice
        # put a task on a different workspace from the one requested.
        tab = prefer_tab and (destination is None or set(before.values()) == {destination.raw_name})
        target = (
            _open_window(instance.port, url, tab=True) if tab else _open_window(instance.port, url)
        )
        _mark_shared(holder, generation, registry_path)
    finally:
        task_lease.finish(holder)
    document = {
        **_launch_document(instance, registry_path),
        "reused": True,
        "target": target,
        "ignored_browser_args": ignored,
    }
    if tab:
        document["tab"] = True
        if destination:
            try:
                after = destination.windows(instance.pid)
                if set(after.values()) == {destination.raw_name}:
                    document["workspace"] = destination.name
                else:
                    document["workspace_error"] = "Browser windows changed during tab creation"
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                document["workspace_error"] = str(exc)
    elif destination:
        destination.place(document, set(before))
    return document


def _mark_shared(holder: str, generation: Any, registry_path: str | None) -> None:
    """Mark the reused holder shared once its window has opened.

    A holder that is already shared is left as it is: the registry is not
    rewritten for nothing.

    Args:
        holder: The instance the window was opened in.
        generation: Its lease generation when the reuse was decided.
        registry_path: The registry to write.

    Raises:
        LifecycleError: The holder retired, was replaced, or began closing
            while the window opened (exit 1). No fresh browser is launched:
            the window was already requested.
    """
    with lifecycle.registry_lock(registry_path):
        path, registry = task_lease.load_registry(registry_path)
        entry = registry.get(holder)
        lease = entry.get("lease") if isinstance(entry, dict) else None
        if (
            not isinstance(entry, dict)
            or not isinstance(lease, dict)
            or lease.get("generation") != generation
            or lease.get("state") in ("closing", "close_failed")
        ):
            raise LifecycleError(
                f"The running browser '{holder}' closed while this launch opened its "
                f"window. Launch again."
            )
        if is_shared(entry):
            return
        entry[SHARED_FIELD] = True
        task_lease.save_registry(path, registry)


def launch_or_reuse(
    request: LaunchRequest,
    *,
    registry_path: str | None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run ``bt launch``: reuse the profile's live browser, or launch one.

    Once the launch or reuse has succeeded, it restarts any missing keeper
    (#273) as housekeeping that never changes this result.

    Args:
        request: What the launch was asked for.
        registry_path: The registry to use.
        clock: A monotonic clock, in seconds; tests pass a fake one.
        sleep: Waits the given seconds; tests pass a fake one.

    Returns:
        The launch document. A reuse adds ``reused``, ``target`` and
        ``ignored_browser_args``. A launch whose profile a
        ``profiles_by_directory`` rule chose adds ``profile_rule``.

    Raises:
        LifecycleError: The launch or the reuse failed (exit 1).
        UsageError: The invocation is malformed (exit 2).
    """
    name = request.workspace
    if name is None and not request.headless:
        name = user_settings.launch_workspace()
    try:
        destination = workspace.destination(name, headless=request.headless)
    except workspace.WorkspaceError as exc:
        raise LifecycleError(str(exc)) from exc
    rule = profiles.launch_directory_rule(
        headless=request.headless, profile=request.profile, temp=request.temp
    )
    resolved = profiles.resolve_launch_profile(
        headless=request.headless,
        profile=request.profile,
        temp=request.temp,
        rule=rule,
    )

    def finish(document: dict[str, Any]) -> dict[str, Any]:
        if destination and not document.get("reused"):
            destination.place(document, set())
        if rule is not None:
            document["profile_rule"] = rule.document()
        return keeper_restart.after_launch(document, registry_path)

    browser_args = browser_args_from_remainder(request.remainder)
    if request.onepassword:
        # Invalid --1password combinations are usage errors on every path,
        # before a holder is looked for (docs/agents/rules.md).
        lifecycle.check_onepassword_eligibility(profile=resolved)
    refused = request.refused_options()

    def decide() -> dict[str, Any] | None:
        if resolved is None:
            return None
        return _decide(
            resolved,
            headless=request.headless,
            refused=refused,
            destination=destination,
            prefer_tab=not request.headless
            and not request.new_window
            and user_settings.background_tabs_enabled(),
            browser_args=browser_args,
            registry_path=registry_path,
            clock=clock,
            sleep=sleep,
        )

    # Serialize placement across both fresh launches and reuses. This lock
    # is distinct from the inner launch lock so the registry stays available
    # while Chrome creates a window and OmniWM discovers it.
    placement = (
        lifecycle.profile_launch_lock(
            resolved, lock_root=str(lifecycle.profiles_root() / ".locks" / "placement")
        )
        if destination and resolved
        else contextlib.nullcontext()
    )
    with placement:
        # Two rounds at most. A concurrent launch can win the profile between the
        # decision and the launch; the second round decides against the winner,
        # reusing it, or launching fresh once it has retired.
        for attempt in range(2):
            reused = decide()
            if reused is not None:
                return finish(reused)
            try:
                instance = request.launch(resolved, browser_args, registry_path)
            except lifecycle.ProfileHeldError:
                # The refusal comes before any browser starts, so a second round
                # is safe, whether the winner is still up or already gone.
                if attempt:
                    raise
                continue
            return finish(_launch_document(instance, registry_path))
        raise AssertionError("unreachable: the second round returns or raises")


def _entry(instance: str | None, registry_path: str | None) -> tuple[str, dict[str, Any]] | None:
    """Resolve an instance the way the page verbs do, and read its entry.

    Args:
        instance: The named instance, or None for the single registered one.
        registry_path: The registry to read.

    Returns:
        The instance name and its registry entry, or None when the registry
        is unparseable, the name is not registered, or no single instance is
        implied. The verb itself then reports that, as it did before.
    """
    if not lifecycle.registry_is_parseable(registry_path):
        return None
    try:
        name = instance or lifecycle.resolve_single_instance(registry_path)
    except LifecycleError:
        return None
    _, registry = task_lease.load_registry(registry_path)
    entry = registry.get(name)
    return (name, entry) if isinstance(entry, dict) else None


def is_shared(entry: dict[str, Any]) -> bool:
    """Whether a registry entry is a Shared Instance.

    Args:
        entry: The raw registry entry.

    Returns:
        True when a launch has reused the instance.
    """
    return entry.get(SHARED_FIELD) is True


def _shared_pages(name: str, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Read a Shared Instance's page targets, or refuse when they cannot be read.

    ``cdp_client.list_page_targets`` answers an empty list when the read
    fails, which would read as "no page" and let the verb go on to a page
    this check never saw, possibly another agent's. A shared instance fails
    closed instead.

    Args:
        name: The instance's name.
        entry: Its registry entry.

    Returns:
        The page targets sorted by target ID, the order every ``--target``
        index uses.

    Raises:
        LifecycleError: The target list could not be read (exit 1).
    """
    try:
        targets = fetch_devtools_json("127.0.0.1", int(entry.get("port", 0)), "/json/list")
        if not isinstance(targets, list):
            raise ValueError("the target list is not a JSON array")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise LifecycleError(
            f"Instance '{name}' is shared, and its pages could not be listed ({exc}), so "
            f"a command that names no page cannot pick one safely. Name your page with "
            f"--target."
        ) from exc
    pages = [
        target
        for target in targets  # pyright: ignore[reportUnknownVariableType]
        if isinstance(target, dict) and target.get("type") == "page"  # pyright: ignore[reportUnknownMemberType]
    ]
    return sorted(pages, key=lambda page: str(page.get("id", "")))  # pyright: ignore[reportUnknownArgumentType, reportUnknownLambdaType, reportUnknownMemberType]


def refuse_ambiguous_shared_page(instance: str | None, registry_path: str | None) -> str | None:
    """Refuse a page verb that names no page on a Shared Instance with several.

    Called only when the verb was given no ``--target``, ``--url``,
    ``--endpoint`` or ``--chrome-profile``. An unshared instance is left to
    the page session, which refuses several pages too (#286); a Shared
    Instance is refused here, before anything connects, with its own reason.

    A Shared Instance with one page answers that page's full target ID, and
    the caller drives it as the verb's ``--target``: the verb then attaches
    to the page that was checked, so a page opened after the check cannot be
    taken instead, and a checked page that has closed fails the verb rather
    than letting it pick another (#276).

    Args:
        instance: The named instance, or None for the single registered one.
        registry_path: The registry to read.

    Returns:
        The full target ID of a Shared Instance's only page, or None when
        the instance is not shared or shows no page.

    Raises:
        LifecycleError: The instance is shared and shows more than one page
            (exit 1); the message lists them and names ``--target``.
    """
    found = _entry(instance, registry_path)
    if found is None or not is_shared(found[1]):
        return None
    name, entry = found
    pages = _shared_pages(name, entry)
    if len(pages) == 1:
        page_id = pages[0].get("id")
        return page_id if isinstance(page_id, str) and page_id else None
    if not pages:
        return None
    listing = "\n".join(
        f"  [{index}] {page['id'][:TARGET_ID_LENGTH].upper()}  "
        f'{page.get("url", "")}  "{page.get("title", "")}"'
        for index, page in enumerate(pages, start=1)
    )
    raise LifecycleError(
        f"Instance '{name}' is shared and has {len(pages)} pages, so a command "
        f"that names no page could drive another agent's page. Name yours with "
        f"--target (the id a reused launch printed, an id prefix, or an index):\n"
        f"{listing}"
    )


def check_stop(
    instance: str | None, *, target: str | None, stop_all: bool, registry_path: str | None
) -> None:
    """Refuse a ``bt stop`` that would close a Shared Instance by accident.

    Args:
        instance: The named instance, or None for the single registered one.
        target: The ``--target`` value, or None.
        stop_all: Whether ``--all`` was given.
        registry_path: The registry to read.

    Raises:
        UsageError: ``--target`` was given with ``--all``, or the instance is
            shared and neither was given (exit 2).
    """
    if target is not None and stop_all:
        raise UsageError(
            "stop takes --target ID to close one page or --all to stop the browser, not both"
        )
    if target is not None or stop_all:
        return
    found = _entry(instance, registry_path)
    if found is not None and is_shared(found[1]):
        raise UsageError(
            f"Instance '{found[0]}' is shared: other agents may have pages in it. "
            f"Close your page with --target ID, or stop the whole browser with --all."
        )


def stop(
    instance: str | None, *, target: str | None, stop_all: bool, registry_path: str | None
) -> str:
    """Run ``bt stop`` with the Shared Instance check and the stop under one lock.

    A reuse marks its holder shared under the registry lock, so holding it from
    the check to the end of the stop means a browser cannot become shared
    after a plain stop was allowed and then be closed with other agents'
    pages. A reuse that waited on the lock finds its holder gone and fails.

    Args:
        instance: The named instance, or None for the single registered one.
        target: The ``--target`` value, or None.
        stop_all: Whether ``--all`` was given.
        registry_path: The registry to read and write.

    Returns:
        The stop's message.

    Raises:
        UsageError: As :func:`check_stop` (exit 2).
        LifecycleError: The stop failed (exit 1).
    """
    with lifecycle.registry_lock(registry_path):
        check_stop(instance, target=target, stop_all=stop_all, registry_path=registry_path)
        return lifecycle.stop(instance=instance, target=target, registry_path=registry_path)


def mark_shared(rows: list[dict[str, Any]], registry_path: str | None) -> list[dict[str, Any]]:
    """Add ``"shared"`` to every instance row of ``bt status``.

    Args:
        rows: The rows ``lifecycle.status`` returned.
        registry_path: The registry they were read from.

    Returns:
        The same rows, each instance row carrying ``shared``.
    """
    instances = [row for row in rows if "name" in row]
    if not instances:
        return rows
    _, registry = task_lease.load_registry(registry_path)
    for row in instances:
        row[SHARED_FIELD] = is_shared(registry.get(row["name"]) or {})
    return rows
