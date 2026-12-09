"""The annotation omissions that predate the rule only shrink (#290).

Ruff's ANN rules require every parameter and return to be annotated, in
``src/`` and ``tests/``. Test modules written before the rules are excused
one by one under ``[tool.ruff.lint.per-file-ignores]`` in ``pyproject.toml``,
and Ruff then checks nothing about annotations in them. This module does:
``annotation_baseline.txt`` records how many omissions each excused module
had, and a module with more than its number fails, so a new unannotated
function is refused there too. A module with fewer fails as well, so the
numbers stay exact and an excuse that is no longer needed cannot stay.

The scan reads every module, not only the excused ones, and ignores ``noqa``
comments, ignore files and the project's own Ruff settings, so an omission
cannot hide behind a suppression either. Ruff's ANN rules leave the
implementation behind ``@overload`` declarations alone, so that one case has
its own check here. What the scan cannot stop is an edit that raises a
number or adds a line in the same change; like the docstring baseline and
the module-size ceilings, that edit is plain in review.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).parent / "annotation_baseline.txt"

#: The rules the excuse covers, as ``pyproject.toml`` selects them.
SELECTED = "ANN"
IGNORED = "ANN401"


def _lint_table() -> dict[str, object]:
    """The ``[tool.ruff.lint]`` table of ``pyproject.toml``.

    Returns:
        The table, with ``per-file-ignores`` mapping each excused path to the
        rules it is excused from.
    """
    document = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return document["tool"]["ruff"]["lint"]


def _baseline() -> dict[str, int]:
    """The recorded omissions: one ``<path> <count>`` line per excused module.

    Returns:
        Each excused module with its number of omissions.
    """
    recorded: dict[str, int] = {}
    for line in BASELINE.read_text(encoding="utf-8").splitlines():
        path, count = line.split()
        recorded[path] = int(count)
    return recorded


#: Vendored verbatim from chrome-agent and excluded from lint (pyproject.toml).
VENDORED = "src/browser_tools/core"


def _omissions() -> Counter[str]:
    """How many annotation omissions each module under ``src`` and ``tests`` has.

    Returns:
        The number of omissions per repository-relative path; a clean module
        is absent.
    """
    # --isolated reads no configuration, --ignore-noqa no suppression comment
    # and --no-respect-gitignore no ignore file, so none of them hides a
    # module or an omission.
    options = ["--isolated", "--ignore-noqa", "--no-respect-gitignore"]
    options += ["--select", SELECTED, "--ignore", IGNORED]
    report = ["--output-format=json", "--exit-zero", "--exclude", VENDORED]
    finished = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *options, *report, "src", "tests"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return Counter(
        Path(found["filename"]).resolve().relative_to(REPO_ROOT).as_posix()
        for found in json.loads(finished.stdout)
    )


def test_the_excused_modules_are_exactly_the_recorded_ones() -> None:
    table = _lint_table()
    assert "extend-per-file-ignores" not in table, (
        "pyproject.toml must not use extend-per-file-ignores: it would excuse a module "
        "this check does not see. Annotate the module instead."
    )
    excused = table["per-file-ignores"]
    assert isinstance(excused, dict)
    wrong = sorted(
        f"{path} = {rules}"
        for path, rules in excused.items()
        if not path.startswith("tests/") or rules != [SELECTED]
    )
    assert not wrong, (
        "pyproject.toml per-file-ignores excuses only test modules that predate the "
        f'annotation rule, each from ["{SELECTED}"] alone. Annotate the module instead '
        "of excusing it: " + "; ".join(wrong)
    )
    recorded = set(_baseline())
    unrecorded = sorted(set(excused) - recorded)
    unexcused = sorted(recorded - set(excused))
    assert not unrecorded and not unexcused, (
        "pyproject.toml per-file-ignores and tests/annotation_baseline.txt must list the "
        "same modules, and neither list takes a new one: annotate the module instead. "
        f"Excused but not recorded: {unrecorded}. Recorded but not excused: {unexcused}."
    )


def test_no_module_gains_an_omission_and_no_recorded_number_is_stale() -> None:
    recorded = _baseline()
    found = _omissions()
    more = sorted(
        f"{path} has {count}, recorded {recorded.get(path, 0)}"
        for path, count in found.items()
        if count > recorded.get(path, 0)
    )
    assert not more, (
        "function(s) without complete annotations (CONTRIBUTING.md, Code Style). In a "
        "module excused from Ruff's ANN rules, or behind a noqa comment, Ruff does not "
        "report them; this check does. Annotate every parameter and the return of the "
        "function you added; do not raise a number in tests/annotation_baseline.txt and "
        "do not add a line to it: " + "; ".join(more)
    )
    gone = sorted(path for path in recorded if not (REPO_ROOT / path).is_file())
    fewer = sorted(
        f"{path} has {found[path]}, recorded {count}"
        for path, count in recorded.items()
        if path not in gone and found[path] < count
    )
    assert not gone and not fewer, (
        "tests/annotation_baseline.txt is out of date. Lower each number to what the "
        "module has now; at 0, or when the module is gone, delete its line there and its "
        f"line in pyproject.toml per-file-ignores. Gone: {gone}. Fewer omissions: {fewer}."
    )


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether a function is an ``@overload`` declaration.

    Args:
        node: The function.

    Returns:
        True for ``@overload`` and ``@typing.overload``.
    """
    return any(
        (isinstance(d, ast.Name) and d.id == "overload")
        or (isinstance(d, ast.Attribute) and d.attr == "overload")
        for d in node.decorator_list
    )


