"""Engine adapters that turn a live browser into a ``PageCapture``.

An *engine* is anything that can run a corpus page and report a
:class:`~parity_comparison.PageCapture`. Phase 2 adds the native-snapshot
engine here and captures it as the candidate against a baseline taken from
another engine; the comparison operator (``parity_comparison``) does the rest.

This module ships one working engine, :class:`AriaSnapshotEngine`, which drives
any session exposing the ``call_tool`` interface (``PlaywrightChromiumSession``
in ``live_chromium``). Its snapshot input is Playwright's ARIA-snapshot YAML, a documented
format; :func:`parse_aria_snapshot` parses it and is unit-tested independently
of any browser. Only :meth:`AriaSnapshotEngine.capture` needs a live browser,
so unit tests exercise the parser and the operator while the live path stays
behind the ``parity`` marker.

UID model for this engine: the ARIA path assigns no stable UID, so a UID is
modeled as the CSS id selector of an interactive element (``#email``) and its
target as a stable DOM-tree path for the element that selector resolves to.
Two engines that resolve the same UID to the same DOM path agree; the shared
DOM-path normalization is what makes the resolution comparable across
sessions. The native engine plugs in by normalizing its own UID -> backend
node the same way.
"""

from __future__ import annotations

import os
import re
from typing import Any, Protocol, runtime_checkable

from parity_comparison import PageCapture, SnapshotNode
from parity_corpus import CORPUS, CorpusPage

from browser_tools.lifecycle import CHROME_BINARY_ENV_VAR
from browser_tools.native_interaction import (
    DOM_RESOLVE_NODE,
    RUNTIME_CALL_FUNCTION_ON,
)
from browser_tools.native_snapshot import NativeSnapshotReader

# A line in Playwright ARIA-snapshot YAML:
#   <indent>- role "name" [attr=val]: value
# name, the attribute block, and the trailing value are each optional.
_ARIA_LINE = re.compile(
    r"""^\s*-\s+
        (?P<role>[A-Za-z][\w-]*)          # role token
        (?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?  # optional quoted accessible name
        (?P<attrs>(?:\s+\[[^\]]*\])*)?     # optional [attr] / [attr=val] blocks
        (?::\s*(?P<value>.*\S)?)?          # optional ": value"; trailing ":" alone is allowed
        \s*$""",
    re.VERBOSE,
)


def parse_aria_snapshot(tree: str) -> list[SnapshotNode]:
    """Parse Playwright ARIA-snapshot YAML into snapshot nodes.

    Property lines (``- /url: ...``) are skipped: they describe a node, they
    are not nodes. A trailing ``:`` with no value marks a node that has
    children and yields ``value=None``.

    Args:
        tree: The ARIA-snapshot text, one node per line.

    Returns:
        The nodes in document order. The operator ignores order, but keeping it
        makes captures readable and diffs stable.
    """
    nodes: list[SnapshotNode] = []
    for raw in tree.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        stripped = line.lstrip()
        # Property lines start with "- /" (e.g. "- /url: ...") and are not nodes.
        if stripped.startswith("- /"):
            continue
        match = _ARIA_LINE.match(line)
        if match is None:
            continue
        role = match.group("role")
        name = match.group("name")
        value = match.group("value")
        if name is not None:
            name = name.replace('\\"', '"').replace("\\\\", "\\")
        nodes.append(SnapshotNode(role=role, name=name or "", value=value))
    return nodes


# JS that returns a stable DOM-tree path for one element. Used both to key and
# to resolve UID targets, so two engines normalize element identity the same way.
_DOM_PATH_FN = """
(el) => {
  const parts = [];
  let node = el;
  while (node && node.nodeType === 1 && node.tagName.toLowerCase() !== 'html') {
    let part = node.tagName.toLowerCase();
    if (node.id) { part += '#' + node.id; parts.unshift(part); break; }
    const parent = node.parentNode;
    if (parent) {
      const siblings = Array.from(parent.children).filter(c => c.tagName === node.tagName);
      if (siblings.length > 1) part += ':nth-of-type(' + (siblings.indexOf(node) + 1) + ')';
    }
    parts.unshift(part);
    node = node.parentNode;
  }
  return parts.join('>');
}
"""

