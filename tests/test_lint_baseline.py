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

import pytest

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


_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _overload_names(tree: ast.Module) -> set[str]:
    """The bare names ``overload`` is imported under anywhere in a module.

    Ruff follows imports, so ``from typing import overload as declared``
    makes ``@declared`` an overload declaration. Any module is taken as the
    source: a name that only resembles the real one gets its implementation
    checked twice, by Ruff and here, which costs nothing.

    Args:
        tree: The parsed module.

    Returns:
        ``overload`` and every alias an import gives it.
    """
    names = {"overload"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(a.asname for a in node.names if a.name == "overload" and a.asname)
    return names


def _is_overload(node: _Function, names: set[str]) -> bool:
    """Whether a function is an overload declaration.

    Args:
        node: The function.
        names: What :func:`_overload_names` returned for its module.

    Returns:
        True for a decorator that is one of ``names``, or an attribute named
        ``overload`` on anything (``typing.overload``, ``t.overload``).
    """
    return any(
        (isinstance(d, ast.Name) and d.id in names)
        or (isinstance(d, ast.Attribute) and d.attr == "overload")
        for d in node.decorator_list
    )


def _receiver(scope: ast.AST, node: _Function) -> ast.arg | None:
    """The parameter of a method that needs no annotation, if it has one.

    Args:
        scope: The node whose body holds the function.
        node: The function.

    Returns:
        The first positional parameter of a function defined in a class body
        and not marked ``@staticmethod``; None for every other function, so
        a plain function's parameter called ``self`` is checked.
    """
    static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list)
    positional = [*node.args.posonlyargs, *node.args.args]
    if not isinstance(scope, ast.ClassDef) or static or not positional:
        return None
    return positional[0]


def _functions_in_scope(scope: ast.AST) -> list[_Function]:
    """The functions defined in one scope, in any block of it.

    Ruff pairs an implementation with declarations by scope, not by block:
    declarations under ``if TYPE_CHECKING:`` count for an implementation
    after the block. So this looks inside ``if``, ``try``, ``with`` and loop
    bodies, and stops at each function or class it meets: what those define
    belongs to their own scope.

    Args:
        scope: A module, class or function.

    Returns:
        Its functions, in source order.
    """
    found: list[_Function] = []
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop(0)
        if isinstance(node, _Function):
            found.append(node)
        elif not isinstance(node, ast.ClassDef | ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))
    return sorted(found, key=lambda node: node.lineno)


def _unannotated_overload_implementations(source: str) -> list[str]:
    """The overload implementations in ``source`` that miss an annotation.

    Ruff's ANN rules skip the function that follows ``@overload``
    declarations of the same name. CONTRIBUTING.md asks for annotations on
    it like on any other, so it is checked here: every parameter but a
    method's receiver, and the return. Every undecorated function that
    shares a scope and a name with a declaration is checked, which is at
    least what Ruff skips.

    Args:
        source: A module's source text.

    Returns:
        ``<name> (line N): <what is missing>`` for each incomplete one.
    """
    tree = ast.parse(source)
    names = _overload_names(tree)
    problems: list[str] = []
    for scope in ast.walk(tree):
        if not isinstance(scope, ast.Module | ast.ClassDef | _Function):
            continue
        functions = _functions_in_scope(scope)
        declared = {node.name for node in functions if _is_overload(node, names)}
        for node in functions:
            if node.name not in declared or _is_overload(node, names):
                continue
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            arguments += [star for star in (node.args.vararg, node.args.kwarg) if star]
            receiver = _receiver(scope, node)
            missing = [a.arg for a in arguments if a.annotation is None and a is not receiver]
            if node.returns is None:
                missing.append("return")
            if missing:
                problems.append(f"{node.name} (line {node.lineno}): {', '.join(missing)}")
    return problems


def _overloaded(imports: str, decorator: str, implementation: str, indent: str = "") -> str:
    """Source for two overload declarations of ``pick`` and its implementation.

    Args:
        imports: The import lines, each ending in a newline.
        decorator: How the declarations spell the decorator, after ``@``.
        implementation: The ``def`` line of the implementation.
        indent: What to put before each line after the imports.

    Returns:
        The module source.
    """
    lines = [
        f"@{decorator}",
        "def pick(x: int) -> int: ...",
        f"@{decorator}",
        "def pick(x: str) -> str: ...",
        implementation,
        "    return x",
    ]
    return imports + "".join(f"{indent}{line}\n" for line in lines)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (_overloaded("from typing import overload\n", "overload", "def pick(x):"), ["x, return"]),
        (_overloaded("from typing import overload as ov\n", "ov", "def pick(x: int):"), ["return"]),
        (_overloaded("import typing as t\n", "t.overload", "def pick(x) -> int:"), ["x"]),
        (
            _overloaded(
                "from typing_extensions import overload\n", "overload", "def pick(*x, **y):"
            ),
            ["x, y, return"],
        ),
        # Declarations in a block still pair with an implementation after it.
        (
            "from typing import TYPE_CHECKING, overload\n"
            "if TYPE_CHECKING:\n"
            "    @overload\n    def pick(x: int) -> int: ...\n"
            "    @overload\n    def pick(x: str) -> str: ...\n"
            "def pick(x):\n    return x\n",
            ["x, return"],
        ),
        # A plain function's parameter called self is a parameter like any other.
        (
            _overloaded("from typing import overload\n", "overload", "def pick(self) -> int:"),
            ["self"],
        ),
        # A method's receiver needs none; a static method has no receiver.
        (
            _overloaded(
                "from typing import overload\nclass C:\n", "overload", "def pick(self, x):", "    "
            ),
            ["x, return"],
        ),
        (
            _overloaded(
                "from typing import overload\nclass C:\n",
                "overload",
                "@staticmethod\n    def pick(x: int) -> int:",
                "    ",
            ),
            [],
        ),
        (
            _overloaded(
                "from typing import overload\n", "overload", "def pick(x: int | str) -> int | str:"
            ),
            [],
        ),
    ],
)
def test_an_incomplete_overload_implementation_is_reported(
    source: str, expected: list[str]
) -> None:
    found = [problem.split(": ", 1)[1] for problem in _unannotated_overload_implementations(source)]
    assert found == expected


def test_an_overload_implementation_is_annotated_like_any_function() -> None:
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
