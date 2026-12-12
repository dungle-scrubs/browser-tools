"""CDP sends and error mapping for semantic waits and frame storage."""

from __future__ import annotations

import logging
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
    the handler's loop runner logs and reports.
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
    cdp_client: Any,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Send a CDP command, raising ToolInvocationError on failure.

    Args:
        cdp_client: Connected CDPClient.
        method: CDP method name.
        params: Optional parameters dict.
        timeout: Transport deadline in seconds, or the client's default.

    Returns:
        Parsed result dict from CDP.

    Raises:
        ToolInvocationError: Wraps CDPError (expected CDP protocol
            failures) so callers can distinguish them from unexpected
            exceptions.
    """
    CDPError = get_cdp_error_class()
    try:
        if timeout is not None:
            return await cdp_client.send(method, params, timeout=timeout)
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
    timeout: float | None = None,
) -> dict[str, Any]:
    """Send one CDP command, raising :class:`CdpToolError` on failure.

    Consolidates the error mapping that was duplicated in every handler:
    ``ToolInvocationError`` (an expected CDP protocol failure) and any
    unexpected exception both become a ``CdpToolError`` carrying ``label``.
    The loop runner logs and reports that error.

    Args:
        cdp_client: Connected CDPClient.
        method: CDP method name.
        params: The method's parameters, or None to send none.
        label: The tool name the failure is reported under.
        timeout: Maximum seconds to wait for the reply.

    Returns:
        Parsed result dict from CDP.

    Raises:
        CdpToolError: The call failed, expectedly or not.
    """
    try:
        return await safe_cdp_send(cdp_client, method, params, timeout=timeout)
    except ToolInvocationError as exc:
        raise CdpToolError(label, exc.cause) from exc
    except Exception:
        logger.exception("Unexpected error in %s", label)
        raise CdpToolError(label) from None
