"""A settings rule picks the launch profile from the directory name (#288).

``profiles_by_directory`` in ``settings.json`` maps a pattern on the name of
the directory a launch runs in to a Named Profile. The launches run through
the CLI entry point with the vendored launcher replaced (``browser_double``),
from a temporary directory, against a temporary settings file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from idle_fixtures import browser_double as browser_double
from idle_fixtures import registry as registry

from browser_tools import cli, lifecycle, manual, profile_reuse, profiles, user_settings
from browser_tools.usage import UsageError

if TYPE_CHECKING:
    from idle_fixtures import Launches

RULES = {"progression-*": "progression", "reviewsion-*": "reviewsion"}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # The settings file this test's launches read. It does not exist yet.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = user_settings.settings_path()
    path.parent.mkdir(parents=True)
    return path


def write_rules(settings: Path, rules: object) -> None:
    settings.write_text(json.dumps({user_settings.PROFILES_BY_DIRECTORY_KEY: rules}))


def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make a directory called ``name`` the working directory.

    Args:
        tmp_path: Holds the directory.
        monkeypatch: Changes the working directory for this test.
        name: The directory's name, which the rules match.
    """
    directory = tmp_path / name
    directory.mkdir()
    monkeypatch.chdir(directory)


def launch(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any], str]:
    """Run ``bt launch`` and read what it printed.

    Args:
        capsys: Reads stdout and stderr.
        *argv: The arguments after ``launch``.

    Returns:
        The exit code, the parsed launch document (empty when none was
        printed) and stderr.
    """
    capsys.readouterr()
    code = cli.main(["launch", *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else {}), captured.err


class TestProfileRules:
    def test_no_settings_file_means_no_rules(self, settings: Path) -> None:
        assert user_settings.profile_rules() == []

    def test_a_file_without_the_setting_means_no_rules(self, settings: Path) -> None:
        settings.write_text(json.dumps({"window_border": "off"}))
        assert user_settings.profile_rules() == []

    def test_rules_keep_the_order_of_the_file(self, settings: Path) -> None:
        write_rules(settings, {"b-*": "second", "a-*": "first", "*": "rest"})
        assert user_settings.profile_rules() == [
            ("b-*", "second"),
            ("a-*", "first"),
            ("*", "rest"),
        ]

    @pytest.mark.parametrize("text", ['{"profiles_by_directory": {"a-*": "a",}}', "[]", '"on"', ""])
    def test_a_file_that_is_not_a_json_object_is_a_usage_error(
        self, settings: Path, text: str
    ) -> None:
        # The border setting reads the same file as defaults; a rule may not
        # vanish that way.
        settings.write_text(text)
        assert user_settings.window_border_enabled() is True
        with pytest.raises(UsageError) as raised:
            user_settings.profile_rules()
        assert str(settings) in str(raised.value)
        assert "JSON object" in str(raised.value)

    @pytest.mark.parametrize(
        ("text", "key"),
        [
            ('{"profiles_by_directory": {"a-*": "a", "b-*": 3, "b-*": "b"}}', '"b-*"'),
            ('{"profiles_by_directory": {"a-*": "first", "b-*": "b", "a-*": "last"}}', '"a-*"'),
            (
                '{"profiles_by_directory": {"a-*": 3}, "profiles_by_directory": {}}',
                '"profiles_by_directory"',
            ),
        ],
    )
    def test_a_repeated_key_is_a_usage_error(self, settings: Path, text: str, key: str) -> None:
        # JSON would keep the last copy, which hides a malformed earlier one
        # and moves a pattern out of the order the file gives.
        settings.write_text(text)
        with pytest.raises(UsageError) as raised:
            user_settings.profile_rules()
        assert f"{settings}: the settings file repeats the key {key}." == str(raised.value)

    def test_an_empty_object_means_no_rules(self, settings: Path) -> None:
        write_rules(settings, {})
        assert user_settings.profile_rules() == []

    @pytest.mark.parametrize("rules", [["progression-*"], "progression", 3, True, None])
    def test_a_setting_that_is_not_an_object_is_a_usage_error(
        self, settings: Path, rules: object
    ) -> None:
        write_rules(settings, rules)
        with pytest.raises(UsageError) as raised:
            user_settings.profile_rules()
        message = str(raised.value)
        assert str(settings) in message
        assert "profiles_by_directory" in message
        assert json.dumps(rules) in message

    @pytest.mark.parametrize(
        ("rules", "entry"),
        [
            ({"ok-*": "ok", "progression-*": 3}, '"progression-*": 3'),
            ({"progression-*": None}, '"progression-*": null'),
            ({"progression-*": ["a"]}, '"progression-*": ["a"]'),
            ({"": "progression"}, '"": "progression"'),
        ],
    )
    def test_a_malformed_entry_is_a_usage_error_that_quotes_it(
        self, settings: Path, rules: object, entry: str
    ) -> None:
        write_rules(settings, rules)
        with pytest.raises(UsageError) as raised:
            user_settings.profile_rules()
        assert str(settings) in str(raised.value)
        assert entry in str(raised.value)


class TestDirectoryRule:
    def test_the_matching_rule_is_returned_with_what_it_matched(self, settings: Path) -> None:
        write_rules(settings, RULES)
        assert profiles.directory_rule("reviewsion-backend") == profiles.DirectoryRule(
            pattern="reviewsion-*", directory="reviewsion-backend", profile="reviewsion"
        )

    def test_the_first_matching_rule_in_file_order_wins(self, settings: Path) -> None:
        write_rules(settings, {"progression-web": "web", "progression-*": "progression"})
        rule = profiles.directory_rule("progression-web")
        assert rule is not None
        assert (rule.pattern, rule.profile) == ("progression-web", "web")

    @pytest.mark.parametrize("directory", ["browser-tools", "progression", "Progression-web"])
    def test_a_directory_no_rule_matches_has_no_rule(self, settings: Path, directory: str) -> None:
        write_rules(settings, RULES)
        assert profiles.directory_rule(directory) is None

    def test_the_directory_defaults_to_the_working_directory(
        self, settings: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_rules(settings, RULES)
        stand_in(tmp_path, monkeypatch, "progression-web")
        rule = profiles.directory_rule()
        assert rule is not None
        assert rule.directory == "progression-web"

    @pytest.mark.parametrize("directory", ["progression-web", "elsewhere"])
    def test_a_rule_whose_profile_name_is_invalid_is_a_usage_error(
        self, settings: Path, directory: str
    ) -> None:
        # Reported from every directory, not only one the bad rule matches.
        write_rules(settings, {"progression-*": "progression", "docs-*": "../docs"})
        with pytest.raises(UsageError) as raised:
            profiles.directory_rule(directory)
        message = str(raised.value)
        assert str(settings) in message
        assert '"docs-*": "../docs"' in message


class TestResolveLaunchProfile:
    RULE = profiles.DirectoryRule(
        pattern="progression-*", directory="progression-web", profile="progression"
    )

    def test_a_rule_replaces_the_main_profile(self) -> None:
        resolved = profiles.resolve_launch_profile(
            engine="chrome", headless=False, profile=None, temp=False, rule=self.RULE
        )
        assert resolved == "progression"

    @pytest.mark.parametrize(
        ("asked", "expected"),
        [
            ({"engine": "chrome", "headless": False, "profile": "work", "temp": False}, "work"),
            ({"engine": "chrome", "headless": False, "profile": None, "temp": True}, None),
            ({"engine": "chrome", "headless": True, "profile": None, "temp": False}, None),
            ({"engine": "camoufox", "headless": False, "profile": None, "temp": False}, None),
        ],
    )
    def test_a_rule_never_overrides_what_the_launch_asked_for(
        self, asked: dict[str, Any], expected: str | None
    ) -> None:
        assert profiles.resolve_launch_profile(**asked, rule=self.RULE) == expected

    @pytest.mark.parametrize(
        "asked",
        [
            {"engine": "chrome", "headless": False, "profile": "work", "temp": False},
            {"engine": "chrome", "headless": False, "profile": None, "temp": True},
            {"engine": "chrome", "headless": True, "profile": None, "temp": False},
            {"engine": "camoufox", "headless": False, "profile": None, "temp": False},
        ],
    )
    def test_a_launch_that_cannot_use_a_rule_reads_none(
        self, settings: Path, asked: dict[str, Any]
    ) -> None:
        # Not even a malformed rule: such a launch never consults them.
        write_rules(settings, {"*": 3})
        assert profiles.launch_directory_rule(**asked) is None


class TestLaunch:
    @pytest.fixture(autouse=True)
    def _in_progression_web(
        self, settings: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Every launch here runs in a directory called progression-web.
        write_rules(settings, RULES)
        stand_in(tmp_path, monkeypatch, "progression-web")

    def test_a_launch_opens_the_profile_its_directory_maps_to(
        self, registry: str, browser_double: Launches, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, document, err = launch(capsys)

        assert code == cli.EXIT_OK, err
        assert document["profile"] == "progression"
        assert document["profile_rule"] == {
            "pattern": "progression-*",
            "directory": "progression-web",
            "profile": "progression",
        }
        assert len(browser_double) == 1

    def test_a_directory_no_rule_matches_opens_main(
        self,
        registry: str,
        browser_double: Launches,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        stand_in(tmp_path, monkeypatch, "browser-tools")

        code, document, err = launch(capsys)

        assert code == cli.EXIT_OK, err
        assert document["profile"] == "main"
        assert "profile_rule" not in document

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            (["--profile", "work"], "work"),
            (["--temp"], None),
            (["--headless"], None),
            (["--headless", "--temp"], None),
        ],
    )
    def test_the_launch_flags_override_every_rule(
        self,
        registry: str,
        browser_double: Launches,
        capsys: pytest.CaptureFixture[str],
        argv: list[str],
        expected: str | None,
    ) -> None:
        code, document, err = launch(capsys, *argv)

        assert code == cli.EXIT_OK, err
        assert document["profile"] == expected
        assert "profile_rule" not in document

    def test_a_second_launch_reuses_the_holder_and_still_shows_the_rule(
        self,
        registry: str,
        browser_double: Launches,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        settings: Path,
        tmp_path: Path,
    ) -> None:
        # The second launch runs elsewhere, under another rule for the same
        # profile, so its rule can be told from the holder's.
        write_rules(settings, {"progression-*": "progression", "prog-*": "progression"})
        monkeypatch.setattr(lifecycle, "instance_is_live", lambda instance: True)
        monkeypatch.setattr(profile_reuse, "_open_window", lambda port, url: "A" * 32)
        _, first, _ = launch(capsys, "--name", "first")
        stand_in(tmp_path, monkeypatch, "prog-api")

        code, second, err = launch(capsys, "--name", "second")

        assert code == cli.EXIT_OK, err
        assert second["reused"] is True
        assert second["name"] == first["name"]
        assert first["profile_rule"]["pattern"] == "progression-*"
        assert second["profile_rule"] == {
            "pattern": "prog-*",
            "directory": "prog-api",
            "profile": "progression",
        }
        assert len(browser_double) == 1

        # A reuse that names the profile reports no rule, and neither the
        # registry nor status keeps one.
        code, third, err = launch(capsys, "--profile", "progression")
        assert code == cli.EXIT_OK, err
        assert third["reused"] is True
        assert "profile_rule" not in third
        assert "profile_rule" not in Path(registry).read_text()
        assert cli.main(["status"]) == cli.EXIT_OK
        assert "profile_rule" not in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("rules", "entry"),
        [
            ({"progression-*": 3}, '"progression-*": 3'),
            ({"reviewsion-*": "not a name"}, '"reviewsion-*": "not a name"'),
            (["progression-*"], '["progression-*"]'),
        ],
    )
    def test_a_malformed_rule_exits_2_before_any_launch(
        self,
        settings: Path,
        registry: str,
        browser_double: Launches,
        capsys: pytest.CaptureFixture[str],
        rules: object,
        entry: str,
    ) -> None:
        write_rules(settings, rules)

        code, document, err = launch(capsys)

        assert code == cli.EXIT_USAGE
        assert document == {}
        assert str(settings) in err
        assert entry in err
        assert len(browser_double) == 0

    def test_a_malformed_rule_does_not_stop_a_launch_that_ignores_rules(
        self,
        settings: Path,
        registry: str,
        browser_double: Launches,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        write_rules(settings, {"progression-*": 3})

        code, document, err = launch(capsys, "--headless")

        assert code == cli.EXIT_OK, err
        assert document["profile"] is None


def test_the_manual_documents_the_setting() -> None:
    profiles_section = " ".join(manual.section(manual.guide_text(), "PROFILES AND LOGIN").split())
    for phrase in (
        "profiles_by_directory",
        '"progression-*": "progression"',
        "matched against the directory's own name",
        "The first rule that matches",
        '"profile_rule"',
        "--profile NAME and --temp override every rule",
        "(exit 2)",
    ):
        assert phrase in profiles_section
