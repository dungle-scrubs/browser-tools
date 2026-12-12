"""Docstrings name their arguments (CONTRIBUTING.md, Code Style).

CONTRIBUTING.md says docstrings follow Google style (Args/Returns/Raises).
Checks scoped to one change's modules (#195, #201) did not stop the next
change from repeating the omission elsewhere (#247's release review), so
this check covers every module under ``src/browser_tools`` and ``tests``.

Hundreds of docstrings written before the check lack the section. They are
listed in ``docstring_args_baseline.txt``, which only shrinks: a new
omission fails, and so does a listed one that has been fixed, so the list
stays exact.
"""

from __future__ import annotations

import ast
import functools
import inspect
from collections import Counter
from pathlib import Path

from browser_tools import type_input
from browser_tools.captures import TraceCapture
from browser_tools.cdp_handler import CDPHandler

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).parent / "docstring_args_baseline.txt"


def _modules() -> list[Path]:
    """Every first-party Python module the rule covers, sorted.

    Returns:
        The module paths.
    """
    return sorted(
        path
        for base in ("src/browser_tools", "tests")
        for path in (REPO_ROOT / base).rglob("*.py")
        if "__pycache__" not in path.parts
    )


def _documented_arguments(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """The arguments a docstring must name: all but ``self`` and ``cls``.

    Args:
        node: The function.

    Returns:
        The argument names.
    """
    arguments = node.args
    names = [a.arg for a in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)]
    names += [star.arg for star in (arguments.vararg, arguments.kwarg) if star is not None]
    return [name for name in names if name not in ("self", "cls")]


def _omissions_in(source: str, relative: str) -> dict[str, list[int]]:
    """Each function in one module whose docstring lacks an ``Args:`` section.

    Every statement is searched, so a function defined under ``if``, ``try``,
    ``with`` or a loop is checked like any other.

    Args:
        source: The module's source.
        relative: The module's path, for the keys.

    Returns:
        ``path::qualified name`` mapped to the lines it is defined on.
    """
    found: dict[str, list[int]] = {}

    def visit(parent: ast.AST, prefix: str) -> None:
        for node in ast.iter_child_nodes(parent):
            if isinstance(node, ast.ClassDef):
                visit(node, f"{prefix}{node.name}.")
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                docstring = ast.get_docstring(node)
                if docstring and _documented_arguments(node) and "Args:" not in docstring:
                    found.setdefault(f"{relative}::{prefix}{node.name}", []).append(node.lineno)
                visit(node, f"{prefix}{node.name}.")
            else:
                visit(node, prefix)

    visit(ast.parse(source), "")
    return found


@functools.cache
def _omissions() -> dict[str, list[int]]:
    """Each first-party function whose docstring lacks an ``Args:`` section.

    Returns:
        ``path::qualified name`` mapped to the lines it is defined on.
    """
    found: dict[str, list[int]] = {}
    for path in _modules():
        relative = path.relative_to(REPO_ROOT).as_posix()
        found.update(_omissions_in(path.read_text(encoding="utf-8"), relative))
    return found


def _baseline() -> Counter[str]:
    """The omissions written before this check, one per line.

    Returns:
        Each listed ``path::qualified name`` with how often it is listed.
    """
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    return Counter(line for line in lines if line and not line.startswith("#"))


def test_every_new_docstring_names_its_arguments() -> None:
    """A docstring on a function with arguments has an ``Args:`` section."""
    allowed = _baseline()
    new = [
        f"{key.split('::')[0]}:{lines[-1]} {key.split('::')[1]}"
        for key, lines in _omissions().items()
        if len(lines) > allowed[key]
    ]
    assert not new, (
        "docstring(s) without an Args: section (CONTRIBUTING.md: docstrings follow "
        "Google-style (Args/Returns/Raises)): "
        + "; ".join(new)
        + ". Add an Args: section naming each argument, with Returns: and Raises: "
        "where they apply. Do not add the function to "
        "tests/docstring_args_baseline.txt; that list only shrinks."
    )


def test_the_baseline_lists_only_remaining_omissions() -> None:
    """A fixed omission leaves the baseline, so the list only shrinks."""
    found = _omissions()
    stale = [key for key, count in _baseline().items() if len(found.get(key, [])) < count]
    assert not stale, (
        "tests/docstring_args_baseline.txt lists docstring(s) that now have an "
        "Args: section, or no longer exist: "
        + "; ".join(stale)
        + ". Delete those lines from the baseline."
    )


def test_a_function_under_a_conditional_is_checked_too() -> None:
    """A definition inside ``if``, ``try`` or a loop is not exempt."""
    source = (
        "if True:\n"
        "    def guarded(value):\n"
        '        """Do it."""\n'
        "try:\n"
        "    pass\n"
        "finally:\n"
        "    for _ in ():\n"
        "        def looped(value):\n"
        '            """Do it."""\n'
    )
    assert set(_omissions_in(source, "seeded.py")) == {
        "seeded.py::guarded",
        "seeded.py::looped",
    }


def test_wait_capture_and_input_document_results_and_failures() -> None:
    missing = [
        f"{function.__module__}.{function.__qualname__} {section}"
        for function in (CDPHandler.wait_idle, TraceCapture.finish, type_input.read)
        for section in ("Returns:", "Raises:")
        if section not in (inspect.getdoc(function) or "").splitlines()
    ]
    assert not missing, "Restore Google-style Returns: and Raises: sections for " + ", ".join(
        missing
    )
