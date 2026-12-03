"""No change adds an import cycle inside ``browser_tools``.

CONTRIBUTING.md forbids circular imports. A function-local import defers a
cycle to call time without removing it, and agents kept reaching for one: #201
(``onepassword_setup``), #195 (``idle``) and #249 (``identity``) each added a
cycle that way. Every import counts here, at any depth, except one under
``if TYPE_CHECKING:``, which never runs.

The cycles that predate this check are listed in :data:`KNOWN_CYCLES`. The list
only shrinks: a change may break a cycle, and must then narrow or delete its
entry, but no change may add a module to a cycle or join two of them.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "browser_tools"

#: The import cycles that predate this check, each as the modules of one
#: strongly connected component, named relative to ``browser_tools``.
KNOWN_CYCLES: tuple[frozenset[str], ...] = (
    frozenset({"core.launcher", "core.supervisor", "lifecycle", "task_lease"}),
    frozenset(
        {
            "captures",
            "cli",
            "curated",
            "events",
            "list_verbs",
            "login",
            "passthrough",
            "step_list",
            "step_run",
            "verb_args",
        }
    ),
)

_REMEDY = (
    "CONTRIBUTING.md forbids circular imports, and a function-local import only "
    "defers the cycle. Move what both modules need into a lower module that "
    "imports neither, and let an error cross the layer by translation at the "
    "boundary (catch the lower module's own error and raise the upper one). "
    "Never add to KNOWN_CYCLES in tests/test_import_cycles.py."
)


def _modules(package: Path) -> dict[str, Path]:
    """Map every module in a package to its source file.

    Args:
        package: The package directory, which holds ``__init__.py``.

    Returns:
        Dotted names relative to the package (``""`` for the package itself,
        ``"core"`` for a subpackage) mapped to their files.
    """
    found: dict[str, Path] = {}
    for path in package.rglob("*.py"):
        parts = list(path.relative_to(package).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        found[".".join(parts)] = path
    return found


def _is_type_checking(test: ast.expr) -> bool:
    """Whether an ``if`` test is ``TYPE_CHECKING`` or ``typing.TYPE_CHECKING``.

    Args:
        test: The ``if`` statement's condition.

    Returns:
        True when the guarded block runs only under a type checker.
    """
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _runtime_imports(node: ast.AST) -> Iterator[ast.Import | ast.ImportFrom]:
    """Yield every import that can run, at any depth, skipping type-only blocks.

    Args:
        node: The tree to walk, normally a parsed module.

    Yields:
        Each ``import`` and ``from ... import`` statement outside an
        ``if TYPE_CHECKING:`` block.
    """
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield node
        return
    if isinstance(node, ast.If) and _is_type_checking(node.test):
        children: list[ast.AST] = list(node.orelse)
    else:
        children = list(ast.iter_child_nodes(node))
    for child in children:
        yield from _runtime_imports(child)


def _targets(
    module: str, is_package: bool, node: ast.Import | ast.ImportFrom, modules: dict[str, Path]
) -> set[str]:
    """Resolve one import statement to the package modules it loads.

    Args:
        module: The importing module's name relative to the package.
        is_package: Whether the importing module is a package ``__init__``.
        node: The import statement.
        modules: Every module in the package, from :func:`_modules`.

    Returns:
        The names, relative to the package, of the modules the statement
        loads. Imports from outside the package resolve to nothing.
    """
    prefix = PACKAGE.name
    if isinstance(node, ast.Import):
        names = [alias.name for alias in node.names]
        return {
            name.removeprefix(prefix).lstrip(".")
            for name in names
            if (name == prefix or name.startswith(prefix + "."))
            and name.removeprefix(prefix).lstrip(".") in modules
        }
    if node.level:
        here = module.split(".") if module else []
        if not is_package:
            here = here[:-1]
        base = here[: len(here) - (node.level - 1)]
        source = ".".join(base + ([node.module] if node.module else []))
    elif node.module and (node.module == prefix or node.module.startswith(prefix + ".")):
        source = node.module.removeprefix(prefix).lstrip(".")
    else:
        return set()
    found = {source} if source in modules else set()
    for alias in node.names:
        child = f"{source}.{alias.name}" if source else alias.name
        if child in modules:
            found.add(child)
    return found


def import_edges(package: Path) -> dict[str, dict[str, list[str]]]:
    """Read which package module imports which, at any depth.

    Args:
        package: The package directory.

    Returns:
        For each module, the modules it imports mapped to where: one
        ``<file>:<line>`` entry per import statement.
    """
    modules = _modules(package)
    edges: dict[str, dict[str, list[str]]] = {name: {} for name in modules}
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = path.relative_to(package.parent.parent).as_posix()
        for node in _runtime_imports(tree):
            for target in _targets(name, path.name == "__init__.py", node, modules):
                if target != name:
                    edges[name].setdefault(target, []).append(f"{where}:{node.lineno}")
    return edges


def import_cycles(edges: dict[str, dict[str, list[str]]]) -> list[frozenset[str]]:
    """Find the strongly connected components with more than one module.

    Args:
        edges: The import graph from :func:`import_edges`.

    Returns:
        Each import cycle as the set of modules that reach one another.
    """
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[frozenset[str]] = []

    def visit(start: str) -> None:
        # Iterative Tarjan: each frame is a module and its unvisited targets.
        frames = [(start, iter(edges[start]))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while frames:
            module, targets = frames[-1]
            target = next(targets, None)
            if target is not None:
                if target not in index:
                    index[target] = low[target] = len(index)
                    stack.append(target)
                    on_stack.add(target)
                    frames.append((target, iter(edges[target])))
                elif target in on_stack:
                    low[module] = min(low[module], index[target])
                continue
            frames.pop()
            if frames:
                parent = frames[-1][0]
                low[parent] = min(low[parent], low[module])
            if low[module] == index[module]:
                component: set[str] = set()
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.add(member)
                    if member == module:
                        break
                if len(component) > 1:
                    cycles.append(frozenset(component))

    for module in edges:
        if module not in index:
            visit(module)
    return cycles


def _describe(cycle: frozenset[str], edges: dict[str, dict[str, list[str]]]) -> str:
    """List the imports that hold one cycle together.

    Args:
        cycle: The modules of one cycle.
        edges: The import graph from :func:`import_edges`.

    Returns:
        One line per import between two of the cycle's modules.
    """
    lines = [
        f"  {source} -> {target}  ({', '.join(where)})"
        for source in sorted(cycle)
        for target, where in sorted(edges[source].items())
        if target in cycle
    ]
    return "\n".join(lines)


def test_no_change_adds_an_import_cycle() -> None:
    """Every cycle in the package is one that predates this check, or part of one."""
    edges = import_edges(PACKAGE)
    new = [
        cycle
        for cycle in import_cycles(edges)
        if not any(cycle <= known for known in KNOWN_CYCLES)
    ]
    assert not new, "\n\n".join(
        f"New import cycle among {', '.join(sorted(cycle))}:\n{_describe(cycle, edges)}"
        for cycle in new
    ) + "\n\n" + _REMEDY


def test_the_known_cycles_list_only_shrinks() -> None:
    """Each listed cycle still exists exactly, so a broken one is struck off."""
    current = import_cycles(import_edges(PACKAGE))
    stale = [known for known in KNOWN_CYCLES if known not in current]
    assert not stale, "\n".join(
        f"KNOWN_CYCLES lists {', '.join(sorted(known))}, but the code now has "
        + (
            "; ".join(", ".join(sorted(cycle)) for cycle in current if cycle & known)
            or "no cycle among them"
        )
        + ". Narrow the entry to what remains, or delete it."
        for known in stale
    )


def test_the_scan_counts_function_local_imports_and_skips_type_only_ones(
    tmp_path: Path,
) -> None:
    """A cycle hidden in a function body is found; a ``TYPE_CHECKING`` one is not.

    Args:
        tmp_path: Where the seeded package is written.
    """
    package = tmp_path / "src" / PACKAGE.name
    (package / "core").mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "core" / "__init__.py").write_text("")
    (package / "upper.py").write_text("from . import lower\n")
    (package / "lower.py").write_text("def f():\n    from . import upper\n")
    (package / "typed.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from . import hint\n"
    )
    (package / "hint.py").write_text("from . import typed\n")
    (package / "core" / "deep.py").write_text("from ..upper import lower\n")
    edges = import_edges(package)
    assert edges["core.deep"] == {"upper": [f"src/{PACKAGE.name}/core/deep.py:1"]}
    assert import_cycles(edges) == [frozenset({"upper", "lower"})]
