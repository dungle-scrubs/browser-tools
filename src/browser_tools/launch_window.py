"""The window options of ``bt launch``: marking, and rendering while covered.

Chrome treats a window that is covered, or that sits on a workspace that is
not shown, as hidden. It pauses rendering there, ``IntersectionObserver``
reports nothing intersecting, lazy content never loads, and the CLI refuses
the window's input. An agent's window is usually in that state, because a
launch never takes the screen. A headed launch therefore starts Chrome with
the flags in :data:`BACKGROUND_RENDERING_FLAGS` (#282), and
``--background-throttling`` keeps Chrome's own behavior instead.

The flags do not help a tab that is not its window's selected tab, and a
headless browser has no covered window, so a headless launch gets none.

Like the Main Profile default in ``profiles``, the default is applied at the
CLI boundary: ``lifecycle.launch`` passes on exactly the browser arguments a
library caller gives it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

#: The Chrome flags a headed launch adds so a covered window keeps rendering.
BACKGROUND_RENDERING_FLAGS: tuple[str, ...] = (
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
)


def add_launch_options(launch: argparse.ArgumentParser) -> None:
    """Add the window options to the ``launch`` parser.

    Args:
        launch: The ``bt launch`` parser.
    """
    launch.add_argument(
        "--workspace", help="OmniWM workspace for the new window, by raw or display name"
    )
    launch.add_argument(
        "--new-window", action="store_true", help="Use a separate window even with background tabs"
    )
    launch.add_argument(
        "--no-window-border",
        action="store_true",
        help=(
            "Do not mark this window at all (no tab-title prefix, no border). To keep "
            "the title prefix and only hide the border, use: window-border off"
        ),
    )
    launch.add_argument(
        "--background-throttling",
        action="store_true",
        help=(
            "Let Chrome pause rendering and timers in a covered or hidden window, as "
            "Chrome does on its own. Without this flag a headed launch turns that "
            "throttling off, so a page keeps loading and accepts input while its "
            "window is behind others"
        ),
    )


def launch_browser_args(
    browser_args: list[str], *, headless: bool, background_throttling: bool
) -> list[str]:
    """The browser arguments a fresh launch starts Chrome with.

    Args:
        browser_args: The arguments the caller gave after ``--``.
        headless: Whether the launch is headless.
        background_throttling: Whether ``--background-throttling`` was given.

    Returns:
        ``browser_args``, preceded on a headed launch without
        ``--background-throttling`` by each flag in
        :data:`BACKGROUND_RENDERING_FLAGS` the caller did not already give.
    """
    if headless or background_throttling:
        return list(browser_args)
    defaults = [flag for flag in BACKGROUND_RENDERING_FLAGS if flag not in browser_args]
    return [*defaults, *browser_args]
