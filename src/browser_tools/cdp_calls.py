"""One CDP call from a tool handler, and the errors it can end in.

``CDPHandler``'s tool methods send through :func:`cdp_call`, which turns a CDP
protocol failure and an unexpected exception into one :class:`CdpToolError`
carrying the tool's label, and read elements through :func:`eval_on_element`,
the single owner of the querySelector wrapper and its not-found contract.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


class ToolInvocationError(Exception):
    """Raised when a CDP-backed tool fails during execution.

    Wraps the underlying cause so callers get the original exception
    chain plus a tool-call-scoped context.
    """

    def __init__(self, method: str, cause: BaseException) -> None:
        super().__init__(f"{method}: {cause}")
        self.method = method
        self.cause = cause


class CdpToolError(Exception):
    """A CDP tool call failed; carries the label for the error response.

    ``str()`` yields ``"<label> failed"`` (unexpected) or
    ``"<label> failed: <cause>"`` (a wrapped CDP protocol failure), which
    ``call_tool``'s top-level handler turns into the matching ``make_error``
    text. Raised by :func:`cdp_call` so handlers stay linear.
    """

    def __init__(self, label: str, cause: BaseException | None = None) -> None:
        self.label = label
        self.cause = cause
        if cause is not None:
            super().__init__(f"{label} failed: {cause}")
        else:
            super().__init__(f"{label} failed")


def get_cdp_error_class() -> type[Exception]:
    """Import CDPError lazily.

    The import is deferred until a CDP call is actually attempted, so the
    module is imported only where it is used.
    """
    from .cdp_client import CDPError

    return CDPError


async def safe_cdp_send(
    cdp_client: Any, method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Send a CDP command, raising ToolInvocationError on failure.

    Args:
        cdp_client: Connected CDPClient.
        method: CDP method name.
        params: Optional parameters dict.

    Returns:
        Parsed result dict from CDP.

    Raises:
        ToolInvocationError: Wraps CDPError (expected CDP protocol
            failures) so callers can distinguish them from unexpected
            exceptions.
    """
    CDPError = get_cdp_error_class()
    try:
        if params is not None:
            return await cdp_client.send(method, params)
        return await cdp_client.send(method)
    except CDPError as exc:
        raise ToolInvocationError(method, exc) from exc


async def cdp_call(
    cdp_client: Any,
    method: str,
    params: dict[str, Any] | None,
    *,
    label: str,
) -> dict[str, Any]:
    """Send one CDP command, raising :class:`CdpToolError` on failure.

    Consolidates the error mapping that was duplicated in every handler:
    ``ToolInvocationError`` (an expected CDP protocol failure) and any
    unexpected exception both become a ``CdpToolError`` carrying ``label``.
    ``call_tool``'s top-level ``except`` turns it into the matching
    ``make_error`` text, so handlers stay linear with no per-call try/except.

    Args:
        cdp_client: Connected CDPClient.
        method: CDP method name.
        params: The method's parameters, or None to send none.
        label: The tool name the failure is reported under.

    Returns:
        Parsed result dict from CDP.

    Raises:
        CdpToolError: The call failed, expectedly or not.
    """
    try:
        if params is not None:
            return await safe_cdp_send(cdp_client, method, params)
        return await safe_cdp_send(cdp_client, method)
    except ToolInvocationError as exc:
        raise CdpToolError(label, exc.cause) from exc
    except Exception:
        logger.exception("Unexpected error in %s", label)
        raise CdpToolError(label) from None


@dataclass
class ElementEvalResult:
    """Result of evaluating a JS expression against a CSS-selected element.

    ``found`` is True only when the selector matched an element; ``value``
    holds the expression's return value, which may be None when the expression
    itself yields null (for example an absent attribute on a present element).
    Element-not-found is reported as ``found=False`` so callers never overload
    a null value to mean "missing element" - the bug that previously forced
    each handler to invent its own sentinel string.
    """

    found: bool
    value: Any


# The querySelector + not-found wrapper shared by every element-reading tool.
# Uses a namespaced ``__found__`` key so a returned object that happens to have
# a ``found`` field cannot be misread as the protocol envelope.
_ELEM_NOT_FOUND_JS = "return {__found__: false};"

# element_visible: evaluated against the matched element (``el``) via
# eval_on_element. A selector that matches nothing never reaches this - it is
# reported as found=False upstream - so the expression assumes a real element.
VISIBILITY_EXPR = """(function (el) {
    const style = window.getComputedStyle(el);
    if (style.display === 'none') return false;
    if (style.visibility === 'hidden') return false;
    if (parseFloat(style.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
})(el)"""


def element_eval_js(selector: str, expression: str) -> str:
    """Build the IIFE that resolves ``selector`` and evaluates ``expression``.

    ``expression`` runs with ``el`` bound to the matched element and may return
    any JSON-serializable value, including null.

    Args:
        selector: CSS selector string.
        expression: JS expression evaluated with ``el`` bound.

    Returns:
        The JavaScript source.
    """
    return f"""
    (() => {{
        const el = document.querySelector({selector!r});
        if (!el) {{ {_ELEM_NOT_FOUND_JS} }}
        return {{__found__: true, value: ({expression})}};
    }})()
    """


async def eval_on_element(
    cdp: Any, selector: str, expression: str, *, label: str
) -> ElementEvalResult:
    """Evaluate ``expression`` against the element matching ``selector``.

    Single owner of the querySelector wrapper, the Runtime.evaluate call, and
    the not-found contract. Before this, six handlers reimplemented the same
    idea in three incompatible styles: a None return, sentinel strings
    (``__ELEMENT_NOT_FOUND__`` / ``__ATTR_NULL__``), and inline JS returning
    ``false`` / ``0``. One interface here replaces all three.

    Args:
        cdp: Connected CDPClient.
        selector: CSS selector string.
        expression: JS expression evaluated with ``el`` bound to the matched
            element. May return any JSON-serializable value, including null.
        label: Error-mapping label forwarded to :func:`cdp_call`.

    Returns:
        ``ElementEvalResult`` with ``found=False`` when the selector matched
        nothing, otherwise ``found=True`` and the expression's value.

    Raises:
        CdpToolError: on CDP protocol failure (mapped by ``cdp_call``).
    """
    result = await cdp_call(
        cdp,
        "Runtime.evaluate",
        {"expression": element_eval_js(selector, expression), "returnByValue": True},
        label=label,
    )
    val = result.get("result", {}).get("value")
    if isinstance(val, dict) and val.get("__found__") is True:
        return ElementEvalResult(found=True, value=val.get("value"))
    return ElementEvalResult(found=False, value=None)
