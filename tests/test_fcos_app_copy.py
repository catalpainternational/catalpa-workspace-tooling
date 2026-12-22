"""A copy of an app that ships its own units, in its own account on a shared server."""

from __future__ import annotations

import subprocess

import pytest
import yaml

from catalpa_tooling.fcos.app_copy import (
    AppCopyError,
    deploy,
    dk_files,
    flags_command,
    parse_app_copy,
    receive_tree_command,
    secret_values,
)
from catalpa_tooling.fcos.host import Host, HostError

INFO = {
    "app_copy": {
        "units": "infra/quadlets", "ref": "origin/develop", "set": "partisipa", "copy": "staging",
        "flags": ["staging", "restore-from-production"],
    }
}  # fmt: skip
COMMIT = "a" * 40


# --- an env that is not a copy ------------------------------------------------------------


@pytest.mark.parametrize(
    "info",
    [{"runtime": "quadlet", "host": "../shared-1"}, {"runtime": "quadlet"}, {}, None],
    ids=["on-a-shared-server", "on-its-own-server", "compose", "no-info-yaml"],
)
def test_deploy_is_refused_on_an_env_that_is_not_a_copy(tmp_path, monkeypatch, capsys, info):
    """`dk <env> deploy` parses on every env, so only this check keeps it off the others."""
    from argparse import Namespace
    from types import SimpleNamespace

    from catalpa_tooling.fcos import app_copy, cli

    monkeypatch.setattr(app_copy, "deploy", lambda *a, **kw: pytest.fail("deployed"))
    env = tmp_path / "staging"
    env.mkdir()
    if info is not None:
        (env / "info.yaml").write_text(yaml.safe_dump(info), encoding="utf-8")
    config = SimpleNamespace(deploy_envs_dir=tmp_path, repo_root=tmp_path, meta=SimpleNamespace(name="site"))
    runtime = (info or {}).get("runtime", "compose")
    assert cli.route(Namespace(env_command="deploy"), config, "staging", runtime) == 2
    assert "dk staging deploy: only for a copy of an app" in capsys.readouterr().err


class Recorder:
    """Answers each ssh like a server whose copy comes up after ``healthy_after`` asks."""

    def __init__(self, healthy_after: int = 1, failed: str = "", pushed: bool = True):
        self.calls: list[tuple[str, str, bytes | None]] = []
        self.healthy_after, self.failed, self.pushed = healthy_after, failed, pushed
        self.asks = 0

    def __call__(self, argv, *, input=None, tty=False):
        login, command = argv[-2].split("@")[0], argv[-1]
        self.calls.append((login, command, input))
        out = b""
        if "podman secret create" in command and self.pushed:
            out = b"".join(b"pushed " + line.split(b" ")[0] + b"\n" for line in (input or b"").splitlines())
        elif "curl" in command:
            self.asks += 1
            out = b"200" if self.asks > self.healthy_after else b"502"
        elif "--failed" in command:
            out = self.failed.encode()
        return subprocess.CompletedProcess(argv, 0, out, b"")


def _deploy(rec: Recorder, **kw):
    app = parse_app_copy(INFO)
    return deploy(
        Host("shared-1.example", runner=rec), "pstaging", app, account_port=20010,
        name="staging.example", tree=b"TAR", commit=COMMIT,
        secrets=[("partisipa-staging-dotenv", "DATABASE_URL=postgres://u:s3cret@db/app")],
        sleep=lambda s: None, **kw,
    )  # fmt: skip


def test_every_step_runs_as_the_account_only():
    rec = Recorder()
    assert _deploy(rec) == 0
    assert {login for login, _c, _i in rec.calls} == {"pstaging"}


def test_secret_values_go_over_stdin_never_argv():
    rec = Recorder()
    _deploy(rec)
    assert not any("s3cret" in c for _l, c, _i in rec.calls)
    assert any(i and b"partisipa-staging-dotenv " in i for _l, _c, i in rec.calls)


def test_the_tree_goes_over_stdin_and_the_commit_is_recorded():
    rec = Recorder()
    _deploy(rec)
    (cmd,) = [c for _l, c, i in rec.calls if i == b"TAR"]
    assert cmd == receive_tree_command(parse_app_copy(INFO), COMMIT)
    assert f"echo {COMMIT} > $HOME/.local/share/partisipa/copies/staging/commit" in cmd


