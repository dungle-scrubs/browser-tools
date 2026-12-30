"""Profile policies and account selection with synthetic identifiers only."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from test_login_policy import valid_document, write_policy

from browser_tools import cli, login
from browser_tools.login_guards import OriginGuard
from browser_tools.login_policy import LoginPolicyError, load_account

if TYPE_CHECKING:
    from pathlib import Path

ORIGIN = "https://example.com"


def profiles() -> dict[str, Any]:
    main = valid_document()
    other = valid_document()
    for binding in (main, other):
        del binding["version"]
    other.update(identity="second", vault="c" * 26)
    other["accounts"]["example"]["item"] = "d" * 26
    return {"version": 2, "profiles": {"main": main, "work": other}}


def test_selects_only_the_requested_profile(tmp_path: Path) -> None:
    document = profiles()
    main = document["profiles"]["main"]
    main["accounts"]["example"].update(username_submit_selector="#next", mfa_selector="#manual")
    main["exclude_origins"] = ["https://other.example.com"]
    path = str(write_policy(tmp_path, document))
    policy, account = load_account(path, None, "main", ORIGIN + ":443/")
    assert (policy.identity, policy.vault) == ("browser", main["vault"])
    assert account.alias == "example" and account.item == "b" * 26
    assert account.username_submit_selector == "#next"
    assert account.mfa_selector == "#manual"
    assert account.stage == "single"
    policy, account = load_account(path, "example", "work", ORIGIN)
    assert (policy.identity, policy.vault, account.item) == ("second", "c" * 26, "d" * 26)
    assert account.username_submit_selector is account.mfa_selector is None


@pytest.mark.parametrize("profile", [None, "", "MAIN", "missing", "../main"])
def test_no_implicit_or_fallback_profile(tmp_path: Path, profile: str | None) -> None:
    with pytest.raises(LoginPolicyError, match="--profile"):
        load_account(str(write_policy(tmp_path, profiles())), "example", profile)


def test_no_alias_or_origin_fallback(tmp_path: Path) -> None:
    document = profiles()
    main = document["profiles"]["main"]
    main["accounts"]["only-here"] = main["accounts"].pop("example")
    main["exclude_origins"] = [ORIGIN + ":8443"]
    path = str(write_policy(tmp_path, document))
    for alias, site in [
        ("example", ORIGIN),
        ("example", None),
        (None, ORIGIN + ":8443"),
        ("only-here", ORIGIN + ":8443"),
        (None, "https://sub.example.com"),
        (None, "http://example.com"),
        (None, ORIGIN + "/login"),
        (None, None),
    ]:
        with pytest.raises(LoginPolicyError):
            load_account(path, alias, "main", site)


def test_ambiguous_site_requires_explicit_alias(tmp_path: Path) -> None:
    document = profiles()
    accounts = document["profiles"]["main"]["accounts"]
    accounts["synthetic-choice"] = dict(accounts["example"], item="e" * 26, origin=ORIGIN + ":443")
    path = str(write_policy(tmp_path, document))
    with pytest.raises(LoginPolicyError, match="--account") as exc:
        load_account(path, None, "main", ORIGIN)
    assert "synthetic-choice" not in str(exc.value)
    assert load_account(path, "synthetic-choice", "main", ORIGIN)[1].item == "e" * 26


@pytest.mark.parametrize(
    "invalid",
    [
        {"identity": "browser"},
        {"identity": None},
        {"vault": "synthetic"},
        {"version": 1},
        {"unknown": True},
        {"accounts": {}},
        {"exclude_origins": [ORIGIN + ":443/"]},
        {"exclude_origins": "https://other.test"},
        {"exclude_origins": ["https://*.example.com"]},
        {"exclude_origins": [False]},
    ],
)
def test_invalid_unselected_profile_refuses_entire_policy(
    tmp_path: Path, invalid: dict[str, Any]
) -> None:
    document = profiles()
    document["profiles"]["work"].update(invalid)
    with pytest.raises(LoginPolicyError):
        load_account(str(write_policy(tmp_path, document)), "example", "main")


@pytest.mark.parametrize("name", ["../trap", "MixedCase", "", "synthetic_trap"])
def test_profile_names_follow_browser_grammar(tmp_path: Path, name: str) -> None:
    document = profiles()
    document["profiles"][name] = document["profiles"].pop("work")
    with pytest.raises(LoginPolicyError):
        load_account(str(write_policy(tmp_path, document)), "example", "main")


@pytest.mark.parametrize(
    "extra", [{"stage": "password"}, {"username_submit_selector": ""}, {"mfa_selector": None}]
)
def test_stage_is_internal_and_optional_selectors_are_validated(
    tmp_path: Path, extra: dict[str, Any]
) -> None:
    document = profiles()
    document["profiles"]["main"]["accounts"]["example"].update(extra)
    with pytest.raises(LoginPolicyError):
        load_account(str(write_policy(tmp_path, document)), "example", "main")


def test_v1_refuses_v2_options(tmp_path: Path) -> None:
    document = valid_document()
    path = str(write_policy(tmp_path, document))
    for profile, site in [("main", None), (None, ORIGIN)]:
        with pytest.raises(LoginPolicyError):
            load_account(path, "example", profile, site)
    document["accounts"]["example"]["username_submit_selector"] = "#next"
    with pytest.raises(LoginPolicyError):
        load_account(str(write_policy(tmp_path, document)), "example")


def test_site_only_cli_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def capture(**kwargs: Any) -> dict[str, str]:
        seen.update(kwargs)
        return {"account": "example", "status": "authenticated"}

    monkeypatch.setattr(login, "login", capture)
    assert cli.main(["login", "web-01", "--profile", "main", "--site", ORIGIN]) == 0
    assert seen["profile"] == "main" and seen["site"] == ORIGIN and seen["account"] is None


@pytest.mark.parametrize(
    "authority",
    ["127.1", "0x7f000001", "0177.0.0.1", "2130706433", "example.com:", "[::1]:", "[::1]junk"],
)
def test_ambiguous_authorities_cannot_hide_an_exclusion(tmp_path: Path, authority: str) -> None:
    document = profiles()
    binding = document["profiles"]["main"]
    binding["accounts"]["example"]["origin"] = "https://127.0.0.1"
    binding["exclude_origins"] = [f"https://{authority}"]
    with pytest.raises(LoginPolicyError, match="origin"):
        load_account(str(write_policy(tmp_path, document)), "example", "main")


def test_ipv6_spellings_share_one_origin(tmp_path: Path) -> None:
    document = profiles()
    document["profiles"]["main"]["accounts"]["example"]["origin"] = "https://[0::1]:9443"
    _, account = load_account(
        str(write_policy(tmp_path, document)), None, "main", "https://[::1]:9443"
    )
    assert account.origin == "https://[::1]:9443"


def test_origin_guard_remembers_top_frame_departure_after_return() -> None:
    guard = OriginGuard(ORIGIN)
    other = "https://other.example.com"
    guard.navigated({"frame": {"parentId": "top", "securityOrigin": other}})
    guard.navigated({"frame": {"securityOrigin": ORIGIN}})
    guard.check()
    guard.navigated({"frame": {"securityOrigin": other}})
    guard.navigated({"frame": {"securityOrigin": ORIGIN}})
    with pytest.raises(login.LoginError, match="origin"):
        guard.check()
