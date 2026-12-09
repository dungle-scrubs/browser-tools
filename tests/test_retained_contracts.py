"""Pin the response envelopes still used by the native action dispatcher."""

from __future__ import annotations

from typing import Any

from browser_tools import tool_response
from browser_tools.tool_response import extract_text_items


class TestToolResponseBuilders:
    """Pin the three builder functions and extract_text_items shapes."""

    def test_error_response(self) -> None:
        assert tool_response.error_response("boom") == {
            "result": {"content": [{"type": "text", "text": "boom"}], "isError": True}
        }

    def test_make_text(self) -> None:
        assert tool_response.make_text("hi") == {
            "jsonrpc": "2.0",
            "result": {"content": [{"type": "text", "text": "hi"}]},
            "id": 0,
        }

    def test_make_error(self) -> None:
        assert tool_response.make_error("oops") == {
            "jsonrpc": "2.0",
            "result": {"content": [{"type": "text", "text": "Error: oops"}], "isError": True},
            "id": 0,
        }

    def test_extract_bare_legacy(self) -> None:
        resp: dict[str, Any] = {
            "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
        }
        assert extract_text_items(resp) == ["a", "b"]

    def test_extract_bare_wrapper(self) -> None:
        resp = {"result": {"content": [{"type": "text", "text": "wrapped"}]}}
        assert extract_text_items(resp) == ["wrapped"]

    def test_extract_jsonrpc_framed(self) -> None:
        resp = {
            "jsonrpc": "2.0",
            "result": {"content": [{"type": "text", "text": "framed"}]},
            "id": 7,
        }
        assert extract_text_items(resp) == ["framed"]

    def test_extract_empty_when_no_content(self) -> None:
        assert extract_text_items({}) == []
        assert extract_text_items({"result": {}}) == []

    def test_extract_ignores_non_text(self) -> None:
        resp = {
            "result": {
                "content": [{"type": "image", "data": "abc"}, {"type": "text", "text": "ok"}]
            }
        }
        assert extract_text_items(resp) == ["ok"]
