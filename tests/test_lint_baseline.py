"""The annotation omissions that predate the rule only shrink (#290).

Ruff's ANN rules require every parameter and return to be annotated, in
``src/`` and ``tests/``. Test modules written before the rules are excused
one by one under ``[tool.ruff.lint.per-file-ignores]`` in ``pyproject.toml``,
and Ruff then checks nothing about annotations in them. This module does:
``annotation_baseline.txt`` records how many omissions each excused module
had, and a module with more than its number fails, so a new unannotated
function is refused there too. A module with fewer fails as well, so the
numbers stay exact and an excuse that is no longer needed cannot stay.
"""

from __future__ import annotations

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


def _omissions(paths: list[str]) -> Counter[str]:
    """How many annotation omissions Ruff finds in each of ``paths`` today.

    Args:
        paths: Repository-relative module paths that exist.

    Returns:
        The number of omissions per path; a clean module is absent.
    """
    if not paths:
        return Counter()
    # --isolated reads no configuration, so the excuses do not hide anything.
    options = ["--isolated", "--select", SELECTED, "--ignore", IGNORED]
    report = ["--output-format=json", "--exit-zero"]
    finished = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *options, *report, *paths],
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


def test_no_excused_module_gains_an_omission_or_keeps_a_stale_number() -> None:
    recorded = _baseline()
    gone = sorted(path for path in recorded if not (REPO_ROOT / path).is_file())
    found = _omissions([path for path in recorded if path not in gone])
    more = sorted(
        f"{path} has {found[path]}, recorded {count}"
        for path, count in recorded.items()
        if found[path] > count
    )
    assert not more, (
        "new function(s) without complete annotations in a module that is excused from "
        "Ruff's ANN rules (CONTRIBUTING.md, Code Style). Annotate every parameter and the "
        "return of the function you added; do not raise the number in "
        "tests/annotation_baseline.txt: " + "; ".join(more)
    )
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
