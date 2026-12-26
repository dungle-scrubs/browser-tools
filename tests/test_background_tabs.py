"""Background tab settings and attached session behavior."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

import pytest

from browser_tools.core.errors import CDPError
from browser_tools.endpoint import ResolvedEndpoint
from browser_tools.one_shot import one_shot_page_session
from browser_tools.user_settings import background_tabs_enabled, settings_path

# ---------------------------------------------------------------------------
# Fake CDP client -- connect/getTargets/attach/visibility/focus/detach double
# ---------------------------------------------------------------------------

#: The seam's call log: (method, params, session_id, timeout) per send.
Call = tuple[str, dict[str, Any] | None, str | None, float | None]


def make_fake_cdp_client_cls(
    targets: list[dict[str, Any]],
    visibility: str = "hidden",
    fail_on: frozenset[str] = frozenset(),
) -> tuple[type, list[Call]]:
    """Build a fake ``core.cdp_client.CDPClient`` and its call log.

    Args:
        targets: Targets reported by the browser.
        visibility: Page visibility state.
        fail_on: Methods that should raise a CDP error.
    """
    calls: list[Call] = []

    class FakeCDPClient:
        def __init__(self, ws_url: str) -> None:
            self.ws_url = ws_url

        async def __aenter__(self) -> FakeCDPClient:
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        async def send(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            session_id: str | None = None,
            timeout: float | None = None,
        ) -> dict[str, Any]:
            calls.append((method, params, session_id, timeout))
            if method == "Runtime.evaluate" and "timeout" in fail_on:
                raise TimeoutError
            if method in fail_on:
                raise CDPError(-32000, f"peer refused {method}")
            if method == "Target.getTargets":
                return {"targetInfos": targets}
            if method == "Target.attachToTarget":
                return {"sessionId": "S1"}
            if method == "Target.detachFromTarget":
                return {}
            if method == "Runtime.evaluate":
                return {"result": {"type": "string", "value": visibility}}
            return {}

    return FakeCDPClient, calls


@pytest.fixture
def fake_transport(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[Call]]:

    def _install(
        targets: list[dict[str, Any]],
        visibility: str = "hidden",
        fail_on: frozenset[str] = frozenset(),
    ) -> list[Call]:
        fake_cls, calls = make_fake_cdp_client_cls(
            targets=targets, visibility=visibility, fail_on=fail_on
        )
        monkeypatch.setattr("browser_tools.one_shot.CDPClient", fake_cls)

        async def _fake_get_ws_url_async(**kw: Any) -> str:
            return "ws://fake/browser"

        monkeypatch.setattr("browser_tools.one_shot.get_ws_url_async", _fake_get_ws_url_async)
        return calls

    return _install


TWO_PAGES = [
    {"targetId": "T1", "type": "page", "url": "https://example.com"},
    {"targetId": "T2", "type": "page", "url": "https://example.org"},
]

#: The bounded setup calls, in the order the seam sends them when everything
#: about the situation matches: setting on, multiple pages, hidden target.
FOCUS_CALLS: list[Call] = [
    (
        "Runtime.evaluate",
        {"expression": "document.visibilityState", "returnByValue": True},
        "S1",
        5.0,
    ),
    ("Emulation.setFocusEmulationEnabled", {"enabled": True}, "S1", 5.0),
]


@pytest.fixture
def enable_setting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"background_tabs": True}))


def run_one_shot(
    port: int | ResolvedEndpoint, target_spec: str | None, target_by: str | None
) -> None:

    async def _run() -> None:
        async with one_shot_page_session(port, target_spec, target_by):
            pass

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# background_tabs_enabled
# ---------------------------------------------------------------------------


class TestBackgroundTabsEnabled:
    def test_missing_file_means_off(self, tmp_path: Path) -> None:
        assert background_tabs_enabled(tmp_path / "settings.json") is False

    def test_true_means_on(self, tmp_path: Path) -> None:
        path = tmp_path / "settings.json"
        path.write_text(json.dumps({"background_tabs": True}))
        assert background_tabs_enabled(path) is True

    def test_false_and_absent_mean_off(self, tmp_path: Path) -> None:
        path = tmp_path / "settings.json"
        path.write_text(json.dumps({"background_tabs": False, "window_border": "on"}))
        assert background_tabs_enabled(path) is False

    def test_non_boolean_value_means_off(self, tmp_path: Path) -> None:
        # The read is `is True`: "yes", 1, and {} all stay off.
        path = tmp_path / "settings.json"
        path.write_text(json.dumps({"background_tabs": "yes"}))
        assert background_tabs_enabled(path) is False

    def test_malformed_file_means_off(self, tmp_path: Path) -> None:
        path = tmp_path / "settings.json"
        path.write_text("{not json")
        assert background_tabs_enabled(path) is False


# ---------------------------------------------------------------------------
# one_shot_page_session: the registry-only focus branch
# ---------------------------------------------------------------------------


class TestBackgroundTabFocus:
    def test_enabled_multi_page_hidden_sends_focus_before_body(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(targets=TWO_PAGES, visibility="hidden")

        async def _run() -> None:
            async with one_shot_page_session(9222, "T1", "id") as (_cdp, session_id):
                # The focus emulation must already be in force inside the body.
                assert "Emulation.setFocusEmulationEnabled" in [c[0] for c in calls]
                assert session_id == "S1"

        asyncio.run(_run())

        assert [c[0] for c in calls] == [
            "Target.getTargets",
            "Target.attachToTarget",
            "Runtime.evaluate",
            "Emulation.setFocusEmulationEnabled",
            "Target.detachFromTarget",
        ]
        assert calls[2:4] == FOCUS_CALLS

    def test_setting_off_sends_nothing(
        self,
        fake_transport: Callable[..., list[Call]],
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        # Default settings (an empty settings directory), same hidden target.
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        calls = fake_transport(targets=TWO_PAGES, visibility="hidden")
        run_one_shot(9222, "T1", "id")
        assert [c[0] for c in calls] == [
            "Target.getTargets",
            "Target.attachToTarget",
            "Target.detachFromTarget",
        ]

    def test_single_page_is_excluded_even_when_hidden(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(
            targets=[{"targetId": "T1", "type": "page", "url": "https://example.com"}],
            visibility="hidden",
        )
        run_one_shot(9222, "T1", "id")
        methods = [c[0] for c in calls]
        assert "Runtime.evaluate" not in methods
        assert "Emulation.setFocusEmulationEnabled" not in methods

    def test_visible_target_gets_no_focus_emulation(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(targets=TWO_PAGES, visibility="visible")
        run_one_shot(9222, "T1", "id")
        # The visibility read still happens (it is how "visible" was learned),
        # but no emulation is enabled and no activation is ever sent.
        assert [c[0] for c in calls] == [
            "Target.getTargets",
            "Target.attachToTarget",
            "Runtime.evaluate",
            "Target.detachFromTarget",
        ]

    def test_external_endpoint_is_excluded(
        self, enable_setting: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The same enabled/multi-page/hidden situation, dialled as a
        # ResolvedEndpoint instead of a registry port: no visibility read, no
        # focus emulation, and no registry connection at all.
        external_cls, external_calls = make_fake_cdp_client_cls(
            targets=TWO_PAGES, visibility="hidden"
        )

        @contextlib.asynccontextmanager
        async def _fake_external(endpoint: ResolvedEndpoint) -> AsyncIterator[Any]:
            yield external_cls(endpoint.websocket_url or "")

        monkeypatch.setattr("browser_tools.one_shot.external_browser_connection", _fake_external)
        endpoint = ResolvedEndpoint(
            port=9223,
            url="ws://127.0.0.1:9223/devtools/browser/x",
            websocket_url="ws://127.0.0.1:9223/devtools/browser/x",
        )
        run_one_shot(endpoint, "T1", "id")
        methods = [c[0] for c in external_calls]
        assert "Runtime.evaluate" not in methods
        assert "Emulation.setFocusEmulationEnabled" not in methods

    def test_timeout_is_mapped_and_detaches(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(targets=TWO_PAGES, fail_on=frozenset({"timeout"}))
        with pytest.raises(ConnectionError, match="Timed out preparing background tab"):
            run_one_shot(9426, "T1", "id")
        assert calls[-1][0] == "Target.detachFromTarget"

    def test_visibility_error_propagates(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(targets=TWO_PAGES, fail_on=frozenset({"Runtime.evaluate"}))

        async def _run() -> None:
            async with one_shot_page_session(9222, "T1", "id"):
                pass

        with pytest.raises(CDPError, match=r"peer refused Runtime\.evaluate"):
            asyncio.run(_run())
        # The failure is bounded and not suppressed; the seam's finally still
        # detaches, and nothing after the failed call runs.
        assert [c[0] for c in calls] == [
            "Target.getTargets",
            "Target.attachToTarget",
            "Runtime.evaluate",
            "Target.detachFromTarget",
        ]

    def test_focus_emulation_error_propagates(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(
            targets=TWO_PAGES,
            fail_on=frozenset({"Emulation.setFocusEmulationEnabled"}),
        )

        async def _run() -> None:
            async with one_shot_page_session(9222, "T1", "id"):
                pass

        with pytest.raises(CDPError, match=r"peer refused Emulation\.setFocusEmulationEnabled"):
            asyncio.run(_run())
        # The failed enable is not retried or suppressed; the seam still
        # detaches (its finally), which releases any partial state.
        assert [c[0] for c in calls][-1] == "Target.detachFromTarget"

    def test_raising_body_still_detaches(
        self, fake_transport: Callable[..., list[Call]], enable_setting: None
    ) -> None:
        calls = fake_transport(targets=TWO_PAGES, visibility="hidden")

        async def _run() -> None:
            async with one_shot_page_session(9222, "T1", "id"):
                raise RuntimeError("body failed")

        with pytest.raises(RuntimeError, match="body failed"):
            asyncio.run(_run())
        assert calls[-1][0] == "Target.detachFromTarget"
