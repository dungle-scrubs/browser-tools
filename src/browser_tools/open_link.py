"""``bt open-link``: one sign-in link, read from a private pipe, opened once.

One standalone CDP session over the existing :func:`one_shot_page_session`
seam: positively own the registered browser
(:mod:`browser_tools.login_ownership`), open one page session, and send
``Page.navigate`` with the link exactly once, never retried - all under one
overall deadline that is never reset. A local mail service calls it to hand a
magic sign-in link to a browser an agent then drives; the link never crosses
the command line, stdout, stderr, an environment variable, a log, or a temp
file, and an agent that can drive the same instance can still read the page
the link opened.

The link is read from an inherited pipe named by ``--link-fd`` and held in
:class:`credential_relay.Secret`, whose ``repr`` is fixed text, from the read
to the send. Every diagnostic this module raises is a fixed sentence; browser,
protocol and OS error text is never forwarded, and nothing reads the tab's URL
or title back after the navigation. Websockets' frame logging is forced above
DEBUG for the duration, so no debug logger can echo the value-bearing navigate
message. The direct CDP socket and same-user processes remain outside this
guarantee, exactly as for ``bt login``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
import select
import socket
import stat
import sys
from ipaddress import IPv6Address
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import (
    curated_defaults,
    lifecycle,
    login_ownership,
    profile_reuse,
    task_lease,
)
from . import login_contract as contract
from .core import cdp_client
from .core.attach import AmbiguousTargetError, TargetNotFoundError
from .core.errors import CDPError, NoPageError
from .credential_relay import Secret
from .lifecycle import LifecycleError
from .login_contract import (
    DEFAULT_LOGIN_TIMEOUT_MS,
    Deadline,
    validate_timeout_ms,
)
from .login_guards import quiet_websocket_logs
from .one_shot import one_shot_page_session
from .usage import UsageError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from .login_ownership import OwnershipSnapshot

#: Largest link accepted from the descriptor. A bigger one is overflow:
#: discarded, never truncated (a truncated link is worse than none).
MAX_LINK_BYTES = 8192

#: The longest one wait for the descriptor lasts before the deadline is
#: rechecked. It also keeps the wait inside what ``poll`` can represent.
_READ_POLL_SECONDS = 1.0

#: Overall deadline default, shared with ``login``.
DEFAULT_OPEN_LINK_TIMEOUT_MS = DEFAULT_LOGIN_TIMEOUT_MS

#: Grace past the overall deadline that session-close teardown gets before
#: the hard wall, as in ``login``. A teardown failure the session reports
#: after the navigation was dispatched is an unconfirmed outcome. A detach
#: the session seam itself absorbs does not undo an accepted navigation.
_CLEANUP_GRACE_SECONDS = 8.0

#: Walls fire this far after the cooperative deadline so cooperative timeout
#: checks report their own fixed message first.
_WALL_CUSHION_SECONDS = 0.05

#: Fixed diagnostics for the descriptor read and the pre-send refusals. None
#: of them interpolate descriptor, link, browser or protocol text; each says
#: plainly that nothing was opened.
_NOT_A_PIPE = (
    "the --link-fd descriptor is not a pipe or a stream socket. Nothing was opened."
)
_READ_FAILED = "the --link-fd descriptor could not be read. Nothing was opened."
_LINK_TIMEOUT = "the link did not arrive before the deadline. Nothing was opened."
_OVERFLOW = (
    f"the link exceeded the {MAX_LINK_BYTES}-byte bound and was discarded. "
    "Nothing was opened."
)
_NOT_UTF8 = "the link is not valid UTF-8 and was discarded. Nothing was opened."
_EMPTY = "the descriptor held no link. Nothing was opened."
_FORBIDDEN_CHARS = (
    "the link holds a character outside printable ASCII 0x21 to 0x7e, or a "
    "backslash, and was discarded. Nothing was opened."
)
_WRONG_ORIGIN = (
    "the link does not start with --origin followed by '/'. Nothing was opened."
)
_DEADLINE = "the operation did not complete within its deadline. Nothing was opened."
_NO_INSTANCE = "no browser instance with that name is registered. Nothing was opened."
_SHARED_PAGE = (
    "the instance is shared and no single page could be chosen; name one with "
    "--target. Nothing was opened."
)

#: The unconfirmed outcome's one fixed stderr sentence.
UNCONFIRMED = (
    "the navigation was dispatched but not confirmed; the link may have been "
    "opened and was not sent again"
)

#: Usage errors (exit 2), refused before anything is read.
_FD_SHAPE = "open-link --link-fd must be an integer of 3 or more"
_TIMEOUT_SHAPE = "open-link --timeout-ms must be an integer"
_WRONG_ENDPOINT = (
    "the browser's debugging address is not on its recorded local port. "
    "Nothing was opened."
)
_DISCONNECTED = "the browser connection closed before the link was sent. Nothing was opened."
#: Hosts a recorded instance's debugging WebSocket may name.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ORIGIN_SHAPE = (
    "open-link --origin must be exactly https://HOST or https://HOST:PORT "
    "(http:// only for 127.0.0.1 or localhost), lower-case host, with no "
    "path, query, fragment or userinfo"
)

#: Hostname characters, mirroring the login policy's origin grammar.
_HOSTNAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")


class OpenLinkError(LifecycleError):
    """One fixed-diagnostic open-link failure (CLI exit 1)."""


class _UnconfirmedLink(Exception):
    """The navigation was dispatched; every later failure is unconfirmed.

    Carries nothing: the outcome document is built at the boundary, and the
    link never rides an exception.
    """


def validate_link_fd(link_fd: object) -> None:
    """Refuse a descriptor number that is not a usable integer of 3 or more.

    One check for the CLI and the direct entry point so the two cannot drift.
    0, 1 and 2 are the standard streams; a link must arrive on an inherited
    pipe above them.

    Args:
        link_fd: The ``--link-fd`` value.

    Raises:
        UsageError: The value is not an integer of 3 or more (exit 2).
    """
    if isinstance(link_fd, bool) or not isinstance(link_fd, int) or link_fd < 3:
        raise UsageError(_FD_SHAPE)


def validate_origin(origin: object) -> None:
    """Refuse an origin that is not exactly an authority, and nothing more.

    The grammar is exactly ``https://HOST`` or ``https://HOST:PORT``, with a
    lower-case host and no path, query, fragment or userinfo. ``http://`` is
    accepted only when the host is ``127.0.0.1`` or ``localhost`` (tests need
    it). The link must start with this exact text followed by ``/``, so the
    origin is matched literally and is never re-canonicalised.

    Args:
        origin: The ``--origin`` value.

    Raises:
        UsageError: The value is not the exact origin grammar (exit 2).
    """
    if not isinstance(origin, str) or not origin:
        raise UsageError(_ORIGIN_SHAPE)
    if origin.startswith("https://"):
        scheme, authority = "https", origin[len("https://"):]
    elif origin.startswith("http://"):
        scheme, authority = "http", origin[len("http://"):]
    else:
        raise UsageError(_ORIGIN_SHAPE)
    # No path, query or fragment: nothing after the authority. No userinfo:
    # '@' is the one mark an authority may never carry. No '%': neither an
    # escape nor an IPv6 zone belongs in an origin.
    if any(mark in authority for mark in ("/", "?", "#", "@", "%")):
        raise UsageError(_ORIGIN_SHAPE)
    host, _port = _split_authority(authority)
    if not host or host != host.lower():
        raise UsageError(_ORIGIN_SHAPE)
    if host.startswith("["):
        try:
            IPv6Address(host[1:-1])
        except ValueError:
            raise UsageError(_ORIGIN_SHAPE) from None
    else:
        if not _HOSTNAME_RE.fullmatch(host) or ".." in host or ".-" in host or "-." in host:
            raise UsageError(_ORIGIN_SHAPE)
    if scheme == "http" and host not in ("127.0.0.1", "localhost"):
        raise UsageError(_ORIGIN_SHAPE)


def _is_port_text(text: str) -> bool:
    """Whether the text is one to five ASCII digits.

    ``str.isdigit`` alone accepts characters such as a superscript two that
    ``int`` then refuses with a bare ``ValueError``.

    Args:
        text: The text after the authority's colon.

    Returns:
        True for one to five ASCII digits.
    """
    return 1 <= len(text) <= 5 and text.isascii() and text.isdigit()


def _split_authority(authority: str) -> tuple[str, int | None]:
    """Split one authority into host and optional port.

    Args:
        authority: The text after the scheme: ``HOST``, ``HOST:PORT``,
            ``[V6]`` or ``[V6]:PORT``.

    Returns:
        The host (a bracketed IPv6 address keeps its brackets) and the port,
        or None when no port was given.

    Raises:
        UsageError: The authority is none of the four shapes, or its port is
            not one to five ASCII digits in the range 1 to 65535.
    """
    if not authority:
        raise UsageError(_ORIGIN_SHAPE)
    port: int | None = None
    if authority.startswith("["):
        end = authority.find("]")
        if end < 2:
            raise UsageError(_ORIGIN_SHAPE)
        host = authority[: end + 1]
        rest = authority[end + 1 :]
        if rest:
            if not rest.startswith(":") or not _is_port_text(rest[1:]):
                raise UsageError(_ORIGIN_SHAPE)
            port = int(rest[1:])
    else:
        host, sep, port_text = authority.partition(":")
        if sep:
            if not _is_port_text(port_text):
                raise UsageError(_ORIGIN_SHAPE)
            port = int(port_text)
    if port is not None and not 1 <= port <= 65535:
        raise UsageError(_ORIGIN_SHAPE)
    return host, port


def _read_link(link_fd: int, deadline: Deadline) -> Secret:
    """Read the link bytes from the inherited pipe, under the one deadline.

    The descriptor must be a pipe (FIFO) or a stream socket; anything else, a
    regular file or a packet socket included, is refused. Both are channels a parent hands its child
    without a name on disk. Python and a shell hand over a pipe; Node hands
    over one end of a socket pair for every extra ``stdio`` entry. The read
    runs to end-of-file, bounded by the deadline: a writer that never closes
    the descriptor loses the remaining budget, not the operation. More than
    :data:`MAX_LINK_BYTES` is overflow: everything is discarded, never
    truncated. The descriptor is closed on every path.

    Args:
        link_fd: The inherited descriptor holding the link.
        deadline: The one operation deadline, created before the read.

    Returns:
        The raw bytes wrapped in the fixed-repr relay value type.

    Raises:
        OpenLinkError: Not a pipe or stream socket, unreadable, past the
            deadline, or overflow.
    """
    chunks: list[bytes] = []
    total = 0
    try:
        if not _is_byte_stream(link_fd):
            raise OpenLinkError(_NOT_A_PIPE)
        try:
            poller = select.poll()
            poller.register(link_fd, select.POLLIN)
        except (OSError, OverflowError, ValueError):
            raise OpenLinkError(_READ_FAILED) from None
        while True:
            remaining = deadline.remaining()
            if remaining <= 0:
                raise OpenLinkError(_LINK_TIMEOUT)
            try:
                # Any event, a hang-up or an error included, goes to the read,
                # which then reports end-of-file or the failure itself.
                ready = poller.poll(max(1, int(min(remaining, _READ_POLL_SECONDS) * 1000)))
            except OSError:
                raise OpenLinkError(_READ_FAILED) from None
            if not ready:
                continue
            try:
                chunk = os.read(link_fd, 4096)
            except OSError:
                raise OpenLinkError(_READ_FAILED) from None
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_LINK_BYTES:
                raise OpenLinkError(_OVERFLOW)
            chunks.append(chunk)
    finally:
        with contextlib.suppress(OSError, OverflowError, ValueError):
            os.close(link_fd)
    return Secret(b"".join(chunks))


def _is_byte_stream(link_fd: int) -> bool:
    """Whether the descriptor is a pipe or a stream socket.

    A datagram or sequenced-packet socket is refused: one read of such a
    socket drops whatever part of a packet did not fit, so the size and
    character checks would pass a link they never saw whole.

    Args:
        link_fd: The inherited descriptor.

    Returns:
        True for a FIFO or a ``SOCK_STREAM`` socket; False for anything else,
        a descriptor that cannot be inspected included.
    """
    try:
        mode = os.fstat(link_fd).st_mode
        if stat.S_ISFIFO(mode):
            return True
        if not stat.S_ISSOCK(mode):
            return False
        probe = socket.socket(fileno=os.dup(link_fd))
        try:
            return probe.type == socket.SOCK_STREAM
        finally:
            probe.close()
    except (OSError, OverflowError, ValueError):
        return False


def _validated_link_text(link: Secret, origin: str) -> str:
    """Decode and validate the read value against the origin.

    Strict UTF-8, nothing trimmed. An empty value, any character outside
    printable ASCII 0x21 to 0x7e, a backslash, and a value that does not
    start with ``origin`` followed by ``/`` are each refused. The prefix rule
    is what kills the origin tricks: neither ``https://claude.ai.evil.example``
    nor ``https://claude.ai@evil.example`` starts with ``https://claude.ai/``.

    Args:
        link: The raw descriptor bytes, held in the fixed-repr type.
        origin: The validated ``--origin``.

    Returns:
        The link, byte-for-byte.

    Raises:
        OpenLinkError: Not UTF-8, empty, forbidden characters, wrong origin.
    """
    try:
        text = link.data.decode("utf-8")
    except UnicodeDecodeError:
        raise OpenLinkError(_NOT_UTF8) from None
    if not text:
        raise OpenLinkError(_EMPTY)
    if any(not 0x21 <= ord(char) <= 0x7E or char == "\\" for char in text):
        raise OpenLinkError(_FORBIDDEN_CHARS)
    if not text.startswith(origin + "/"):
        raise OpenLinkError(_WRONG_ORIGIN)
    return text


def _nothing_was_opened(sentence: str) -> str:
    """Close one fixed sentence with the outcome the caller acts on.

    Args:
        sentence: The borrowed fixed sentence, with or without its period.

    Returns:
        The sentence, ended, followed by the nothing-was-opened fact.
    """
    if sentence.endswith("."):
        return f"{sentence} Nothing was opened."
    return f"{sentence}. Nothing was opened."


def _acquisition_message(exc: BaseException) -> str:
    """A fixed diagnostic for one session-entry failure.

    The underlying errors carry every tab's URL and title, or arbitrary
    protocol text - page-provided data the output channels never see. The
    generic :func:`one_shot.cli_cdp_errors` mapping is deliberately not used:
    it forwards ``str(exc)`` verbatim.

    Args:
        exc: The failure that ended the session attempt.

    Returns:
        One fixed sentence, without the nothing-was-opened suffix.
    """
    if isinstance(exc, AmbiguousTargetError):
        return "several tabs are open; choose one with --target"
    if isinstance(exc, TargetNotFoundError):
        return "the --target value matches no open tab; no page was selected"
    if isinstance(exc, NoPageError):
        return "the browser has no open page; open a page and retry"
    if isinstance(exc, ConnectionError):
        return "could not connect to the browser; check that the instance is still running"
    if isinstance(exc, CDPError):
        return "the browser session could not be opened"
    return "the browser session failed"


def _navigation_accepted(reply: object) -> bool:
    """Whether the navigate reply is the one acceptable shape.

    Args:
        reply: The raw ``Page.navigate`` reply, whatever arrived. Typed as
            object, not the transport's ``dict`` promise: a peer that answers
            the protocol's shape but not its content must fail the acceptance
            check, not the type checker's assumption.

    Returns:
        True only for a dict with a non-empty string ``frameId`` and no
        ``errorText`` - the one shape the outcome contract accepts. The
        transport turns a response with no result into an empty dict, which
        names no frame and so confirms nothing. Anything else is unconfirmed,
        never a success.
    """
    if not isinstance(reply, dict) or "errorText" in reply:
        return False
    frame_id = reply.get("frameId")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return isinstance(frame_id, str) and bool(frame_id)


def _on_recorded_port(ws_url: str, port: int) -> bool:
    """Whether a debugging WebSocket address is the recorded loopback port.

    Discovery asks the recorded port, but the address it answers with is the
    one dialed. A link goes only to that same local port.

    Args:
        ws_url: The WebSocket address the client dialed.
        port: The instance's recorded debug port.

    Returns:
        True for a ``ws://`` address whose host is ``localhost``,
        ``127.0.0.1`` or ``::1`` and whose port is exactly ``port``.
    """
    try:
        parts = urlsplit(ws_url)
        dialed = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "ws"
        and parts.hostname in _LOOPBACK_HOSTS
        and dialed == port
    )


@contextlib.contextmanager
def _quiet_client_logs() -> Generator[None]:
    """Silence the CDP client's own log lines for one transaction.

    Its receive loop logs an unexpected failure with the exception's text,
    which can quote what the browser sent. Only fixed sentences leave this
    verb, so the logger is closed while the link is in play.
    """
    client_logger = cdp_client.logger
    saved = client_logger.level
    client_logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        client_logger.setLevel(saved)


def _integer_argument(sentence: str) -> Callable[[str], int]:
    """An argparse type that refuses a non-integer with a fixed sentence.

    argparse's own ``int`` type quotes the refused value on stderr. A link
    pasted into the wrong flag would be printed, so the value is never echoed.

    Args:
        sentence: The fixed refusal.

    Returns:
        The converter for ``add_argument(type=...)``.
    """

    def convert(text: str) -> int:
        try:
            return int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(sentence) from None

    return convert


async def _transaction(
    port: int,
    target_spec: str | None,
    target_by: str | None,
    url: str,
    deadline: Deadline,
    ownership: OwnershipSnapshot,
) -> None:
    """Open the page session, prove the connected browser, navigate once.

    The deadline was created before the descriptor read and is never reset:
    session acquisition draws from it through one wall, the connected-browser
    check and the navigation draw per-command allowances from the same clock,
    and teardown gets its own bounded grace. Once the ``Page.navigate`` send
    has begun, every failure - a wall firing, a connection lost, an
    ``errorText`` reply, a malformed reply, teardown included - is
    :class:`_UnconfirmedLink`, so the caller hears "may have been opened, and
    never sent again" rather than a confirmed failure. A failure before the
    send propagates unchanged for the boundary to translate.

    Args:
        port: The instance's recorded debug port, from the ownership snapshot.
        target_spec: The ``--target`` spec, or None for the only page.
        target_by: How ``target_spec`` names the page.
        url: The validated link.
        deadline: The one operation deadline.
        ownership: The verified recorded owner.

    Raises:
        OpenLinkError: The deadline had already passed before the session,
            the session's address is not the recorded local port, or the
            connection had closed before the send.
        LifecycleError: The connected browser is not the recorded owner.
        DeadlineExpiredError: The budget ran out during the identity check, or
            after it and before the navigation was sent.
        TimeoutError: A wall fired before the navigation was sent: during
            session entry, the identity check, or the teardown that follows
            an earlier failure.
        _UnconfirmedLink: The navigation was dispatched; the outcome is unknown.
    """
    if deadline.remaining() <= 0:
        raise OpenLinkError(_DEADLINE)
    cm = one_shot_page_session(port, target_spec, target_by)
    entered = False
    sent = False
    try:
        try:
            async with asyncio.timeout(deadline.remaining() + _WALL_CUSHION_SECONDS):
                cdp, session_id = await cm.__aenter__()  # pyright: ignore[reportAbstractUsage]
            entered = True
            if not _on_recorded_port(cdp.ws_url, port):
                raise OpenLinkError(_WRONG_ENDPOINT)
            async with asyncio.timeout(deadline.remaining() + _WALL_CUSHION_SECONDS):
                await login_ownership.verify_connected_browser(cdp, ownership, deadline)
                # The allowance is drawn before the flag is set: an expired
                # budget here means nothing was sent, a confirmed failure.
                navigate_timeout = deadline.command_timeout()
                # A connection already seen to drop sends nothing: that is a
                # confirmed failure, not an unconfirmed link.
                if not cdp.connected:
                    raise OpenLinkError(_DISCONNECTED)
                sent = True
                reply = await cdp.send(
                    method="Page.navigate",
                    params={"url": url},
                    session_id=session_id,
                    timeout=navigate_timeout,
                )
            if not _navigation_accepted(reply):
                raise _UnconfirmedLink() from None
            return
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException:
            if sent:
                raise _UnconfirmedLink() from None
            raise
    finally:
        if entered:
            try:
                async with asyncio.timeout(_CLEANUP_GRACE_SECONDS):
                    await cm.__aexit__(None, None, None)  # pyright: ignore[reportAbstractUsage]
            except BaseException as failure:
                if sent and not isinstance(failure, (KeyboardInterrupt, SystemExit)):
                    raise _UnconfirmedLink() from None
                raise


def open_link(
    args: argparse.Namespace, *, registry_path: str | None = None
) -> tuple[dict[str, Any], bool]:
    """Navigate one tab of a registered instance to a link from a pipe.

    Usage errors (exit 2) are refused before anything is read and before any
    browser is touched. Then, in order, under one deadline that is never
    reset: the link is read from the descriptor and validated against the
    origin, the instance is resolved and positively owned
    (:func:`login_ownership.verify_recorded_owner`), the lease is opened, one
    page session opens on the recorded port, the connected browser proves
    itself (:func:`login_ownership.verify_connected_browser`), and
    ``Page.navigate`` is sent with the link exactly once, never retried.

    Args:
        args: The parsed ``bt open-link`` command line: ``instance``,
            ``link_fd``, ``origin``, ``target`` and ``timeout_ms``.
        registry_path: The registry to read.

    Returns:
        The outcome document and whether the navigation was accepted:
        ``({"status": "opened", ...}, True)`` on a reply that names a frame and
        carries no ``errorText``, ``({"status": "unconfirmed", ...}, False)`` when the
        navigation was dispatched but no acceptable reply was confirmed.

    Raises:
        UsageError: Bad ``--link-fd``, ``--origin`` or ``--timeout-ms`` (exit 2).
        OpenLinkError: Every failure before the navigation was dispatched,
            with a fixed diagnostic (exit 1).
    """
    validate_timeout_ms(args.timeout_ms, verb="open-link")
    validate_link_fd(args.link_fd)
    validate_origin(args.origin)

    # One overall deadline for the whole operation: the descriptor read, the
    # ownership proof, the session, and the navigation all draw from it, and
    # it is never reset along the way.
    deadline = Deadline(args.timeout_ms)
    link = _read_link(args.link_fd, deadline)
    url = _validated_link_text(link, args.origin)

    name: str | None = args.instance
    try:
        if name is None:
            name = lifecycle.resolve_single_instance(registry_path)
        entry = next(
            (item for item in lifecycle.read_instances(registry_path=registry_path)
             if item.name == name),
            None,
        )
        if entry is None:
            raise OpenLinkError(_NO_INSTANCE)
        # Positive ownership before anything is driven, exactly as login does: a
        # registry row alone is never enough to hand a link to. The check
        # validates and carries the row's recorded debug port; the navigation
        # connects to exactly that port.
        ownership = login_ownership.verify_recorded_owner(entry, deadline)
        pinned: str | None = None
        if args.target is None:
            # A Shared Instance with several pages names every tab's URL and
            # title in its refusal, and one of them can be an earlier link.
            # The refusal stays; its text does not cross this boundary.
            if deadline.remaining() <= 0:
                raise OpenLinkError(_DEADLINE)
            try:
                pinned = profile_reuse.refuse_ambiguous_shared_page(name, registry_path)
            except LifecycleError:
                raise OpenLinkError(_SHARED_PAGE) from None
        # A link that got this far drives the browser, so it counts as activity
        # for the idle timeout, as a login does. A refusal above does not.
        task_lease.begin(name, registry_path)

        # One derivation of the --target grammar, shared with every other verb.
        # A page the shared check pinned is a full target id, never an index,
        # whatever characters it is made of.
        target_spec, target_by = (
            (pinned, "id")
            if pinned is not None
            else curated_defaults.target_selector(args.target, None)
        )

        with quiet_websocket_logs(), _quiet_client_logs():
            asyncio.run(
                _transaction(
                    ownership.port, target_spec, target_by, url, deadline, ownership
                )
            )
    except _UnconfirmedLink:
        return ({"status": "unconfirmed", "instance": name, "origin": args.origin}, False)
    except OpenLinkError:
        raise
    except contract.DeadlineExpiredError:
        raise OpenLinkError(_DEADLINE) from None
    except TimeoutError:
        raise OpenLinkError(_DEADLINE) from None
    except LifecycleError as exc:
        # Ownership, lease and instance failures carry fixed sentences of
        # their own; the outcome suffix is what the caller acts on.
        raise OpenLinkError(_nothing_was_opened(str(exc))) from None
    except Exception as exc:
        # Transport libraries can include tab URLs, titles and protocol
        # contents in errors; only fixed diagnostics cross this boundary.
        raise OpenLinkError(
            _nothing_was_opened(_acquisition_message(exc))
        ) from None
    return ({"status": "opened", "instance": name, "origin": args.origin}, True)


def dispatch(
    args: argparse.Namespace, registry_path: str | None, *, emit: Callable[[Any], None]
) -> int:
    """Run the verb, emit its document, and return the exit code.

    Args:
        args: The parsed ``bt open-link`` command line.
        registry_path: The registry to read.
        emit: Prints the document.
    """
    document, opened = open_link(args, registry_path=registry_path)
    emit(document)
    if not opened:
        print(f"error: {UNCONFIRMED}", file=sys.stderr)
    return 0 if opened else 1


def add_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """Add the ``open-link`` verb.

    Deliberately not a Step Run verb and not endpoint-capable, like
    ``login``: a link goes only to a registered instance, and no flag accepts
    the link itself.

    Args:
        sub: The CLI's subparsers.
    """
    parser = sub.add_parser(
        "open-link",
        help="Navigate one tab to a sign-in link read from a private pipe",
    )
    parser.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    parser.add_argument(
        "--link-fd",
        type=_integer_argument(_FD_SHAPE),
        required=True,
        metavar="FD",
        help="Inherited pipe or socket descriptor holding the link (3 or more)",
    )
    parser.add_argument(
        "--origin",
        required=True,
        metavar="ORIGIN",
        help=(
            "Required link origin: exactly https://HOST or https://HOST:PORT "
            "(http:// only for 127.0.0.1 or localhost)"
        ),
    )
    parser.add_argument(
        "--target", metavar="SPEC", help="Select the page target (index or id prefix)"
    )
    parser.add_argument(
        "--timeout-ms",
        type=_integer_argument(_TIMEOUT_SHAPE),
        default=DEFAULT_OPEN_LINK_TIMEOUT_MS,
        metavar="MS",
        help=f"Overall deadline in ms (default: {DEFAULT_OPEN_LINK_TIMEOUT_MS})",
    )


__all__ = [
    "DEFAULT_OPEN_LINK_TIMEOUT_MS",
    "MAX_LINK_BYTES",
    "UNCONFIRMED",
    "OpenLinkError",
    "add_parser",
    "open_link",
    "validate_link_fd",
    "validate_origin",
]
