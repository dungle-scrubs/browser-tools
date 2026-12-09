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


def _overload_names(tree: ast.Module) -> set[str]:
    """The bare names ``overload`` is imported under anywhere in a module.

    Ruff follows imports, so ``from typing import overload as declared``
    makes ``@declared`` an overload declaration. Any module is taken as the
    source: blanking a decorator that only resembles the real one makes Ruff
    check its function as an ordinary one, which costs nothing.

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


def _without_overload_decorators(source: str) -> tuple[str, str] | None:
    """A module's source, and the same source without its overload decorators.

    Both texts are written back from the syntax tree, so they differ only
    in the decorators and no layout of the original can break the edit.

    Args:
        source: A module's source text.

    Returns:
        The two texts, or None when the module has no ``@overload``
        decorator (``@typing.overload`` and import aliases included).
    """
    tree = ast.parse(source)
    names = _overload_names(tree)
    before = ast.unparse(tree)
    removed = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        kept = [
            decorator
            for decorator in node.decorator_list
            if not (
                (isinstance(decorator, ast.Name) and decorator.id in names)
                or (isinstance(decorator, ast.Attribute) and decorator.attr == "overload")
            )
        ]
        removed |= len(kept) != len(node.decorator_list)
        node.decorator_list = kept
    return (before, ast.unparse(tree)) if removed else None


def _annotation_findings(source: str) -> Counter[str]:
    """What Ruff's ANN rules report for one source text, suppressions ignored.

    Args:
        source: A module's source text.

    Returns:
        How often each ``<code> <message>`` is reported.
    """
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--ignore-noqa",
            "--select",
            SELECTED,
            "--ignore",
            IGNORED,
            "--output-format=json",
            "--exit-zero",
            "--stdin-filename",
            "module.py",
            "-",
        ],
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return Counter(f"{item['code']} {item['message']}" for item in json.loads(completed.stdout))


def _omissions_behind_overloads(source: str) -> list[str]:
    """The omissions Ruff does not report because of ``@overload``.

    Ruff's ANN rules skip the implementation that follows ``@overload``
    declarations of the same name. CONTRIBUTING.md asks for annotations on
    it like on any other function. So Ruff is asked twice, once about the
    module and once about the module without its overload decorators, where
    the implementation is an ordinary function: what only the second answer
    holds is what the decorators hid. Ruff decides what a receiver is and
    which function pairs with which, so this check cannot disagree with it.

    Args:
        source: A module's source text.

    Returns:
        ``<code> <message>`` for each hidden omission, sorted. The message
        gives the function or the argument by name.
    """
    texts = _without_overload_decorators(source)
    if texts is None:
        return []
    before, after = texts
    hidden = _annotation_findings(after) - _annotation_findings(before)
    return sorted(hidden.elements())


def _overloaded(imports: str, decorator: str, implementation: str, indent: str = "") -> str:
    """Source for two overload declarations of ``pick`` and its implementation.

    Args:
        imports: The import lines, each ending in a newline.
        decorator: How the declarations spell the decorators, after ``@``;
            several are separated by a space.
        implementation: The ``def`` line of the implementation, with its
            own decorators before it.
        indent: What to put before each line after the imports.

    Returns:
        The module source.
    """
    decorators = [f"@{name}" for name in decorator.split()]
    lines = [
        *decorators,
        "def pick(x: int) -> int: ...",
        *decorators,
        "def pick(x: str) -> str: ...",
        *implementation.split("\n"),
        "    return x",
    ]
    return imports + "".join(f"{indent}{line}\n" for line in lines)


_IN_A_CLASS = "from typing import overload\nclass C:\n"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            _overloaded("from typing import overload\n", "overload", "def pick(x):"),
            ["ANN001", "ANN201"],
        ),
        # Ruff follows an import alias, a module alias and typing_extensions.
        (
            _overloaded("from typing import overload as ov\n", "ov", "def pick(x: int):"),
            ["ANN201"],
        ),
        (_overloaded("import typing as t\n", "t.overload", "def pick(x) -> int:"), ["ANN001"]),
        (
            _overloaded(
                "from typing_extensions import overload\n", "overload", "def pick(*x, **y):"
            ),
            ["ANN002", "ANN003", "ANN201"],
        ),
        # Declarations in a block still pair with an implementation after it.
        (
            "from typing import TYPE_CHECKING, overload\n"
            "if TYPE_CHECKING:\n"
            "    @overload\n    def pick(x: int) -> int: ...\n"
            "    @overload\n    def pick(x: str) -> str: ...\n"
            "def pick(x):\n    return x\n",
            ["ANN001", "ANN201"],
        ),
        # A plain function's parameter called self is a parameter like any other.
        (
            _overloaded("from typing import overload\n", "overload", "def pick(self) -> int:"),
            ["ANN001"],
        ),
        # A method's receiver needs no annotation; its other parameters do.
        (_overloaded(_IN_A_CLASS, "overload", "def pick(self, x):", "    "), ["ANN001", "ANN201"]),
        # A static method has no receiver, however the decorator is spelled.
        (
            _overloaded(
                "import builtins\n" + _IN_A_CLASS,
                "overload builtins.staticmethod",
                "@builtins.staticmethod\ndef pick(x) -> int:",
                "    ",
            ),
            ["ANN001"],
        ),
        (
            _overloaded(
                _IN_A_CLASS,
                "overload staticmethod",
                "@staticmethod\ndef pick(x: int | str) -> int | str:",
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
        # No layout of the module defeats the check: a line separator that
        # only str.splitlines counts, and a decorator in parentheses.
        (
            'TEXT = "a\x85b"\n'
            + _overloaded("from typing import overload\n", "overload", "def pick(x) -> int:"),
            ["ANN001"],
        ),
        (
            _overloaded("from typing import overload\n", "(overload)", "def pick(x: int | str):"),
            ["ANN201"],
        ),
        # Without an overload there is nothing hidden, whatever else is missing.
        ("def pick(x):\n    return x\n", []),
    ],
)
def test_an_omission_behind_an_overload_is_reported(source: str, expected: list[str]) -> None:
    codes = [problem.split()[0] for problem in _omissions_behind_overloads(source)]
    assert codes == expected


def test_an_overload_implementation_is_annotated_like_any_function() -> None:
    problems = sorted(
        f"{path.relative_to(REPO_ROOT).as_posix()}: {problem}"
        for base in ("src", "tests")
        for path in (REPO_ROOT / base).rglob("*.py")
        if not path.is_relative_to(REPO_ROOT / VENDORED)
        # The word is in every spelling of the decorator, so a module without
        # it is not parsed. The codec drops a byte order mark, which the
        # parser refuses in text.
        if "overload" in (source := path.read_text(encoding="utf-8-sig"))
        for problem in _omissions_behind_overloads(source)
    )
    assert not problems, (
        "overload implementation(s) without complete annotations (CONTRIBUTING.md, Code "
        "Style). Ruff's ANN rules skip the function behind @overload declarations; "
        "annotate its parameters and its return: " + "; ".join(problems)
    )
