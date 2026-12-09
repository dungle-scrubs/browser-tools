"""Tests for #36: liveness, profile exclusivity, and what stop and cleanup keep.

Everything here runs against an isolated registry and profiles root; no real
browser is launched. The vendored launcher and, where liveness itself is not
under test, ``instance_is_live`` are stubbed so the guarantees are asserted at
the introspection level.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from browser_tools import cli, lifecycle
from browser_tools.core import registry as core_registry
from browser_tools.lifecycle import ExtendedInstance, LifecycleError


@pytest.fixture
def registry_path(tmp_path):
    return str(tmp_path / "registry.json")


@pytest.fixture(autouse=True)
def _isolate_profiles(monkeypatch, tmp_path):
    # Never touch the default /tmp/browser-tools-profiles.
    monkeypatch.setenv(lifecycle.PROFILES_ENV_VAR, str(tmp_path / "profiles"))


def _ext(
    name="c-01",
    *,
    engine="chrome",
    profile="dev",
    pid=1234,
    pid_start="tok",
    user_data_dir="/tmp/x",
    port=9300,
) -> ExtendedInstance:
    return ExtendedInstance(
        name=name,
        port=port,
        pid=pid,
        browser_version="",
        user_data_dir=user_data_dir,
        launched=None,
        pid_start=pid_start,
        engine=engine,
        profile=profile,
    )


def _entry(**kw) -> dict:
    base = {
        "port": 9300,
        "pid": 1234,
        "browser_version": "Chrome/9",
        "user_data_dir": "/tmp/x",
        "launched": "2026-01-01T00:00:00+00:00",
        "pid_start": "tok",
        "engine": "chrome",
        "profile": "dev",
    }
    base.update(kw)
    return base


# ---------------------------------------------------------------------------
# Liveness
# ---------------------------------------------------------------------------


class TestLiveness:
    def test_chrome_takes_the_vendored_ladder(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = "chrome"
        seen: dict[str, object] = {}

        def fake(
            pid: int, port: int, pid_start: str | None = None, user_data_dir: str = ""
        ) -> bool:
            seen["args"] = (pid, port, pid_start, user_data_dir)
            return True

        monkeypatch.setattr(core_registry, "_instance_is_alive", fake)
        ext = _ext(engine=engine, port=9222, user_data_dir="/tmp/s")
        assert lifecycle.instance_is_live(ext) is True
        assert seen["args"] == (1234, 9222, "tok", "/tmp/s")

    def test_status_uses_cdp_regardless_of_engine_label(
        self,
        registry_path: str,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """List the instance's targets and preserve its recorded engine label.

        Args:
            registry_path: The isolated registry.
            monkeypatch: Selects the registry and replaces browser probes.
            capsys: Captures the status document.
        """
        monkeypatch.setenv(lifecycle.REGISTRY_ENV_VAR, registry_path)
        core_registry._save_registry({"web-01": _entry(engine="custom")}, registry_path)
        monkeypatch.setattr(core_registry, "_instance_is_alive", lambda *args, **kwargs: True)
        page = lifecycle.core_status.PageTarget("abcdef01", "ABCDEF01", 1, "about:blank", "Blank")
        monkeypatch.setattr(lifecycle.core_status, "query_targets", lambda port: [page])

        assert cli.main(["status"]) == cli.EXIT_OK
        (row,) = json.loads(capsys.readouterr().out)
        assert row["alive"] is True
        assert row["engine"] == "custom"
        assert row["shared"] is False
        assert row["targets"][0]["full_id"] == page.target_id

    def test_chrome_port_reuse_reads_dead(self, monkeypatch):
        # Recorded PID not ours; port listens but a DIFFERENT profile claims it.
        monkeypatch.setattr(
            core_registry, "process_is_ours", lambda pid, expected_start=None: False
        )
        monkeypatch.setattr(core_registry, "_port_is_listening", lambda port: True)
        monkeypatch.setattr(core_registry, "_cdp_port_claimants", lambda port: {"/tmp/other"})
        ext = _ext(engine="chrome", user_data_dir="/tmp/mine", port=9222)
        assert lifecycle.instance_is_live(ext) is False

    def test_chrome_pid_reuse_dead_port_reads_dead(self, monkeypatch):
        monkeypatch.setattr(
            core_registry, "process_is_ours", lambda pid, expected_start=None: False
        )
        monkeypatch.setattr(core_registry, "_port_is_listening", lambda port: False)
        ext = _ext(engine="chrome", user_data_dir="/tmp/mine", port=9222)
        assert lifecycle.instance_is_live(ext) is False


# ---------------------------------------------------------------------------
# Profile exclusivity
# ---------------------------------------------------------------------------


class TestProfileExclusivity:
    def test_second_launch_on_held_profile_fails_naming_holder(self, registry_path, monkeypatch):
        core_registry._save_registry(
            {
                "holder-01": _entry(
                    profile="dev", user_data_dir=str(lifecycle.profile_user_data_dir("dev"))
                )
            },
            registry_path,
        )
        monkeypatch.setattr(lifecycle, "instance_is_live", lambda inst: True)

        async def _must_not_launch(**kwargs: object) -> None:
            raise AssertionError("must never launch a second browser on a held profile")

        monkeypatch.setattr(lifecycle.core_launcher, "launch_browser", _must_not_launch)

        with pytest.raises(LifecycleError) as exc:
            lifecycle.launch(profile="dev", headless=True, registry_path=registry_path)
        assert "holder-01" in str(exc.value)

    def test_launch_succeeds_after_holder_dies_and_stale_lock_cleaned(
        self, registry_path, monkeypatch
    ):
        # Dead holder (bogus PID) leaves a stale SingletonLock in the profile dir.
        profile_dir = lifecycle.profile_user_data_dir("dev")
        profile_dir.mkdir(parents=True)
        lock = profile_dir / "SingletonLock"
        lock.symlink_to("host-2000000000")  # points at a dead PID
        core_registry._save_registry(
            {"holder-01": _entry(profile="dev", pid=2_000_000_000, pid_start=None,
                                 user_data_dir=str(profile_dir))},
            registry_path,
        )
        seen: dict[str, bool] = {}

        async def fake_launch_browser(**kwargs: Any) -> object:
            # The stale singleton lock was cleaned before the browser started.
            seen["lock_present_at_launch"] = lock.is_symlink()
            core_registry.register(
                working_dir="/tmp/dev-site",
                pid=5555,
                browser_version="Chrome/9",
                user_data_dir=kwargs["user_data_dir"],
                port_override=9251,
                registry_path=kwargs["registry_path"],
                pid_start="tok2",
            )
            return core_registry.lookup("dev-site-01", registry_path=kwargs["registry_path"])

        monkeypatch.setattr(lifecycle.core_launcher, "launch_browser", fake_launch_browser)

        inst = lifecycle.launch(profile="dev", headless=True, registry_path=registry_path)
        assert inst.pid == 5555
        assert inst.profile == "dev"
        assert seen == {"lock_present_at_launch": False}
        assert not lock.exists()


# ---------------------------------------------------------------------------
# Profile persistence vs. reaping across stop / cleanup
# ---------------------------------------------------------------------------


class TestProfilePersistence:
    def test_stop_preserves_profile_dir(self, registry_path, monkeypatch):
        profile_dir = lifecycle.profile_user_data_dir("keep")
        profile_dir.mkdir(parents=True)
        (profile_dir / "marker").write_text("x")
        # A PID that cannot exist: stop() confirms the recorded browser exited,
        # and a recorded PID that is live on the host (1234 can be a root
        # process on a CI runner) makes that check unknown.
        core_registry._save_registry(
            {"keep-01": _entry(profile="keep", pid=2_000_000_000, pid_start=None,
                               user_data_dir=str(profile_dir))},
            registry_path,
        )
        monkeypatch.setattr(lifecycle, "instance_is_live", lambda inst: True)
        monkeypatch.setattr(lifecycle, "_terminate_verified", lambda ext: None)

        msg = lifecycle.stop(instance="keep-01", registry_path=registry_path)
        assert "keep-01" in msg
        assert profile_dir.exists()
        assert (profile_dir / "marker").exists()
        assert json.loads(Path(registry_path).read_text()) == {}

    def test_stop_reaps_an_unbound_session_dir(self, registry_path, monkeypatch, tmp_path):
        eph = tmp_path / "eph"
        eph.mkdir()
        core_registry._save_registry(
            {"eph-01": _entry(profile=None, pid=2_000_000_000, pid_start=None,
                              user_data_dir=str(eph))},
            registry_path,
        )
        monkeypatch.setattr(lifecycle, "instance_is_live", lambda inst: True)
        monkeypatch.setattr(lifecycle, "_terminate_verified", lambda ext: None)

        lifecycle.stop(instance="eph-01", registry_path=registry_path)
        assert not eph.exists()

    def test_cleanup_preserves_dead_profile_dir(self, registry_path):
        profile_dir = lifecycle.profile_user_data_dir("keep2")
        profile_dir.mkdir(parents=True)
        core_registry._save_registry(
            {"keep2-01": _entry(profile="keep2", pid=2_000_000_000, pid_start=None,
                                user_data_dir=str(profile_dir))},
            registry_path,
        )
        removed = lifecycle.cleanup(registry_path=registry_path)
        assert "keep2-01" in removed
        assert profile_dir.exists()  # dead profile-bound dir preserved
        assert json.loads(Path(registry_path).read_text()) == {}


# ---------------------------------------------------------------------------
# Registry corruption: unknown vs retired
# ---------------------------------------------------------------------------


class TestCorruptRegistry:
    @staticmethod
    def _corrupt(registry_path):
        Path(registry_path).write_text("{ this is not json")

    def test_status_reports_unknown(self, registry_path):
        self._corrupt(registry_path)
        rows = lifecycle.status(registry_path=registry_path)
        assert len(rows) == 1
        assert rows[0]["status"] == "unknown"

    def test_stop_refuses_to_signal(self, registry_path):
        self._corrupt(registry_path)
        with pytest.raises(LifecycleError) as exc:
            lifecycle.stop(instance="whatever", registry_path=registry_path)
        assert "unparseable" in str(exc.value).lower()

    def test_cleanup_deletes_nothing_and_quarantines(self, registry_path):
        # A session dir that a naive cleanup might sweep must survive.
        self._corrupt(registry_path)
        removed = lifecycle.cleanup(registry_path=registry_path)
        assert removed == []
        assert not Path(registry_path).exists()  # corrupt file moved aside
        quarantines = list(Path(registry_path).parent.glob("registry.json.corrupt-*"))
        assert quarantines

    def test_parseable_missing_instance_is_retired_not_unknown(self, registry_path):
        core_registry._save_registry({"other-01": _entry(profile=None)}, registry_path)
        with pytest.raises(LifecycleError) as exc:
            lifecycle.stop(instance="ghost", registry_path=registry_path)
        # A retired instance is a not-found error, never the corruption message.
        assert "unparseable" not in str(exc.value).lower()
        assert "ghost" in str(exc.value)
