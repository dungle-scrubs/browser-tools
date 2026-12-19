"""Exercise the supervisor's title observer against a competing page observer."""

from __future__ import annotations

import json

import pytest

from browser_tools import cli
from browser_tools.core.marker_scripts import build_title_script


@pytest.mark.parametrize("initial", ["Home", ""])
def test_notification_count_preserves_one_marker(
    curated_browser: str,
    capsys: pytest.CaptureFixture[str],
    initial: str,
) -> None:
    script = build_title_script(name="demo")
    source = """
    (async () => {
        document.title = INITIAL;
        SCRIPT
        const marked = document.title;
        let writes = 0;
        const page = new MutationObserver(() => {
            // Bound the old feedback loop so a regression cannot hang Chromium.
            if (!document.title.startsWith("(7) ") && ++writes < 8)
                document.title = "(7) " + document.title;
        });
        page.observe(document.head, {childList: true, subtree: true});
        document.title = "(7) " + marked;
        await new Promise(resolve => setTimeout(resolve, 0));
        page.disconnect();
        const counted = document.title;
        document.title = "Inbox";
        await new Promise(resolve => setTimeout(resolve, 0));
        return [marked, counted, document.title];
    })()
    """.replace("INITIAL", json.dumps(initial)).replace("SCRIPT", script)
    assert cli.main(["eval", source, "--await", "--endpoint", curated_browser]) == 0
    prefix = "🤖 demo \u2014 "
    marked = (prefix + initial).rstrip()
    assert json.loads(capsys.readouterr().out)["value"] == [
        marked,
        "(7) " + marked,
        prefix + "Inbox",
    ]