# JS that returns { "#id": domPath } for every interactive element with an id.
_UID_TARGETS_SCRIPT = f"""
(() => {{
  const domPath = {_DOM_PATH_FN};
  const out = {{}};
  const els = document.querySelectorAll('a[id], button[id], input[id], select[id], textarea[id]');
  for (const el of els) out['#' + el.id] = domPath(el);
  return out;
}})()
"""

# callFunctionOn body run with ``this`` bound to a resolved element: returns the
# element's id (or null) and its stable DOM path. Used by the native
# interaction engine to normalize a UID's *resolved backend node* to the same
# DOM path the JS UID-targets script computes, so the two are comparable.
# Same interactive tag set as ``_UID_TARGETS_SCRIPT`` so the resolved native
# targets are keyed and filtered identically to the baseline.
_INTERACTIVE_SELECTOR = "a[id], button[id], input[id], select[id], textarea[id]"

_BACKEND_TARGET_FN = f"""
function() {{
  const domPath = {_DOM_PATH_FN};
  const el = this;
  if (!el || el.nodeType !== 1) return null;
  const interactive = el.matches('{_INTERACTIVE_SELECTOR}');
  return {{ id: el.id || null, path: domPath(el), interactive: interactive }};
}}
"""

# JS that settles the page: waits for load, then a beat past the dynamic
# fixture's own deferred timeout, so post-paint content is present at capture.
_SETTLE_SCRIPT = """
new Promise((resolve) => {
  const done = () => setTimeout(() => resolve(true), 300);
  if (document.readyState === 'complete') done();
  else window.addEventListener('load', done, { once: true });
})
"""


@runtime_checkable
class ParityEngine(Protocol):
    """Anything that can capture a corpus page as a ``PageCapture``."""

    name: str

    def capture(self, page: CorpusPage) -> PageCapture:  # pragma: no cover - protocol
        ...


