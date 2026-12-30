"""Scoped logins against an isolated named profile and the loopback HTTPS fixture."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

import pytest
from browser_teardown import stop_or_kill

from browser_tools import cli, credential_relay, lifecycle
from login_fixtures import (
    LOGIN_PAGE,
    SENTINEL_PASS,
    SENTINEL_USER,
    WELCOME_PAGE,
    _relay_reads,
    _wait_page_ready,
    _write_policy,
)
from login_fixtures import fake_opchain_dir as fake_opchain_dir
from login_fixtures import fake_relay as fake_relay
from login_fixtures import site as site

if TYPE_CHECKING:
    from pathlib import Path

    from login_fixtures import LoginFormServer


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "single",
        "wrong-profile",
        "wrong-legacy",
        "missing-label",
        "wrong-directory",
        "wrong-origin",
        "mfa",
        "invalid-second",
        "redirect",
        "relay-refused",
        "unsafe-action",
        "mfa-first",
    ],
)
def test_scoped_login(
    case: str,
    site: LoginFormServer,
    fake_relay: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    if not os.environ.get(lifecycle.CHROME_BINARY_ENV_VAR):
        pytest.skip("no plain Chrome binary for an isolated launch")
    site.posts.clear()
    single = case in ("single", "missing-label")
    first = "\n".join(line for line in LOGIN_PAGE.splitlines() if 'name="p"' not in line)
    second = "\n".join(line for line in LOGIN_PAGE.splitlines() if 'name="u"' not in line)
    site.page = LOGIN_PAGE if single else first.replace('id="go"', 'id="next"')
    if case == "invalid-second":
        second = second.replace('type="password"', 'type="text"')
    if case == "unsafe-action":
        second = second.replace("/login", "https://example.invalid/post")
    challenge = '<div id="challenge"></div>'

    def response() -> str:
        if case == "redirect":
            destination = site.origin.replace("127.0.0.1", "localhost")
            return f"<script>location.replace({json.dumps(destination)})</script>"
        if not single and len(site.posts) == 1:
            return second + (challenge if case == "mfa-first" else "")
        return WELCOME_PAGE + (challenge if case == "mfa" else "")

    monkeypatch.setattr(site, "welcome_page", response)
    registry = str(tmp_path / "registry.json")
    monkeypatch.setenv("BROWSER_TOOLS_REGISTRY", registry)
    instance = lifecycle.launch(
        profile="other" if case == "wrong-profile" else "main",
        registry_path=registry,
        headless=True,
        browser_args=["--ignore-certificate-errors", site.origin],
    )
    try:
        _wait_page_ready(
            site.origin, registry, instance.name, selector="#go" if single else "#next"
        )
        origin = "https://127.0.0.1:1" if case == "wrong-origin" else site.origin
        path = _write_policy(tmp_path, origin)
        if case == "missing-label":
            lifecycle.annotate_entry(instance.name, profile=None, registry_path=registry)
        if case in ("wrong-legacy", "missing-label"):
            assert (
                cli.main(["login", instance.name, "--account", "example", "--config", str(path)])
                == 1
            )
            assert "version 2" in capfd.readouterr().err
            assert not _relay_reads(fake_relay)
            return
        binding = json.loads(path.read_text())
        del binding["version"]
        if not single:
            binding["accounts"]["example"].update(
                username_submit_selector="#next",
                mfa_selector="#challenge",
            )
        other = dict(binding, identity="other-reader", vault="c" * 26)
        profiles = {"other": other, "main": binding}
        path.write_text(json.dumps({"version": 2, "profiles": profiles}))
        read = credential_relay.read_reference
        requests: list[tuple[str, str, str, str]] = []

        def record(**kwargs: Any) -> credential_relay.Secret:
            requests.append((kwargs["identity"], kwargs["vault"], kwargs["item"], kwargs["field"]))
            if case == "relay-refused" and kwargs["field"] == "password":
                raise credential_relay.RelayError("synthetic refusal")
            return read(**kwargs)

        monkeypatch.setattr(credential_relay, "read_reference", record)
        if case == "wrong-directory":
            monkeypatch.setenv(lifecycle.PROFILES_ENV_VAR, str(tmp_path / "different"))
            lifecycle.profile_user_data_dir("main").mkdir(parents=True)
        code = cli.main(
            [
                "login",
                instance.name,
                "--profile",
                "main",
                "--site",
                origin,
                "--config",
                str(path),
                "--timeout-ms",
                "10000",
            ]
        )
        output = capfd.readouterr()
        assert "SENTINEL" not in output.out + output.err
        if case in ("success", "single"):
            assert code == 0, output.err
            assert json.loads(output.out) == {"account": "example", "status": "authenticated"}
        else:
            assert code == 1, output.err
            assert output.out == ""
        if case == "redirect":
            assert "origin" in output.err
        if case.startswith("mfa"):
            assert "manual MFA" in output.err
        fields = _relay_reads(fake_relay)
        if case == "relay-refused":
            fields.append("password")
        assert requests == [
            (binding["identity"], binding["vault"], binding["accounts"]["example"]["item"], field)
            for field in fields
        ]
        if case.startswith("wrong"):
            assert not _relay_reads(fake_relay)
            assert not site.posts
        elif case in ("invalid-second", "unsafe-action", "mfa-first", "relay-refused", "redirect"):
            assert _relay_reads(fake_relay) == ["username"]
            assert site.posts == [{"u": SENTINEL_USER}]
        else:
            assert _relay_reads(fake_relay) == ["username", "password"]
            assert site.posts == (
                [{"u": SENTINEL_USER, "p": SENTINEL_PASS}]
                if single
                else [{"u": SENTINEL_USER}, {"p": SENTINEL_PASS}]
            )
    finally:
        stop_or_kill(instance, registry)