def test_order_is_tree_secrets_flags_install_publish_start():
    rec = Recorder()
    _deploy(rec)
    marks = ["tar -x", "podman secret create", "touch staging", "install-units --no-edge",
             "50-dk-port.conf", "start partisipa@staging.target"]  # fmt: skip
    firsts = [next(i for i, (_l, c, _in) in enumerate(rec.calls) if m in c) for m in marks]
    assert firsts == sorted(firsts)


def test_the_copy_is_published_on_the_accounts_loopback_port_only():
    files = dk_files(parse_app_copy(INFO), 20010)
    assert "PublishPort=127.0.0.1:20010:80\n" in files["partisipa@.pod.d/50-dk-port.conf"]
    assert "NetworkName=edge-net" in files["edge-net.network"]


def test_flags_are_touched_and_nothing_there_is_removed():
    cmd = flags_command(parse_app_copy(INFO))
    assert cmd.endswith("touch staging restore-from-production")
    assert "rm " not in cmd and "delete" not in cmd  # the app's db-restored lives there


def test_a_failed_unit_fails_the_deploy():
    assert _deploy(Recorder(healthy_after=99, failed="partisipa-image@staging.service\n")) == 1


def test_waiting_gives_up_after_the_budget():
    assert _deploy(Recorder(healthy_after=99), wait_s=60, poll_s=20) == 1


def test_a_secret_the_server_did_not_confirm_fails():
    with pytest.raises(HostError, match="not pushed"):
        _deploy(Recorder(pushed=False))


@pytest.mark.parametrize(
    "change, message",
    [
        ({"units": "../elsewhere"}, "inside the project"),
        ({"copy": "Staging"}, "copy must be"),
        ({"flags": ["x; rm -rf ~"]}, "flags"),
        ({"health": "/x;id"}, "health"),
        ({"ref": ""}, "ref is required"),
    ],
)
def test_bad_settings_are_refused(change, message):
    with pytest.raises(AppCopyError, match=message):
        parse_app_copy({"app_copy": {**INFO["app_copy"], **change}})


def test_secrets_are_named_for_the_set_and_copy():
    app = parse_app_copy(INFO)
    assert secret_values(app, {"app_copy": {"dotenv": "X=1"}}) == [("partisipa-staging-dotenv", "X=1")]
    with pytest.raises(AppCopyError, match="no app_copy"):
        secret_values(app, {})


def test_a_running_copy_is_restarted_so_it_runs_the_new_tree():
    from catalpa_tooling.fcos.app_copy import start_command

    cmd = start_command(parse_app_copy(INFO))
    assert (
        "if systemctl --user is-active --quiet partisipa@staging.target; "
        "then systemctl --user restart partisipa@staging.target; "
        "else systemctl --user start partisipa@staging.target; fi"
    ) in cmd
    assert "--no-block" not in cmd and "stop" not in cmd


def test_a_unit_listed_in_may_fail_is_reported_not_fatal(capsys):
    info = {"app_copy": {**INFO["app_copy"], "may_fail": ["post-migration-tasks"]}}
    rec = Recorder(healthy_after=2, failed="partisipa-post-migration-tasks@staging.service\n")
    app = parse_app_copy(info)
    rc = deploy(
        Host("h", runner=rec), "pstaging", app, account_port=20010, name="s", tree=b"T",
        commit=COMMIT, secrets=[("partisipa-staging-dotenv", "X=1")], sleep=lambda s: None,
    )  # fmt: skip
    assert rc == 0
    assert "partisipa-post-migration-tasks@staging.service failed (may_fail)" in capsys.readouterr().err
    # Any other unit's failure still fails it.
    rec = Recorder(healthy_after=2, failed="partisipa-migrate@staging.service\n")
    assert deploy(
        Host("h", runner=rec), "pstaging", app, account_port=20010, name="s", tree=b"T",
        commit=COMMIT, secrets=[("partisipa-staging-dotenv", "X=1")], sleep=lambda s: None,
    ) == 1  # fmt: skip