def _unannotated_overload_implementations(source: str) -> list[str]:
    """The overload implementations in ``source`` that miss an annotation.

    Ruff's ANN rules skip the function that follows ``@overload``
    declarations of the same name. CONTRIBUTING.md asks for annotations on
    it like on any other, so it is checked here: every parameter but
    ``self`` and ``cls``, and the return.

    Args:
        source: A module's source text.

    Returns:
        ``<name> (line N): <what is missing>`` for each incomplete one.
    """
    problems: list[str] = []
    for scope in ast.walk(ast.parse(source)):
        if not isinstance(
            scope, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            continue
        functions = [
            node for node in scope.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        declared = {node.name for node in functions if _is_overload(node)}
        for node in functions:
            if node.name not in declared or _is_overload(node):
                continue
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            arguments += [star for star in (node.args.vararg, node.args.kwarg) if star]
            missing = [
                a.arg for a in arguments if a.annotation is None and a.arg not in ("self", "cls")
            ]
            if node.returns is None:
                missing.append("return")
            if missing:
                problems.append(f"{node.name} (line {node.lineno}): {', '.join(missing)}")
    return problems


def test_an_overload_implementation_is_annotated_like_any_function() -> None:
    declarations = (
        "from typing import overload\n"
        "@overload\ndef pick(x: int) -> int: ...\n"
        "@overload\ndef pick(x: str) -> str: ...\n"
    )
    bare = declarations + "def pick(x):\n    return x\n"
    typed = declarations + "def pick(x: int | str) -> int | str:\n    return x\n"
    assert _unannotated_overload_implementations(bare) == ["pick (line 6): x, return"]
    assert _unannotated_overload_implementations(typed) == []

    problems = sorted(
        f"{path.relative_to(REPO_ROOT).as_posix()}: {problem}"
        for base in ("src", "tests")
        for path in (REPO_ROOT / base).rglob("*.py")
        if not path.is_relative_to(REPO_ROOT / VENDORED)
        for problem in _unannotated_overload_implementations(path.read_text(encoding="utf-8"))
    )
    assert not problems, (
        "overload implementation(s) without complete annotations (CONTRIBUTING.md, Code "
        "Style). Ruff's ANN rules skip the function behind @overload declarations; "
        "annotate its parameters and its return: " + "; ".join(problems)
    )