class ToolSession(Protocol):
    """The subset of a session the engine uses (``PlaywrightChromiumSession`` fits)."""

    def call_tool(  # pragma: no cover - protocol
        self, tool: str, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        ...


class AriaSnapshotEngine:
    """Capture a corpus page via a Playwright ARIA-snapshot session.

    This is a live engine: :meth:`capture` navigates a real browser. Construct
    it with any object exposing ``call_tool`` (``live_chromium.PlaywrightChromiumSession``).
    """

    name = "aria-snapshot"

    def __init__(self, session: ToolSession) -> None:
        self._session = session

    def _evaluate(self, script: str) -> Any:
        result = self._session.call_tool("evaluate", {"script": script})
        if "error" in result:
            raise RuntimeError(f"evaluate failed: {result['error']}")
        return result["result"]["value"]

    def capture(self, page: CorpusPage) -> PageCapture:
        """Navigate to ``page`` and capture its snapshot, UID targets, and text."""
        nav = self._session.call_tool("navigate", {"url": page.file_url()})
        if "error" in nav:
            raise RuntimeError(f"navigate failed: {nav['error']}")

        # Settle so dynamic / post-paint content is present before capture.
        self._evaluate(_SETTLE_SCRIPT)

        snap = self._session.call_tool("snapshot", {})
        if "error" in snap:
            raise RuntimeError(f"snapshot failed: {snap['error']}")
        tree = snap["result"]["tree"]
        nodes = tuple(parse_aria_snapshot(tree if isinstance(tree, str) else str(tree)))

        uid_targets = self._evaluate(_UID_TARGETS_SCRIPT) or {}
        text = self._evaluate("document.body.innerText")

        return PageCapture(
            page_id=page.page_id,
            url=page.file_url(),
            nodes=nodes,
            uid_targets={str(k): str(v) for k, v in dict(uid_targets).items()},
            text=str(text),
        )


class NativeCdpSession(Protocol):
    """The subset of a live Chromium+CDP session the native engine drives.

    A concrete adapter (``tests/parity/live_chromium.py``) drives Playwright
    Chromium: ``navigate`` does ``page.goto``, ``get_full_ax_tree`` sends
    ``Accessibility.getFullAXTree`` over a CDP session, ``evaluate`` runs JS.
    """

    def navigate(self, url: str) -> None:  # pragma: no cover - protocol
        ...

    def get_full_ax_tree(self) -> dict[str, Any]:  # pragma: no cover - protocol
        ...

    def get_stitched_ax_tree(self) -> dict[str, Any]:  # pragma: no cover - protocol
        ...

    def evaluate(self, script: str) -> Any:  # pragma: no cover - protocol
        ...

    def cdp_send(  # pragma: no cover - protocol
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        ...


class NativeSnapshotEngine:
    """Capture a corpus page via the native CDP Accessibility-domain read path.

    This is the Phase 2 candidate engine (ticket #39). It builds the node set
    from :class:`~browser_tools.native_snapshot.NativeSnapshotReader` over a real
    ``Accessibility.getFullAXTree``, assigning the module's stable UIDs. It is a
    live engine: :meth:`capture` navigates a real Chromium via CDP.

    Text and UID targets are computed with the *same* JS the ARIA engine uses
    (``document.body.innerText`` and :data:`_UID_TARGETS_SCRIPT`), so those two
    parity dimensions are directly comparable across engines and the operator's
    signal is isolated to the snapshot node set -- exactly the surface the
    native rebuild changes. The node set carries each node's native UID and
    backend node for debugging; only ``(role, name, value)`` enters node-set
    equality (see ``parity_comparison``).
    """

    name = "native-cdp"

    def __init__(self, session: NativeCdpSession) -> None:
        self._session = session
        self._reader = NativeSnapshotReader()

    def _doc_token(self) -> str:
        """The live document's token, which every UID this capture mints carries."""
        from browser_tools.native_snapshot import doc_token_from_frame

        frame_tree = self._session.cdp_send("Page.getFrameTree", {})
        return doc_token_from_frame(frame_tree.get("frameTree", {}).get("frame", {}))

    def capture(self, page: CorpusPage) -> PageCapture:
        """Navigate to ``page`` and capture its native snapshot, UIDs, and text."""
        self._session.navigate(page.file_url())
        # A navigation invalidates any prior snapshot's UIDs, matching the
        # module's stability contract before the fresh snapshot is taken.
        self._reader.note_navigation()

        # Settle so dynamic / post-paint content is present before capture.
        self._session.evaluate(_SETTLE_SCRIPT)

        ax_result = self._session.get_stitched_ax_tree()
        snapshot = self._reader.build(ax_result, doc_token=self._doc_token())
        nodes = tuple(
            SnapshotNode(
                role=node.role,
                name=node.name,
                value=node.value,
                uid=node.uid,
                backend_node=(
                    str(node.backend_node_id) if node.backend_node_id is not None else None
                ),
            )
            for node in snapshot.visible_nodes()
        )

        uid_targets = self._session.evaluate(_UID_TARGETS_SCRIPT) or {}
        text = self._session.evaluate("document.body.innerText")

        return PageCapture(
            page_id=page.page_id,
            url=page.file_url(),
            nodes=nodes,
            uid_targets={str(k): str(v) for k, v in dict(uid_targets).items()},
            text=str(text),
        )


class NativeInteractionEngine:
    """Capture a corpus page's UID targets via the native *interaction* path.

    Ticket #40. Where :class:`NativeSnapshotEngine` computes ``uid_targets`` by
    a JS ``querySelectorAll`` (isolating the node-set signal for #39), this
    engine computes them the way ``click`` / ``fill`` actually resolve a UID:
    take each interactive accessibility node's stable native UID, read its
    backend DOM node (#39's binding), then resolve that backend node to its DOM
    element and path over CDP (``DOM.resolveNode`` + ``Runtime.callFunctionOn``)
    -- the same resolution the real interaction performs before dispatching.

    The result is keyed by the element's ``#id`` (as the ARIA/Node baseline is),
    so #41 can compare native UID resolution against the Node baseline under the
    operator's ``uid_target`` dimension: agreement means a native UID resolves
    to the same DOM node a Node-engine click/fill would.

    The node set and text are captured exactly as :class:`NativeSnapshotEngine`
    does, so this engine is a drop-in candidate for the whole operator.
    """

    name = "native-interaction"

    def __init__(self, session: NativeCdpSession) -> None:
        self._session = session
        self._reader = NativeSnapshotReader()

    def _resolve_backend_target(self, backend_node_id: int) -> dict[str, Any] | None:
        """Resolve a backend DOM node to ``{id, path}`` over CDP, or None."""
        resolved = self._session.cdp_send(DOM_RESOLVE_NODE, {"backendNodeId": backend_node_id})
        object_id = resolved.get("object", {}).get("objectId")
        if not object_id:
            return None
        call = self._session.cdp_send(
            RUNTIME_CALL_FUNCTION_ON,
            {
                "objectId": object_id,
                "functionDeclaration": _BACKEND_TARGET_FN,
                "returnByValue": True,
            },
        )
        value = call.get("result", {}).get("value")
        return value if isinstance(value, dict) else None

    def _doc_token(self) -> str:
        """The live document's token, which every UID this capture mints carries."""
        from browser_tools.native_snapshot import doc_token_from_frame

        frame_tree = self._session.cdp_send("Page.getFrameTree", {})
        return doc_token_from_frame(frame_tree.get("frameTree", {}).get("frame", {}))

    def capture(self, page: CorpusPage) -> PageCapture:
        """Navigate to ``page`` and capture its snapshot and native UID targets."""
        self._session.navigate(page.file_url())
        self._reader.note_navigation()
        self._session.evaluate(_SETTLE_SCRIPT)

        ax_result = self._session.get_stitched_ax_tree()
        snapshot = self._reader.build(ax_result, doc_token=self._doc_token())
        nodes = tuple(
            SnapshotNode(
                role=node.role,
                name=node.name,
                value=node.value,
                uid=node.uid,
                backend_node=(
                    str(node.backend_node_id) if node.backend_node_id is not None else None
                ),
            )
            for node in snapshot.visible_nodes()
        )

        # UID resolution through the native path: native UID -> backend node ->
        # DOM element/path, keyed by the element id for cross-engine comparison.
        uid_targets: dict[str, str] = {}
        for node in snapshot.visible_nodes():
            if node.backend_node_id is None:
                continue
            target = self._resolve_backend_target(node.backend_node_id)
            if target and target.get("id") and target.get("interactive"):
                uid_targets["#" + str(target["id"])] = str(target["path"])

        text = self._session.evaluate("document.body.innerText")

        return PageCapture(
            page_id=page.page_id,
            url=page.file_url(),
            nodes=nodes,
            uid_targets=uid_targets,
            text=str(text),
        )


# --------------------------------------------------------------------------- #
# Node engine: the authoritative chrome-devtools-mcp baseline (ticket #41).
# --------------------------------------------------------------------------- #

# The baseline's node set comes from chrome-devtools-mcp's structured snapshot
# (``--experimentalStructuredContent``): a tree of objects with ``id``,
# ``role``, ``name``, the node's other attributes and ``children``. Its text
# snapshot is printed from the same tree, one node per line, but escapes
# nothing and leaves out the role of a text node, so a line cannot be parsed
# back reliably; the tree needs no parsing. The two views differ in two ways
# (SnapshotFormatter.js, read at 1.15.0). The text leaves out the
# ``StaticText`` children that only repeat their parent's name, and the tree
# keeps them, so the baseline can hold more nodes than the text did. The text
# also leaves out an option's value when it equals the option's name, which
# is a value the tool made up from the label; the walk below leaves it out
# too.

#: What the text snapshot prints for these roles; the tree carries the raw one.
_PRINTED_ROLE = {"none": "ignored"}


def node_engine_available() -> tuple[bool, str]:
    """Report whether the chrome-devtools-mcp Node engine can be launched here."""
    import shutil

    if shutil.which("npx") is None:
        return False, "npx (Node.js) is not on PATH"
    return True, ""


def nodes_from_snapshot_tree(tree: dict[str, Any]) -> list[SnapshotNode]:
    """Flatten a chrome-devtools-mcp structured snapshot into nodes.

    ``(role, name, value)`` is extracted for the operator; the Node engine's
    own uid is not carried (UID resolution is compared through the shared JS,
    as for the ARIA engine). A node without an ``id`` is one the text snapshot
    prints no uid for, and is skipped; its children are still walked.

    Args:
        tree: The root object of ``structuredContent.snapshot``.

    Returns:
        The nodes in document order.
    """
    nodes: list[SnapshotNode] = []
    pending = [tree]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.get("children") or []))
        if not node.get("id"):
            continue
        role = str(node.get("role") or "")
        name = str(node.get("name") or "")
        value = node.get("value")
        if isinstance(value, bool) or (role == "option" and value == node.get("name")):
            # A bare ``value`` attribute (true) is a flag, and an option's
            # value that repeats its name is one the text never printed.
            value = None
        nodes.append(
            SnapshotNode(
                role=_PRINTED_ROLE.get(role, role),
                name=name,
                value=None if value is None else str(value),
            )
        )
    return nodes


