"""Packaging split: the default install is websockets-only and each heavy
dependency sits behind the extra RFC-01 assigns it (Question 4).

These assertions read ``pyproject.toml`` directly (the source of truth for the
dependency sets). They need no network and no optional dependency installed.

The last class pins what Phase 5 changed about the shipped package (#92): the
front's keyword and its two non-Python assets leave, the interstitial script
stays, and all three entry points survive.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

_PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def _metadata() -> dict:
    return tomllib.loads(_PYPROJECT.read_text())


def _requirement_names(specs: list[str]) -> set[str]:
    """Reduce PEP 508 specifiers to their bare distribution names.

    ``pillow[avif]>=10.0.0`` -> ``pillow``; ``websockets>=16.0`` ->
    ``websockets``. Extras and version markers are stripped so a test can assert
    which distributions a set pulls in without pinning exact versions.
    """
    names: set[str] = set()
    for spec in specs:
        head = spec.split(";", 1)[0].strip()
        for sep in ("[", ">", "<", "=", "!", "~", " "):
            head = head.split(sep, 1)[0]
        names.add(head.strip().lower())
    return names


class TestDefaultDependencySet:
    """The base package (``pip install browser-tools``) is websockets-only."""

    def test_default_dependencies_are_websockets_only(self) -> None:
        deps = _metadata()["project"]["dependencies"]
        assert _requirement_names(deps) == {"websockets"}

    def test_websockets_floor_is_at_least_16(self) -> None:
        # RFC-01 "Packaging": the floor is >=16.0, the higher of the two merged
        # projects' floors (the vendored core requires it).
        deps = _metadata()["project"]["dependencies"]
        websockets = next(d for d in deps if d.lower().startswith("websockets"))
        assert ">=16.0" in websockets.replace(" ", "")

    def test_default_set_carries_no_pillow(self) -> None:
        deps = _requirement_names(_metadata()["project"]["dependencies"])
        assert "pillow" not in deps


class TestExtras:
    """Each extra resolves to the dependencies RFC-01 Question 4 assigns it."""

    def _extras(self) -> dict[str, list[str]]:
        return _metadata()["project"]["optional-dependencies"]

    def test_profiling_extra_carries_pillow(self) -> None:
        assert _requirement_names(self._extras()["profiling"]) == {"pillow"}

    def test_all_extra_bundles_every_other_extra(self) -> None:
        extras = self._extras()
        all_names = _requirement_names(extras["all"])
        # `all` references the sibling extras by the project's own name.
        assert all_names == {"browser-tools"}
        combined = extras["all"][0].replace(" ", "")
        assert "profiling" in combined

    def test_the_camoufox_extra_and_its_dependencies_are_gone(self) -> None:
        # The engine was removed (#291): no extra, and nothing pulls the
        # browser or its aiohttp pin into any dependency set.
        metadata = _metadata()
        assert "camoufox" not in self._extras()
        every = [
            *metadata["project"]["dependencies"],
            *(spec for specs in self._extras().values() for spec in specs),
            *metadata["dependency-groups"]["dev"],
        ]
        assert not {"camoufox", "aiohttp"} & _requirement_names(every)


class TestPhase5Packaging:
    """What the MCP front deletion changed about the shipped package (#92)."""

    def test_the_mcp_keyword_is_gone(self) -> None:
        assert "mcp" not in _metadata()["project"]["keywords"]

    def test_package_data_keeps_js_and_drops_the_front_assets(self) -> None:
        """The Node session template and the attach script went with the front.

        ``GUIDE.txt`` joined them in #100: an installed wheel that does not
        carry the manual answers ``bt guide`` with nothing, and the manual is
        the only documentation an agent reads.
        """
        artifacts = _metadata()["tool"]["hatch"]["build"]["targets"]["wheel"]["artifacts"]
        assert "src/browser_tools/*.js" in artifacts
        assert "src/browser_tools/GUIDE.txt" in artifacts
        assert "src/browser_tools/*.mjs" not in artifacts
        assert "src/browser_tools/*.sh" not in artifacts
        # RFC-05 adds only the offline adapter, not the retired Node session.
        assert "src/browser_tools/_insights/*.mjs" in artifacts
        assert "!/src/browser_tools/_insights/node_modules/**" in artifacts

    def test_the_install_provides_bt_and_its_alias_only(self) -> None:
        # The profiler's own console script became the `cpu-profile` verb (#287).
        assert _metadata()["project"]["scripts"] == {
            "browser-tools": "browser_tools.cli:main",
            "bt": "browser_tools.cli:main",
        }

    def test_the_websockets_floor_is_unchanged(self) -> None:
        assert _metadata()["project"]["dependencies"] == ["websockets>=16.0"]

    def test_no_deleted_module_is_left_in_the_tree(self) -> None:
        """A stale file would ship even with no importer left to name it."""
        pkg = _PYPROJECT.parent / "src" / "browser_tools"
        gone = [
            "automation_backend.py",
            "browser_session.py",
            "browser_state.py",
            "camoufox_session.py",
            "chrome_config.py",
            "chrome_utils.py",
            "core/session.py",
            "daemon_client.py",
            "daemon_supervisor.py",
            "live_chrome.py",
            "page_selection.py",
            "persistent_browser.py",
            "persistent-session-template.mjs",
            "profile_catalog.py",
            "project_identity.py",
            "attach_chrome.sh",
            "session_layout.py",
            "session_reaper.py",
            "session_store.py",
        ]
        left = [name for name in gone if (pkg / name).exists()]
        assert left == [], f"deleted modules still on disk: {left}"

    def test_no_module_named_for_the_deleted_front_is_left_in_the_tree(self) -> None:
        """Every module the deleted front used is named ``mcp_*.py``.

        The front's own module names are not spelled out here, so this check
        covers them all and any one that comes back.
        """
        pkg = _PYPROJECT.parent / "src" / "browser_tools"
        left = sorted(p.name for p in pkg.glob("mcp_*.py"))
        assert left == [], f"deleted modules still on disk: {left}"


class TestTheVersionDoesNotDrift:
    """`__version__` read 0.1.0 while the package shipped 0.3.0.

    A hardcoded second copy has to be remembered at release time, and was
    not, through two releases. It now reads the installed distribution, and
    these tests pin that rather than pinning a number that would need the
    same remembering.
    """

    def test_it_matches_the_installed_distribution(self):
        from importlib import metadata

        import browser_tools

        assert browser_tools.__version__ == metadata.version("browser-tools")

    def test_it_matches_pyproject(self):
        """The installed editable build and the source of truth agree."""
        import tomllib
        from pathlib import Path

        import browser_tools

        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        declared = tomllib.loads(pyproject.read_text())["project"]["version"]
        assert browser_tools.__version__ == declared

    def test_it_is_not_the_stale_literal(self):
        import browser_tools

        assert browser_tools.__version__ != "0.1.0"
