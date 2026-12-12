"""The curated-verb parsers and the parser helpers the CLI shares.

``cli`` builds the top-level parser and dispatches; this module only adds
argparse subcommands and flags. It imports no browser-driving module
(``curated``, ``passthrough``), so it stays out of the import cycle around
``cli``: the defaults the parsers read come from the leaf ``curated_defaults``.
"""

from __future__ import annotations

import argparse

from . import curated_checks, curated_defaults

ENDPOINT_HELP = (
    "Drive an external browser at URL (loopback only, e.g. http://127.0.0.1:PORT) "
    "instead of a registered instance"
)


CHROME_PROFILE_HELP = (
    "Drive a Chrome started for debugging on the user data directory DIR, by reading "
    "its DevToolsActivePort file. DIR is the directory passed to Chrome's "
    "--user-data-dir. Chrome refuses remote debugging on a channel's default data "
    "directory, so the everyday browser cannot be reached this way"
)


def add_endpoint(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Give one browser-driving verb the ``--endpoint URL`` flag.

    Args:
        parser: The verb's parser.

    Returns:
        The same parser, for chaining.
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--endpoint", metavar="URL", help=ENDPOINT_HELP)
    group.add_argument(
        "--chrome-profile",
        nargs="?",
        const="stable",
        metavar="DIR",
        help=CHROME_PROFILE_HELP,
    )
    return parser


#: What `--frames all` buys, in one line for `--help`.
FRAMES_HELP = (
    "'all' also reaches cross-origin iframes, which run in their own process "
    "and are otherwise invisible to frames list, frames select and snapshot. "
    "Default 'page': same-process frames only."
)


def add_target(parser: argparse.ArgumentParser) -> None:
    """Give a handler verb ``--target``, the one page selector every verb shares.

    Args:
        parser: The verb's parser.
    """
    parser.add_argument(
        "--target", metavar="SPEC", help="Select the page target (1-based index or id)"
    )


def add_frames(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Give one frame-reading verb the ``--frames`` flag (RFC-04).

    Off by default for this release. Reaching an Out-of-Process Frame opens a
    CDP session per frame, and that lifecycle is new, so a caller asks for it
    rather than every invocation paying for it.

    Args:
        parser: The verb's parser.

    Returns:
        The same parser, for chaining.
    """
    parser.add_argument(
        "--frames", choices=("page", "all"), default="page", metavar="SCOPE", help=FRAMES_HELP
    )
    return parser


def add_curated_verbs(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """Add the curated tool verbs (RFC-01 #50).

    Each verb fronts an existing curated tool through ``browser_tools.curated``.
    A leading ``[INSTANCE]`` is optional and omittable when exactly one instance
    is running, matching the other browser verbs. Required per-verb inputs
    (``--uid``, ``--text``, a ``frames``/``screencast`` sub-action) are left
    optional at the argparse layer and validated in ``_run`` so the parser still
    accepts the bare verb (the skill drift test parses ``VERB`` alone).

    Args:
        sub: The subparsers of the top-level parser.
    """
    _add_rfc05_verbs(sub)
    snapshot = sub.add_parser("snapshot", help="Native UID accessibility tree")
    snapshot.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    snapshot.add_argument(
        "--target", metavar="SPEC", help="Select the page target (1-based index or id)"
    )
    add_endpoint(snapshot)
    add_frames(snapshot)

    click = sub.add_parser("click", help="Native UID click")
    click.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    click.add_argument("--uid", metavar="N", help="UID from a prior snapshot")
    click.add_argument(
        "--target", metavar="SPEC", help="Select the page target (1-based index or id)"
    )
    add_dialog(click)
    add_endpoint(click)
    add_frames(click)

    fill = sub.add_parser("fill", help="Native UID fill")
    fill.add_argument("instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)")
    fill.add_argument("--uid", metavar="N", help="UID from a prior snapshot")
    fill.add_argument("--text", metavar="T", help="Text to fill")
    fill.add_argument(
        "--target", metavar="SPEC", help="Select the page target (1-based index or id)"
    )
    add_dialog(fill)
    add_endpoint(fill)
    add_frames(fill)

    wait_idle = sub.add_parser("wait-idle", help="Wait for network idle")
    wait_idle.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    wait_idle.add_argument(
        "--timeout-ms",
        type=int,
        default=curated_defaults.DEFAULT_WAIT_TIMEOUT_MS,
        metavar="MS",
        help="Overall deadline in ms (default: 5000)",
    )
    wait_idle.add_argument(
        "--idle-ms",
        type=int,
        default=curated_defaults.DEFAULT_IDLE_MS,
        metavar="MS",
        help="Quiet window in ms (default: 500)",
    )
    add_target(wait_idle)
    add_endpoint(wait_idle)

    wait_stable = sub.add_parser("wait-stable", help="Wait for DOM quiescence")
    wait_stable.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    wait_stable.add_argument(
        "--timeout-ms",
        type=int,
        default=curated_defaults.DEFAULT_WAIT_TIMEOUT_MS,
        metavar="MS",
        help="Overall deadline in ms (default: 5000)",
    )
    wait_stable.add_argument(
        "--stable-ms",
        type=int,
        default=curated_defaults.DEFAULT_STABLE_MS,
        metavar="MS",
        help="Quiescence window in ms (default: 300)",
    )
    add_target(wait_stable)
    add_endpoint(wait_stable)

    detect = sub.add_parser("detect", help="Run interstitial detection against the current page")
    detect.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    add_target(detect)
    add_endpoint(detect)
    detect_wait = detect.add_mutually_exclusive_group()
    detect_wait.add_argument(
        "--wait",
        type=float,
        metavar="SECONDS",
        help="Retry a self-clearing challenge for up to SECONDS (default: 9)",
    )
    detect_wait.add_argument(
        "--no-wait",
        action="store_true",
        help="Report the current state at once; do not retry",
    )

    frames = sub.add_parser("frames", help="Inspect or select page frames")
    frames_sub = frames.add_subparsers(dest="frames_action", metavar="ACTION")
    # A sub-action verb takes its instance ahead of the verb phrase
    # (`bt web-01 frames select checkout`), never inside it: `frames select
    # [INSTANCE] PATTERN` cannot be read with a single bare token. See
    # `_split_leading_instance`.
    fl = frames_sub.add_parser("list", help="List frames")
    fl.set_defaults(instance=None)
    add_target(fl)
    add_endpoint(fl)
    add_frames(fl)
    fs = frames_sub.add_parser("select", help="Select a frame by URL pattern")
    fs.add_argument("pattern", metavar="PATTERN", help="Frame URL substring/pattern")
    fs.set_defaults(instance=None)
    add_target(fs)
    add_endpoint(fs)
    add_frames(fs)
    fr = frames_sub.add_parser("reset", help="Clear frame selection")
    fr.set_defaults(instance=None)
    add_target(fr)
    add_endpoint(fr)
    add_frames(fr)

    storage = sub.add_parser("storage", help="Read a frame's storage")
    storage_sub = storage.add_subparsers(dest="storage_action", metavar="ACTION")
    sg = storage_sub.add_parser("get", help="Read the selected frame's storage")
    sg.add_argument(
        "--frame",
        metavar="PATTERN",
        help="URL pattern of the frame to read, selected for this read alone",
    )
    sg.set_defaults(instance=None)
    add_target(sg)
    add_endpoint(sg)
    add_frames(sg)

    screenshot = sub.add_parser("screenshot", help="Capture a page screenshot")
    screenshot.add_argument(
        "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
    )
    screenshot.add_argument(
        "--path", metavar="FILE", help="Write the PNG to a file instead of stdout"
    )
    screenshot.add_argument("--target", metavar="SPEC", help="Select the page target (index or id)")
    screenshot.add_argument(
        "--url", metavar="SUBSTRING", help="Select the page target by URL substring"
    )
    add_endpoint(screenshot)

    for verb in ("trace", "heap"):
        capture = sub.add_parser(verb, help=f"Capture a bounded {verb} to a file")
        capture.add_argument(
            "instance", nargs="?", metavar="INSTANCE", help="Instance (omit if only one)"
        )
        capture.add_argument("--out", required=True, metavar="FILE", help="Write the capture here")
        capture.add_argument(
            "--target", metavar="SPEC", help="Select the page target (1-based index or id)"
        )
        add_endpoint(capture)
        if verb == "trace":
            # `--steps` is the same runner as `run`, which carries --frames.
            # Without it a step list that reaches an interaction inside a
            # cross-origin iframe under `bt run --frames all` silently cannot
            # under `bt trace --steps`, and an OOPIF interaction is exactly
            # the case --steps exists to capture.
            add_frames(capture)
            capture.add_argument(
                "--duration",
                type=float,
                metavar="SECONDS",
                help="Record a plain window of this many seconds",
            )
            capture.add_argument(
                "--steps",
                metavar="FILE",
                help=(
                    "Run a Step List inside the capture; the only shape that reaches an interaction"
                ),
            )
            capture.add_argument(
                "--timeout",
                type=float,
                metavar="SECONDS",
                help="Bound the whole step run, as in `run`",
            )
            capture.add_argument(
                "--categories",
                action="append",
                metavar="LIST",
                help=(
                    "Replace the default DevTools category set; "
                    "use --categories=LIST when it starts with a dash"
                ),
            )

    screencast = sub.add_parser(
        "screencast", help="Capture a bounded screencast and write its frames"
    )
    screencast.add_argument(
        "--dir", dest="dir", metavar="DIR", help="Directory to write frames into"
    )
    screencast.add_argument(
        "--duration",
        type=float,
        default=curated_defaults.DEFAULT_SCREENCAST_DURATION_SECONDS,
        metavar="SECONDS",
        help="How long to capture for (default: 5)",
    )
    screencast.add_argument(
        "--format", dest="format", default="jpeg", metavar="FMT", help="jpeg or png (default: jpeg)"
    )
    screencast.add_argument(
        "--max-frames",
        type=int,
        default=curated_defaults.DEFAULT_SCREENCAST_MAX_FRAMES,
        metavar="N",
        help="Frame cap; reaching it ends the capture (default: 600)",
    )
    # `screencast start` / `screencast stop` were one verb pair that could not
    # work: the frame buffer is process-local, so the stop process never saw
    # the start process's frames (#99). Catching the old spelling here is what
    # turns "unrecognized arguments: start" into a message naming the new form.
    screencast.add_argument(
        "removed_action", nargs="?", metavar=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    screencast.set_defaults(instance=None)
    add_target(screencast)
    add_endpoint(screencast)


def add_dialog(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dialog",
        default=None,
        metavar="dismiss|accept[:TEXT]",
        help="Answer every JavaScript dialog (default: dismiss, even without this flag)",
    )


def _add_rfc05_verbs(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    for name, help_text in (
        ("navigate", "Navigate the page with an active dialog policy"),
        ("eval", "Evaluate JavaScript; throws fail with exit 1"),
        ("press", "Press and release a key with native default actions"),
        ("hover", "Move the native pointer over a snapshot UID"),
        ("type", "Insert text at the caret without key events"),
        ("wait-text", "Wait for a substring in rendered text"),
        ("network-get", "Fetch a response from the run or a bounded observation window"),
    ):
        parser = sub.add_parser(name, help=help_text)
        if name in {"navigate", "eval", "press", "type", "wait-text"}:
            parser.add_argument("operands", nargs="*", metavar="ARG")
            parser.set_defaults(instance=None)
        else:
            parser.add_argument("instance", nargs="?", metavar="INSTANCE")
        parser.add_argument("--target", metavar="SPEC")
        parser.add_argument(
            "--url",
            metavar="SUB",
            help=("Response URL substring" if name == "network-get" else "Page URL substring"),
        )
        add_endpoint(parser)
        add_frames(parser)
        add_dialog(parser)
        if name == "navigate":
            parser.add_argument(
                "--wait",
                choices=curated_checks.NAVIGATE_WAITS,
                default=curated_checks.WAIT_NONE,
                help=(
                    "Wait on the same session before returning: 'idle' as wait-idle "
                    "does, 'stable' as wait-stable does. Default 'none': return when "
                    "the navigation commits"
                ),
            )
        elif name == "eval":
            parser.add_argument("--await", dest="await_promise", action="store_true")
        elif name == "press":
            parser.add_argument("--modifiers", metavar="NAME[,NAME...]")
        elif name == "hover":
            parser.add_argument("--uid", metavar="UID")
        elif name == "type":
            parser.add_argument("--file", metavar="FILE")
        elif name == "wait-text":
            parser.add_argument(
                "--timeout-ms", type=int, default=curated_defaults.DEFAULT_WAIT_TIMEOUT_MS
            )
        else:
            parser.add_argument("--request-id", metavar="ID")
            parser.add_argument("--response-file", metavar="PATH")
            parser.add_argument("--duration", type=float, default=2.0, metavar="SECONDS")
            parser.add_argument("--reload", action="store_true", help="Reload in standalone mode")