def _node_response_text(response: dict[str, Any]) -> str:
    """Join the text items of a chrome-devtools-mcp tool response."""
    content = response.get("result", {}).get("content", []) or []
    return "".join(item.get("text", "") for item in content if item.get("type") == "text")


def _extract_eval_value(response: dict[str, Any]) -> Any:
    """Extract the returned value from a chrome-devtools-mcp evaluate_script reply.

    chrome-devtools-mcp wraps a script result as ``Script ran on page and
    returned:`` followed by a fenced ```json`` block. Pull the JSON payload out
    and decode it so the shared-JS text / UID-target dimensions are directly
    comparable with the native and ARIA engines.
    """
    text = _node_response_text(response)
    fenced = re.search(r"```(?:json)?\s*\n(.*)\n```", text, re.DOTALL)
    payload = fenced.group(1) if fenced else text
    try:
        import json

        return json.loads(payload)
    except (ValueError, TypeError):
        return payload


class NodeMcpSession:
    """A live chrome-devtools-mcp subprocess exposed to :class:`NodeEngine`.

    Use as a context manager so the subprocess (and the Chrome it launches) are
    always torn down::

        with NodeMcpSession() as node:
            engine = NodeEngine(node)

    It drives the real Node engine over the suite's own :class:`McpBroker`
    (``tests/parity/node_broker.py``), so the parity gate compares native
    against chrome-devtools-mcp itself, not a stand-in.
    """

    _INIT_TIMEOUT = 120.0
    _CALL_TIMEOUT = 60.0

    def __init__(self, *, headless: bool = True) -> None:
        self._headless = headless
        self._broker: Any = None
        self._page_scoped: frozenset[str] = frozenset()
        self._page_id: int | None = None

    def __enter__(self) -> NodeMcpSession:
        from node_broker import McpBroker

        binary = os.environ.get(CHROME_BINARY_ENV_VAR)
        if not binary:
            raise RuntimeError(f"set {CHROME_BINARY_ENV_VAR} to a test browser binary")
        cmd = ["npx", "-y", "chrome-devtools-mcp@latest", "--isolated", "--executablePath", binary]
        cmd.append("--experimentalStructuredContent")  # the snapshot as a tree
        if self._headless:
            cmd.append("--headless")
        self._broker = McpBroker(cmd)
        self._broker.start()
        init = self._broker.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "browser-tools-parity", "version": "1.0.0"},
            },
            timeout=self._INIT_TIMEOUT,
        )
        if "error" in init:
            raise RuntimeError(f"chrome-devtools-mcp initialize failed: {init['error']}")
        self._page_scoped = self._discover_page_scoped_tools()
        self._page_id = self._selected_page_id()
        return self

    def _discover_page_scoped_tools(self) -> frozenset[str]:
        """Name the tools whose schema declares ``pageId``.

        chrome-devtools-mcp is pinned to ``@latest``, and it made ``pageId``
        required on every page-scoped tool. Reading the advertised schema keeps
        the harness following that server rather than a frozen copy of it, so a
        later argument change surfaces as a failure naming the tool.
        """
        listing = self._broker.request("tools/list", {}, timeout=self._INIT_TIMEOUT)
        if "error" in listing:
            raise RuntimeError(f"chrome-devtools-mcp tools/list failed: {listing['error']}")
        return frozenset(
            tool["name"]
            for tool in listing["result"]["tools"]
            if "pageId" in tool.get("inputSchema", {}).get("properties", {})
        )

    def _selected_page_id(self) -> int:
        """Read the selected page's id from ``list_pages``.

        ``list_pages`` reports ``N: <url> [selected]``. It is the one page tool
        that takes no ``pageId``, so it is safe to call before one is known.
        """
        text = _node_response_text(self._call("list_pages", {}))
        match = re.search(r"^\s*(\d+):.*\[selected\]", text, re.MULTILINE)
        if match is None:
            raise RuntimeError(f"chrome-devtools-mcp list_pages named no selected page: {text!r}")
        return int(match.group(1))

    def __exit__(self, *exc: object) -> None:
        if self._broker is not None:
            self._broker.terminate()

    def _call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call one MCP tool, targeting this session's page, and fail loudly.

        A tool-level failure comes back as an ordinary result carrying
        ``isError`` rather than a JSON-RPC ``error``, so checking only the
        envelope let a rejected call return its error text as data. That is how
        a required-argument change upstream reached the corpus capture as a
        string and surfaced as an unrelated ``ValueError``.
        """
        payload = dict(arguments)
        if tool in self._page_scoped and "pageId" not in payload and self._page_id is not None:
            payload["pageId"] = self._page_id
        response = self._broker.request(
            "tools/call", {"name": tool, "arguments": payload}, timeout=self._CALL_TIMEOUT
        )
        if "error" in response:
            raise RuntimeError(f"chrome-devtools-mcp {tool} failed: {response['error']}")
        if response.get("result", {}).get("isError"):
            raise RuntimeError(
                f"chrome-devtools-mcp {tool} failed: {_node_response_text(response)}"
            )
        return response

    def navigate(self, url: str) -> None:
        self._call("navigate_page", {"type": "url", "url": url})

    def take_snapshot_tree(self) -> dict[str, Any]:
        """The page's structured snapshot, its root node first.

        Returns:
            The root object of ``structuredContent.snapshot``.

        Raises:
            RuntimeError: The reply carries no structured snapshot, which
                means the server no longer honours the option that asks for
                it. The gate must fail then, not compare an empty baseline.
        """
        response = self._call("take_snapshot", {})
        tree = (response.get("result", {}).get("structuredContent") or {}).get("snapshot")
        if not isinstance(tree, dict):
            raise RuntimeError(
                "chrome-devtools-mcp take_snapshot returned no structuredContent.snapshot; "
                "check that --experimentalStructuredContent still exists"
            )
        return tree

    def evaluate(self, expression: str) -> Any:
        """Run a JS expression via evaluate_script and return the decoded value."""
        function = f"() => ({expression})"
        return _extract_eval_value(self._call("evaluate_script", {"function": function}))

    def settle(self) -> None:
        """Await the shared settle script through the Node engine."""
        function = f"async () => {{ await {_SETTLE_SCRIPT.strip()}; return true; }}"
        self._call("evaluate_script", {"function": function})


class NodeEngine:
    """Capture a corpus page via the real chrome-devtools-mcp Node engine.

    This is the authoritative baseline the RFC-01 Phase 2 parity gate compares
    the native engine against (Testing Strategy, "Parity gate"). The node set is
    parsed from the Node engine's own structured ``take_snapshot`` output; text and UID
    targets are computed with the *same* shared JS the ARIA and native engines
    use, so the operator's signal is isolated to the snapshot node set.
    """

    name = "node-cdmcp"

    def __init__(self, session: NodeMcpSession) -> None:
        self._session = session

    def capture(self, page: CorpusPage) -> PageCapture:
        """Navigate to ``page`` and capture its Node snapshot, UIDs, and text."""
        self._session.navigate(page.file_url())
        self._session.settle()

        nodes = tuple(nodes_from_snapshot_tree(self._session.take_snapshot_tree()))
        if len(nodes) < 2:
            # A baseline of nothing, or of the document root alone, asks next
            # to nothing of the candidate, so the superset gate would pass on
            # a candidate that lost the page. Every corpus page has content.
            raise RuntimeError(
                f"chrome-devtools-mcp returned a snapshot with no node below the root "
                f"for {page.page_id}"
            )
        uid_targets = self._session.evaluate(_UID_TARGETS_SCRIPT.strip()) or {}
        text = self._session.evaluate("document.body.innerText")

        return PageCapture(
            page_id=page.page_id,
            url=page.file_url(),
            nodes=nodes,
            uid_targets={str(k): str(v) for k, v in dict(uid_targets).items()},
            text=str(text),
        )


def capture_corpus(
    engine: ParityEngine, pages: tuple[CorpusPage, ...] = CORPUS
) -> dict[str, PageCapture]:
    """Run every corpus page through ``engine`` and collect the captures."""
    return {page.page_id: engine.capture(page) for page in pages}
