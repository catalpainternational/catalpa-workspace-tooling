"""#146: a doctl login failure on a rendered host's real `host create` is a message, not a traceback.

Unlike most tests, this one keeps dk's real ``run_doctl_json`` (the file is exempt from the
autouse doctl mocks in conftest) and fakes only ``run_doctl``, the subprocess call itself.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from catalpa_tooling.deploy_do_link import cmd_env_host_create
from tests.test_quadlet_host_create import site  # noqa: F401  (fixture)


@pytest.mark.parametrize("context", [None, "acct-b"])
def test_login_failure_on_a_rendered_host_is_actionable(site, monkeypatch, capsys, context) -> None:  # noqa: F811
    config, _ = site
    calls: list[list[str]] = []

    def failing_run_doctl(args, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 1, "", "Error: access token is required")

    monkeypatch.setattr("catalpa_tooling.fcos.render.render_env", lambda config, env: object())
    monkeypatch.setattr("catalpa_tooling.fcos.cli._check", lambda *a, **k: 0)
    # The secrets preflight (#357) reads credentials; give every secret a value (never real sops).
    from tests.test_quadlet_host_create import FIXTURES

    manifest = json.loads((FIXTURES / "site" / "expected" / "manifest.json").read_text())
    creds = {k: "x" for k in manifest["secrets"].values()}
    monkeypatch.setattr("catalpa_tooling.fcos.cli._credentials", lambda config, env: dict(creds))
    monkeypatch.setattr("catalpa_tooling.fcos.host.compile_ignition", lambda gen_dir: b'{"ignition":{}}')
    monkeypatch.setattr("catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: None)
    monkeypatch.setattr("catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: "/fake/doctl")
    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", failing_run_doctl)

    argv = ["--project", "Staging"] + (["--context", context] if context else [])
    rc = cmd_env_host_create(config, "staging", argv)  # no traceback: it returns

    err = capsys.readouterr().err
    assert rc != 0 and calls, "doctl was asked and failed"
    assert "access token is required" in err and "doctl auth init" in err
    if context:
        assert f"--context {context}" in err
