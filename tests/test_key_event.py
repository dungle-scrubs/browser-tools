"""``press`` key events: the key table and the modifier mask."""

from __future__ import annotations

import pytest

from browser_tools.curated_runtime import key_event


@pytest.mark.parametrize(
    "key",
    [
        "Enter",
        "Tab",
        "Escape",
        "Backspace",
        "Delete",
        "ArrowLeft",
        "ArrowRight",
        "ArrowUp",
        "ArrowDown",
        "Home",
        "End",
        "PageUp",
        "PageDown",
        *[f"F{i}" for i in range(1, 13)],
        "a",
        "A",
        "1",
        "!",
        " ",
        "é",
    ],
)
def test_press_key_table_carries_default_action_fields(key: str) -> None:
    event, _ = key_event(key, None)
    assert {"code", "windowsVirtualKeyCode", "nativeVirtualKeyCode", "text"} <= event.keys()
    if key == "Enter":
        assert event["text"] == "\r" and event["windowsVirtualKeyCode"] == 13
    if len(key) == 1:
        assert event["text"] == key


def test_press_modifier_mask_and_duplicate_names() -> None:
    event, names = key_event("a", "Control,Shift,Control")
    assert event["modifiers"] == 10
    assert names == ["Control", "Shift"]
    assert event["text"] == ""
