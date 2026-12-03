"""Read a CDPHandler tool envelope into text, or into the error it reports.

``tool_response`` is the envelope shape ``CDPHandler`` and the curated verbs
pass between themselves. These are the funnels every curated verb reads a
tool result through, so an envelope error becomes one ``LifecycleError``
(CLI exit 1) carrying exactly one ``error:`` prefix on the way to stderr.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .lifecycle import LifecycleError
from .tool_response import extract_text_items

if TYPE_CHECKING:
    from .cdp_handler import CDPHandler


def _envelope_text(resp: dict[str, Any]) -> tuple[str, bool]:
    """Read a tool response envelope into ``(text, is_error)``.

    Uses the canonical ``tool_response`` reader so every envelope shape the
    handler can return is honored. ``is_error`` reflects the envelope's
    ``isError`` flag, which the CLI front maps to exit code 1.
    """
    texts = extract_text_items(resp)
    text = "\n".join(texts)
    result = resp.get("result")
    is_error = isinstance(result, dict) and result.get("isError") is True
    return text, is_error


#: The envelope's own error prefix, which the CLI front replaces with its own.
_ENVELOPE_ERROR_PREFIX = "Error: "


def _reason(text: str) -> str:
    """The envelope's error text, without the prefix the CLI adds back.

    `tool_response.make_error` prefixes `Error: `, and `cli.py` prefixes
    `error: ` on the way to stderr. Together they printed
    `error: Error: E002: ...`. Only one prefix belongs to the CLI, and it is
    the CLI's.

    Stripped here rather than at the print, because this is where envelope
    text becomes an exception message and the message is what every caller
    then reads. A message that carries no prefix is returned unchanged, so
    the diagnostics that write their own wording are untouched.
    """
    return text[len(_ENVELOPE_ERROR_PREFIX) :] if text.startswith(_ENVELOPE_ERROR_PREFIX) else text


def tool_or_raise(handler: CDPHandler, name: str, arguments: dict[str, Any]) -> str:
    """Run a CDP tool through the handler; raise ``LifecycleError`` on tool error.

    Args:
        handler: The handler bound to the page.
        name: The CDP tool's name.
        arguments: The tool's arguments.

    Returns:
        The tool's text result.

    Raises:
        LifecycleError: The tool reported an error.
    """
    text, is_error = _envelope_text(handler.call_tool(name, arguments))
    if is_error:
        raise LifecycleError(_reason(text))
    return text


def native_or_raise(handler: CDPHandler, name: str, arguments: dict[str, Any]) -> str:
    """Run a native tool through the handler; raise ``LifecycleError`` on tool error.

    Args:
        handler: The handler bound to the page.
        name: The native tool's name.
        arguments: The tool's arguments.

    Returns:
        The tool's text result.

    Raises:
        LifecycleError: The tool reported an error.
    """
    text, is_error = _envelope_text(handler.call_native(name, arguments))
    if is_error:
        raise LifecycleError(_reason(text))
    return text
