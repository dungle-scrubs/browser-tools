"""``bt guide`` prints the manual whole, one section of it, or its section titles (#283)."""

from __future__ import annotations

import pytest

from browser_tools import cli, manual
from browser_tools.usage import UsageError

SAMPLE = """\
a tool -- the manual

Preamble text that belongs to no section.


FIRST SECTION

  first body
  Indented HEADING-LIKE text is not a heading.


SECOND SECTION (WITH PUNCTUATION?)

  second body
"""


def guide(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(["guide", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_titles_are_the_unindented_lines_without_a_lowercase_letter() -> None:
    assert manual.section_titles(SAMPLE) == ["FIRST SECTION", "SECOND SECTION (WITH PUNCTUATION?)"]


def test_a_section_runs_from_its_heading_to_the_next_heading() -> None:
    assert manual.section(SAMPLE, "FIRST SECTION") == (
        "FIRST SECTION\n\n  first body\n  Indented HEADING-LIKE text is not a heading."
    )


def test_the_last_section_runs_to_the_end_of_the_manual() -> None:
    assert manual.section(SAMPLE, "SECOND SECTION (WITH PUNCTUATION?)") == (
        "SECOND SECTION (WITH PUNCTUATION?)\n\n  second body"
    )


def test_a_title_matches_whatever_its_letter_case_and_surrounding_space() -> None:
    assert manual.section(SAMPLE, "  first section ") == manual.section(SAMPLE, "FIRST SECTION")


def test_an_unknown_title_is_a_usage_error_that_lists_the_titles() -> None:
    with pytest.raises(UsageError) as raised:
        manual.section(SAMPLE, "FIRST")
    message = str(raised.value)
    assert "'FIRST'" in message
    assert "  FIRST SECTION\n  SECOND SECTION (WITH PUNCTUATION?)" in message


def test_bt_guide_alone_prints_the_whole_manual(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = guide(capsys)
    assert code == cli.EXIT_OK
    assert out == manual.guide_text() + "\n"


def test_bt_guide_sections_prints_every_title_one_per_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = guide(capsys, "--sections")
    assert code == cli.EXIT_OK
    titles = out.splitlines()
    assert titles == manual.section_titles(manual.guide_text())
    assert "SELECTING A PAGE" in titles
    assert "NEVER TAKE THE SCREEN" in titles
    assert len(titles) > 10


@pytest.mark.parametrize("title", manual.section_titles(manual.guide_text()))
def test_bt_guide_prints_each_section_alone(capsys: pytest.CaptureFixture[str], title: str) -> None:
    code, out, _ = guide(capsys, title)
    assert code == cli.EXIT_OK
    lines = out.splitlines()
    assert lines[0] == title
    assert len(lines) > 2
    assert [line for line in lines if line in manual.section_titles(manual.guide_text())] == [title]
    assert out.rstrip("\n") in manual.guide_text()


def test_the_sections_together_are_the_manual_after_its_preamble() -> None:
    text = manual.guide_text()
    titles = manual.section_titles(text)
    lines = text.splitlines()
    preamble = lines[: lines.index(titles[0])]
    sections = [line for title in titles for line in manual.section(text, title).splitlines()]
    assert [line for line in preamble + sections if line.strip()] == [
        line for line in lines if line.strip()
    ]


#: The manual's sections. A first-column line in capitals is a heading, so a
#: note written that way would silently become a section and split the one it
#: landed in. Adding a section means adding its title here.
SECTIONS = [
    "WHAT THIS IS FOR",
    "NAMING THE INSTANCE",
    "LIFECYCLE VERBS",
    "IDLE TIMEOUT",
    "CURATED VERBS",
    "RUNNING MANY STEPS IN ONE INVOCATION",
    "EVENT VERBS",
    "RAW PROTOCOL",
    "NO CURATED VERB? SEND THE PROTOCOL",
    "WHAT DOES NOT CARRY BETWEEN INVOCATIONS",
    "SELECTING A PAGE",
    "THE UID RULE",
    "NEVER TAKE THE SCREEN",
    "PROFILES AND LOGIN",
    "APPROVED LOGINS (1PASSWORD)",
    "OPEN A LINK FROM A PRIVATE DESCRIPTOR",
    "SHOW WHAT A SIGN-IN IS WAITING FOR",
    "EXTERNAL BROWSERS",
    "PERFORMANCE CAPTURES AND CPU PROFILING",
    "OUTPUT AND EXIT CODES",
]


def test_the_manual_has_exactly_its_known_sections() -> None:
    assert manual.section_titles(manual.guide_text()) == SECTIONS


def test_every_line_inside_a_section_is_a_heading_or_indented() -> None:
    lines = manual.guide_text().splitlines()
    body = lines[lines.index(SECTIONS[0]) :]
    stray = [line for line in body if line.strip() and line not in SECTIONS and line[0] != " "]
    assert stray == []


def test_bt_guide_ignores_the_letter_case_of_a_title(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = guide(capsys, "selecting a page")
    assert code == cli.EXIT_OK
    assert out.startswith("SELECTING A PAGE\n")
    assert "THE UID RULE" not in out


def test_bt_guide_with_an_unknown_title_exits_2_and_lists_the_titles(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = guide(capsys, "NO SUCH SECTION")
    assert code == cli.EXIT_USAGE
    assert out == ""
    assert "no section 'NO SUCH SECTION'" in err
    assert "  SELECTING A PAGE\n" in err


def test_a_title_with_sections_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = guide(capsys, "SELECTING A PAGE", "--sections")
    assert code == cli.EXIT_USAGE
    assert out == ""
    assert "not both" in err


def test_the_top_level_help_describes_driving_pages_as_well_as_lifecycle(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exited:
        cli.main(["--help"])
    assert exited.value.code == 0
    description = " ".join(capsys.readouterr().out.split())
    assert "Registry-backed browser lifecycle" not in description
    assert "drive its pages" in description
    assert "bt guide --sections" in description
