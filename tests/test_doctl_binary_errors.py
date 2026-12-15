"""Tests for doctl failure message formatting."""

from __future__ import annotations

import subprocess

from catalpa_tooling.doctl_binary import format_doctl_failure


def test_format_doctl_failure_parses_json_errors_on_stdout() -> None:
    result = subprocess.CompletedProcess(
        args=["doctl", "projects", "list"],
        returncode=1,
        stdout='{"errors":[{"detail":"403 forbidden"}]}',
        stderr="",
    )
    assert format_doctl_failure(result) == "403 forbidden"


def test_format_doctl_failure_prefers_stderr() -> None:
    result = subprocess.CompletedProcess(
        args=["doctl"],
        returncode=1,
        stdout='{"errors":[{"detail":"ignored"}]}',
        stderr="from stderr",
    )
    assert format_doctl_failure(result) == "from stderr"


# --- #146: say which login is missing ---------------------------------------------------------


def test_explain_doctl_failure_names_the_context_and_the_fix() -> None:
    from catalpa_tooling.doctl_binary import explain_doctl_failure

    base = "Error: access token is required (hint: run 'doctl auth init')"
    named = explain_doctl_failure(base, context="staging-acct")
    assert base in named and "'staging-acct'" in named and "doctl auth init --context staging-acct" in named
    unnamed = explain_doctl_failure(base, context=None)
    assert "doctl auth init" in unnamed and "--context staging-acct" not in unnamed
    other = "Error: GET https://api.digitalocean.com/v2/droplets: 403 forbidden"
    assert explain_doctl_failure(other, context="x") == other


def test_missing_login_hint_names_plain_doctl_commands_not_dk_digoc() -> None:
    from catalpa_tooling.doctl_binary import explain_doctl_failure

    named = explain_doctl_failure("Error: access token is required", context="acct-b")
    assert "doctl auth init --context acct-b" in named and "doctl auth list" in named
    assert "dk digoc" not in named
    unnamed = explain_doctl_failure("Error: access token is required", context=None)
    assert "dk digoc" not in unnamed
