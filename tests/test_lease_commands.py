"""A lease command must apply to the live holder its response describes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from idle_fixtures import Clock, Launches, lease_value, write_lease
from idle_fixtures import browser_double as browser_double
from idle_fixtures import clock as clock
from idle_fixtures import live as live
from idle_fixtures import registry as registry
from test_profile_reuse import holder, launch
from test_profile_reuse import opened as opened

from browser_tools import cli, lifecycle, task_lease


@pytest.mark.parametrize("retained", [False, True])
def test_reuse_matches_status_after_activity(
    registry: str,
    browser_double: Launches,
    live: None,
    opened: list[object],
    capsys: pytest.CaptureFixture[str],
    clock: Clock,
    retained: bool,
) -> None:
    first = holder(capsys)
    name = first["name"]
    if retained:
        lifecycle.retain(name, registry_path=registry)
    clock.advance(1800)
    code, result, err = launch(capsys)
    assert code == 0 and result["reused"], err
    status = task_lease.status(lease_value(registry, name))
    assert result["idle_deadline"] == status["idle_deadline"]
    if retained:
        assert result["idle_deadline"] is None
    else:
        assert status["idle_remaining"] == 3600


@pytest.mark.parametrize("verb", ["retain", "configure"])
@pytest.mark.parametrize("replacement", [True, False])
def test_dead_or_replaced_instances_cannot_be_extended(
    registry: str,
    browser_double: Launches,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verb: str,
    replacement: bool,
) -> None:
    name = lifecycle.launch(name="lease", headless=True, registry_path=registry).name
    initial = Path(registry).read_bytes()

    def observe(instance: lifecycle.ExtendedInstance) -> bool:
        if replacement:
            lease = lease_value(registry, name)
            lease["generation"] = "another"
            write_lease(registry, name, lease)
        return replacement

    monkeypatch.setattr(lifecycle, "instance_is_live", observe)
    extra = ["--idle-timeout", "2h"] if verb == "configure" else []
    assert cli.main([verb, name, *extra]) == cli.EXIT_OPERATIONAL
    assert not capsys.readouterr().out
    if replacement:
        expected = json.loads(initial)
        expected[name]["lease"]["generation"] = "another"
        assert json.loads(Path(registry).read_text()) == expected
    else:
        assert Path(registry).read_bytes() == initial
