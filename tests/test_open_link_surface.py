"""The ``bt open-link`` surface: the manual, the step refusals, and the help.

The verb is documented or it does not exist: the manual must carry it, its
exclusion from Step Runs must be stated, and `trace --steps` must refuse it
before any step runs. Everything here is static or refused-before-contact;
the behavioral coverage lives in test_open_link.py.
"""

from __future__ import annotations

import argparse
import re
from typing import Any

import pytest

from browser_tools import cli
from browser_tools import manual as manual_module
from browser_tools.core import registry as core_registry
from browser_tools.step_list import StepListError
from browser_tools.step_list import validate as validate_steps


@pytest.fixture
def registry(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> str:
    """An isolated, empty registry the CLI reads through the environment.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Sets the registry environment variable.

    Returns:
        The isolated registry path.
    """
    path = str(tmp_path / "registry.json")
    monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", path)
    core_registry._save_registry({}, path)  # pyright: ignore[reportPrivateUsage]
    return path


class TestStepRunRefusal:
    def test_open_link_cannot_be_a_step(self, tmp_path: Any) -> None:
        with pytest.raises(StepListError, match="cannot be a step"):
            validate_steps(
                "open-link --link-fd 5 --origin https://link.example\n",
                registry_path=str(tmp_path / "registry.json"),
            )

    def test_a_run_refuses_open_link_before_any_step(
        self, registry: str, tmp_path: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        steps = tmp_path / "steps.txt"
        steps.write_text(
            "open-link --link-fd 5 --origin https://link.example\nsnapshot\n"
        )
        assert cli.main(["run", str(steps)]) == 2
        assert "cannot be a step" in capsys.readouterr().err

    def test_trace_steps_refuses_open_link_too(
        self, registry: str, tmp_path: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        steps = tmp_path / "steps.txt"
        steps.write_text("open-link --link-fd 5 --origin https://link.example\n")
        out = tmp_path / "trace.json"
        assert cli.main(["trace", "--steps", str(steps), "--out", str(out)]) == 2
        assert "cannot be a step" in capsys.readouterr().err
        assert not out.exists()


def _verb_phrases(parser: argparse.ArgumentParser, prefix: str = "") -> list[str]:
    """Every verb phrase the parser accepts, as the manual would spell it.

    Args:
        parser: The parser to walk.
        prefix: The verb phrase accumulated so far.

    Returns:
        Every verb phrase, including nested sub-actions.
    """
    phrases: list[str] = []
    for action in parser._actions:  # pyright: ignore[reportPrivateUsage]
        if not isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage]
            continue
        for name, subparser in action.choices.items():
            phrase = f"{prefix}{name}".strip()
            nested = _verb_phrases(subparser, prefix=f"{phrase} ")
            phrases.extend(nested or [phrase])
    return phrases


def _section() -> str:
    """The open-link section, from its heading to the next heading."""
    return manual_module.section(
        manual_module.guide_text(), "OPEN A LINK FROM A PRIVATE DESCRIPTOR"
    )


class TestGuideAndSurface:
    def test_the_verb_is_documented_in_the_manual(self) -> None:
        flat = re.sub(r"\s+", " ", manual_module.guide_text())
        assert "open-link" in _verb_phrases(cli.build_parser())
        assert "open-link [INSTANCE] --link-fd FD --origin ORIGIN" in flat

    def test_the_documented_default_matches_the_command(self) -> None:
        section = re.sub(r"\s+", " ", _section())
        assert "default 30000" in section

    def test_the_guarantee_is_stated_honestly(self) -> None:
        section = re.sub(r"\s+", " ", _section())
        assert "can still read the page" in section
        assert "was not sent again" in section
        assert "Nothing reads the tab's URL or title back" in section

    def test_the_step_run_exclusion_is_stated(self) -> None:
        section = re.sub(r"\s+", " ", _section())
        assert "is not a Step Run verb" in section

    def test_the_exclusion_list_names_the_verb(self) -> None:
        flat = re.sub(r"\s+", " ", manual_module.guide_text())
        assert "login, open-link, progress or run itself" in flat

    def test_the_section_is_listed_by_guide_sections(self) -> None:
        assert "OPEN A LINK FROM A PRIVATE DESCRIPTOR" in manual_module.section_titles(
            manual_module.guide_text()
        )
