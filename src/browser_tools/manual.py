"""The Manual: what ``bt guide`` prints, whole or one section at a time.

The manual is content, not code. It lives in ``GUIDE.txt`` beside this module
and ships as package data, so an installed wheel carries it. At its length a
string literal would make every wording change a diff against a code module,
and the file is the thing an editor can wrap and an agent can read directly.

A section is everything from one heading to the next. A heading is a line that
starts in the first column and has no lowercase letter, such as
``SELECTING A PAGE``; the text above the first heading belongs to no section.
``bt guide TITLE`` prints one section, so a caller that needs one part of the
manual does not have to print all of it (#283).
"""

from __future__ import annotations

from importlib import resources
from typing import TYPE_CHECKING

from .usage import UsageError

if TYPE_CHECKING:
    import argparse

#: The manual's filename, beside this module. ``tests/test_guide.py`` reads it
#: too, and the completeness check runs against whatever it holds.
GUIDE_FILENAME = "GUIDE.txt"


def guide_text() -> str:
    """The bundled agent manual, read from ``GUIDE.txt`` beside this module."""
    return resources.files(__package__).joinpath(GUIDE_FILENAME).read_text(encoding="utf-8")


def add_guide_arguments(guide: argparse.ArgumentParser) -> None:
    """Add the section arguments to the ``guide`` parser.

    Args:
        guide: The ``bt guide`` parser.
    """
    guide.add_argument(
        "section",
        nargs="?",
        metavar="SECTION",
        help=(
            "Print only the section with this title, such as 'SELECTING A PAGE'. "
            "Letter case is ignored. Without a title, guide prints the whole manual"
        ),
    )
    guide.add_argument(
        "--sections",
        action="store_true",
        help="Print the section titles, one per line, and nothing else",
    )


def _is_heading(line: str) -> bool:
    """Whether a manual line is a section heading.

    Args:
        line: One line of the manual, without its line ending.

    Returns:
        True for a line that starts in the first column, has a letter and has
        no lowercase letter.
    """
    return (
        bool(line)
        and not line[0].isspace()
        and any(char.isalpha() for char in line)
        and line == line.upper()
    )


def section_titles(text: str) -> list[str]:
    """The manual's section titles, in the order they appear.

    Args:
        text: The manual.

    Returns:
        Each heading line.
    """
    return [line for line in text.splitlines() if _is_heading(line)]


def section(text: str, title: str) -> str:
    """One section of the manual, from its heading to the next heading.

    Args:
        text: The manual.
        title: The section's title. Letter case and surrounding space are
            ignored.

    Returns:
        The section, heading included, without trailing blank lines.

    Raises:
        UsageError: No section has that title (exit 2). The message lists the
            titles.
    """
    wanted = title.strip().upper()
    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if _is_heading(line) and line == wanted),
        None,
    )
    if start is None:
        titles = "\n".join(f"  {known}" for known in section_titles(text))
        raise UsageError(f"the manual has no section {title!r}. Its sections are:\n{titles}")
    end = next(
        (index for index in range(start + 1, len(lines)) if _is_heading(lines[index])),
        len(lines),
    )
    return "\n".join(lines[start:end]).rstrip()


def render(args: argparse.Namespace) -> str:
    """What ``bt guide`` prints for a parsed command line.

    Args:
        args: The parsed ``bt guide`` command line.

    Returns:
        The section titles, one section, or the whole manual.

    Raises:
        UsageError: A section title was given with ``--sections``, or no
            section has the given title (exit 2).
    """
    text = guide_text()
    if args.sections:
        if args.section is not None:
            raise UsageError("guide takes a SECTION or --sections, not both")
        return "\n".join(section_titles(text))
    if args.section is not None:
        return section(text, args.section)
    return text
