"""The list of modules excused from the annotation rule only shrinks (#290).

Ruff's ANN rules require every parameter and return to be annotated, in
``src/`` and ``tests/``. Test modules written before the rules are excused
one by one under ``[tool.ruff.lint.per-file-ignores]`` in ``pyproject.toml``.
Ruff does not report an excuse that is no longer needed, so this module does:
a listed module that is clean or gone fails, and so does a longer list.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: How many modules may be excused. It only goes down: lower it with each
#: line deleted from the list.
CEILING = 84

#: The rules the excuse covers, as ``pyproject.toml`` selects them.
SELECTED = "ANN"
IGNORED = "ANN401"


def _excused() -> dict[str, list[str]]:
    """The per-file ignores of ``pyproject.toml``.

    Returns:
        Each listed path with the rules it is excused from.
    """
    document = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return document["tool"]["ruff"]["lint"]["per-file-ignores"]


def _modules_with_omissions(paths: list[str]) -> set[str]:
    """The modules among ``paths`` that still break the annotation rule.

    Args:
        paths: Repository-relative module paths that exist.

    Returns:
        The paths Ruff reports at least one omission in.
    """
    if not paths:
        return set()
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
    return {
        Path(found["filename"]).resolve().relative_to(REPO_ROOT).as_posix()
        for found in json.loads(finished.stdout)
    }


def test_only_test_modules_are_excused_and_only_from_the_annotation_rule() -> None:
    wrong = sorted(
        f"{path} = {rules}"
        for path, rules in _excused().items()
        if not path.startswith("tests/") or rules != [SELECTED]
    )
    assert not wrong, (
        "pyproject.toml per-file-ignores excuses only test modules that predate the "
        f'annotation rule, each from ["{SELECTED}"] alone. Annotate the module instead '
        "of excusing it: " + "; ".join(wrong)
    )


def test_every_excused_module_still_needs_its_excuse() -> None:
    excused = sorted(_excused())
    gone = [path for path in excused if not (REPO_ROOT / path).is_file()]
    present = [path for path in excused if path not in gone]
    clean = sorted(set(present) - _modules_with_omissions(present))
    assert not gone and not clean, (
        "pyproject.toml per-file-ignores lists a module that no longer needs it. "
        f"Delete its line and lower CEILING in tests/test_lint_baseline.py. Gone: {gone}. "
        f"Fully annotated: {clean}."
    )


def test_the_list_of_excused_modules_does_not_grow() -> None:
    count = len(_excused())
    assert count <= CEILING, (
        f"pyproject.toml per-file-ignores excuses {count} modules and the ceiling is "
        f"{CEILING}. The list only shrinks: annotate the new module instead of listing it."
    )
    assert count == CEILING, (
        f"pyproject.toml per-file-ignores excuses {count} modules, under the ceiling of "
        f"{CEILING}. Lower CEILING in tests/test_lint_baseline.py to {count}."
    )
