"""A copy of an app that ships its own units, in its own account on a shared server."""

from __future__ import annotations

import os
import subprocess

import pytest
import yaml

from dataclasses import replace

from catalpa_tooling.fcos.app_copy import (
    AppCopyError,
    build_command,
    check_declaration,
    deploy,
    dk_files,
    drop_account_files_command,
    flags_command,
    forget_command,
    keep_command,
    in_sync_command,
    logs_command,
    parse_app_copy,
    put_back_command,
    receive_tree_command,
    root_files_script,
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

    def __init__(self, healthy_after: int = 1, failed: str = "", pushed: bool = True, synced: bool = False,
                 podman: str = "6.2.1", exits: dict[str, tuple[int, bytes]] | None = None):
        self.exits = exits or {}
        self.synced, self.podman = synced, podman
        self.app_toml = b""
        self.installed = b""
        self.restarts, self.restarted = 0, True  # restarted: whether a start really happens
        self.calls: list[tuple[str, str, bytes | None]] = []
        self.healthy_after, self.failed, self.pushed = healthy_after, failed, pushed
        self.asks = 0

    def __call__(self, argv, *, input=None, tty=False):
        login, command = argv[-2].split("@")[0], argv[-1]
        self.calls.append((login, command, input))
        out = b""
        if "podman secret create" in command and self.pushed:
            out = b"".join(b"pushed " + line.split(b" ")[0] + b"\n" for line in (input or b"").splitlines())
        elif command.startswith("cat ") and "app.toml" in command:
            out = self.app_toml
        elif "install-units" in command:
            out = self.installed
        elif "podman version" in command:
            out = self.podman.encode()
        elif "sha256sum" in command:
            out = b"same" if self.synced else b"differs"
        elif "curl" in command:
            self.asks += 1
            out = b"200" if self.asks > self.healthy_after else b"502"
        elif "--failed" in command:
            out = self.failed.encode()
        elif "systemctl --user show" in command:
            out = f"ActiveState=active\nActiveEnterTimestampMonotonic={self.restarts}\n".encode()
        if "start partisipa@staging.target" in command and self.restarted:
            self.restarts += 1
        for part, (code, err) in self.exits.items():
            if part in command:
                if isinstance(err, BaseException):
                    raise err
                return subprocess.CompletedProcess(argv, code, b"", err)
        return subprocess.CompletedProcess(argv, 0, out, b"")


def _deploy(rec: Recorder, info=INFO, **kw):
    app = replace(parse_app_copy(info), health="/healthz")
    return deploy(
        Host("shared-1.example", runner=rec), "pstaging", app, account_uid=1001, account_port=20010,
        name="staging.example", tree=b"TAR", commit=COMMIT,
        secrets=[("partisipa-staging-dotenv", "DATABASE_URL=postgres://u:s3cret@db/app")],
        sleep=lambda s: None, **kw,
    )  # fmt: skip


def test_only_dks_own_quadlet_files_are_written_as_root():
    rec = Recorder()
    assert _deploy(rec) == 0
    ((login, command, script),) = [c for c in rec.calls if c[0] != "pstaging"]
    assert (login, command) == ("core", "sudo sh -s")
    assert script.decode() == root_files_script(dk_files(parse_app_copy(INFO), 20010), 1001)


def test_a_deploy_that_changes_no_root_file_needs_only_the_accounts_login():
    rec = Recorder(synced=True)
    assert _deploy(rec) == 0
    assert {login for login, _c, _i in rec.calls} == {"pstaging"}


def _run_in(tmp_path, command: str, monkeypatch) -> str:
    """Run a server command here, with the account's folders under tmp_path."""
    import catalpa_tooling.fcos.app_copy as ac

    monkeypatch.setattr(ac, "quadlet_dir", lambda uid: str(tmp_path / "root"))
    r = subprocess.run(["sh", "-c", command()], capture_output=True, text=True,
                       env={**os.environ, "HOME": str(tmp_path / "home")})  # fmt: skip
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_the_root_files_are_written_then_found_in_sync(tmp_path, monkeypatch):
    (tmp_path / "root").mkdir()
    files = dk_files(parse_app_copy(INFO), 20010)
    assert _run_in(tmp_path, lambda: in_sync_command(files, 1001), monkeypatch) == "differs"
    _run_in(tmp_path, lambda: root_files_script(files, 1001), monkeypatch)
    written = {str(p.relative_to(tmp_path / "root")): p.read_text() for p in (tmp_path / "root").rglob("*") if p.is_file()}
    assert written == files
    assert _run_in(tmp_path, lambda: in_sync_command(files, 1001), monkeypatch) == "same"
    other = dk_files(parse_app_copy(INFO), 20020)
    assert _run_in(tmp_path, lambda: in_sync_command(other, 1001), monkeypatch) == "differs"


def test_only_dks_own_stale_files_leave_the_accounts_folder(tmp_path, monkeypatch):
    files = dk_files(parse_app_copy(INFO), 20010)
    folder = tmp_path / "home/.config/containers/systemd"
    (folder / "partisipa@.pod.d").mkdir(parents=True)
    (folder / "partisipa@.pod.d/50-dk-port.conf").write_text(files["partisipa@.pod.d/50-dk-port.conf"])
    (folder / "edge-net.network").write_text("[Network]\n# somebody else's\n")
    _run_in(tmp_path, lambda: drop_account_files_command(files), monkeypatch)
    assert not (folder / "partisipa@.pod.d/50-dk-port.conf").exists()
    assert (folder / "edge-net.network").exists()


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


def test_order_is_publish_tree_flags_install_build_secrets_start():
    rec = Recorder()
    _deploy(rec)
    marks = ["podman version", "sudo sh -s", "tar -x", "touch staging", "install-units --no-edge",
             "bin/build-image\" staging",
             "podman secret create", "start partisipa@staging.target"]  # fmt: skip
    firsts = [next(i for i, (_l, c, _in) in enumerate(rec.calls) if m in c) for m in marks]
    assert firsts == sorted(firsts)


def test_the_copy_is_published_on_the_accounts_loopback_port_only():
    files = dk_files(parse_app_copy(INFO), 20010)
    assert "PublishPort=127.0.0.1:20010:80\n" in files["partisipa@.pod.d/50-dk-port.conf"]
    assert "NetworkName=edge-net" in files["edge-net.network"]


FOLLOW = {"app_copy": {**INFO["app_copy"], "follow_images": {
    "frontend": "ghcr.io/example/app/frontend:staging", "backend": "ghcr.io/example/app/backend:staging",
}}}  # fmt: skip


def _flags_after(tmp_path, monkeypatch, info) -> dict[str, str]:
    folder = tmp_path / "home/.config/partisipa/copies/staging"
    _run_in(tmp_path, lambda: flags_command(parse_app_copy(info)), monkeypatch)
    return {p.name: p.read_text() for p in folder.iterdir()}


def test_a_deploy_drops_the_images_the_copy_moved_to_and_keeps_the_apps_state(tmp_path, monkeypatch):
    folder = tmp_path / "home/.config/partisipa/copies/staging"
    folder.mkdir(parents=True)
    for name in ("backend-image", "frontend-image", "db-restored", "after-restore-done"):
        (folder / name).write_text("old")
    assert _flags_after(tmp_path, monkeypatch, FOLLOW) == {
        "db-restored": "old", "after-restore-done": "old", "staging": "", "restore-from-production": "",
        "follow-images": "backend ghcr.io/example/app/backend:staging\n"
                         "frontend ghcr.io/example/app/frontend:staging\n",
    }  # fmt: skip
    # An env that no longer follows a tag stops.
    assert "follow-images" not in _flags_after(tmp_path, monkeypatch, INFO)


def test_the_list_is_written_before_install_units_reads_it():
    rec = Recorder()
    _deploy(rec, FOLLOW)
    commands = [c for _l, c, _i in rec.calls]
    written = next(i for i, c in enumerate(commands) if "> $HOME/.config/partisipa/copies/staging/follow-images" in c)
    assert written < next(i for i, c in enumerate(commands) if "install-units" in c)


def test_the_registry_login_stays_and_its_token_is_never_in_a_command():
    rec = Recorder()
    _deploy(rec, FOLLOW, registries={"ghcr.io": ("bot", "t0ken")})
    ((login, command, given),) = [c for c in rec.calls if "podman login" in c[1]]
    assert login == "pstaging" and given == b"t0ken" and '--authfile "$HOME/.config/containers/auth.json"' in command
    assert not any("t0ken" in c for _l, c, _i in rec.calls)


def test_a_refused_registry_login_stops_before_the_copy_changes_and_hides_the_token():
    rec = Recorder(exits={"podman login": (1, b"denied for t0ken")})
    with pytest.raises(HostError, match="denied for <token>"):
        _deploy(rec, FOLLOW, registries={"ghcr.io": ("bot", "t0ken")})
    assert not any("tar -x" in c or "sudo" in c for _l, c, _i in rec.calls)


def test_followed_images_that_cannot_be_pulled_stop_the_deploy_before_it_changes_anything():
    rec = Recorder(exits={"podman pull": (1, b"authentication required")})
    with pytest.raises(HostError, match="authentication required"):
        _deploy(rec, FOLLOW, registries={"ghcr.io": ("bot", "t0ken")})
    commands = [c for _l, c, _i in rec.calls]
    (pull,) = [c for c in commands if "podman pull" in c]
    assert "app/backend:staging" in pull and "app/frontend:staging" in pull
    assert any("podman login" in c for c in commands[: commands.index(pull)])
    assert not any("tar -x" in c or "sudo" in c for c in commands)
    # Nothing to pull for a copy that follows no tag.
    _deploy(rec := Recorder(), INFO)
    assert not any("podman pull" in c for _l, c, _i in rec.calls)


def test_a_start_cut_off_by_the_copy_moving_itself_is_waited_out():
    cut = {"start partisipa@": (1, b"Job for partisipa@staging.target canceled.")}
    assert _deploy(Recorder(exits=cut), FOLLOW) == 0
    with pytest.raises(HostError, match="canceled"):
        _deploy(Recorder(exits=cut), INFO)


@pytest.mark.parametrize("code, err", [(255, b"Connection reset by peer"), (1, b"Unit not found")])
def test_a_restart_that_never_happened_is_not_a_success(code, err):
    rec = Recorder(healthy_after=0, exits={"start partisipa@": (code, err)})
    rec.restarted = False  # the old copy goes on answering 200
    with pytest.raises(HostError):
        _deploy(rec, FOLLOW)


def test_the_old_copys_page_does_not_count(capsys):
    rec = Recorder(healthy_after=0, exits={"start partisipa@": (1, b"Job for partisipa@staging.target canceled.")})
    rec.restarted = False
    assert _deploy(rec, FOLLOW, wait_s=40) == 1
    assert "hasn't restarted" in capsys.readouterr().err


def test_a_failed_look_for_new_images_does_not_fail_the_deploy():
    failed = "partisipa-follow@staging.service\n"
    assert _deploy(Recorder(failed=failed), FOLLOW) == 0
    assert _deploy(Recorder(failed=failed), INFO) == 1


@pytest.mark.parametrize("image", ["ghcr.io/x/y", "ghcr.io/x/y@sha256:" + "a" * 64, "y:staging", "ghcr.io/x/y:a;id"])
def test_a_followed_image_is_a_full_name_with_a_tag(image):
    with pytest.raises(AppCopyError, match="follow_images.backend"):
        parse_app_copy({"app_copy": {**INFO["app_copy"], "follow_images": {"backend": image}}})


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
    assert _deploy(rec, info) == 0
    assert "partisipa-post-migration-tasks@staging.service failed (not fatal)" in capsys.readouterr().err
    # Any other unit's failure still fails it.
    assert _deploy(Recorder(healthy_after=2, failed="partisipa-migrate@staging.service\n"), info) == 1


def test_a_failed_unit_fails_the_deploy_even_when_the_page_answers(capsys):
    assert _deploy(Recorder(healthy_after=0, failed="partisipa-migrate@staging.service\n")) == 1
    assert "partisipa-migrate@staging.service" in capsys.readouterr().err


@pytest.mark.parametrize("version", ["6.0.9", "5.8.4", ""])
def test_an_older_podman_is_refused_before_anything_changes(version):
    rec = Recorder(podman=version)
    with pytest.raises(HostError, match="need 6.1"):
        _deploy(rec)
    assert len(rec.calls) == 1


def test_podman_6_1_and_10_0_are_new_enough():
    assert _deploy(Recorder(podman="6.1.0")) == 0
    assert _deploy(Recorder(podman="10.0.0")) == 0


# --- what the app declares ----------------------------------------------------------------------

DECLARED = {"set": "partisipa", "health": "/up", "secrets": ["dotenv", "postgres-password"],
            "optional_secrets": ["pgbackrest"], "address_key": "DOMAIN"}  # fmt: skip
GIVEN = [("partisipa-staging-dotenv", "A=1\nDOMAIN='staging.example'\n"),
         ("partisipa-staging-postgres-password", "x")]  # fmt: skip


def _check(declared=DECLARED, given=GIVEN, info=INFO):
    return check_declaration(parse_app_copy(info), declared, given, "staging.example")


def test_the_health_page_is_the_apps_unless_info_yaml_names_one():
    assert _check().health == "/up"
    assert _check(declared={}).health == "/healthz"
    assert _check(info={"app_copy": {**INFO["app_copy"], "health": "/mine"}}).health == "/mine"


def test_an_optional_secret_may_be_given_or_left_out():
    assert _check(given=[*GIVEN, ("partisipa-staging-pgbackrest", "k")])


@pytest.mark.parametrize("value", ["https://staging.example/x", "staging.example:8443"])
def test_the_address_may_be_a_url_or_carry_a_port(value):
    assert _check(given=[("partisipa-staging-dotenv", f"DOMAIN={value}"), GIVEN[1]])


@pytest.mark.parametrize(
    "declared, given, message",
    [
        ({**DECLARED, "set": "other"}, GIVEN, "declares 'other'"),
        (DECLARED, GIVEN[:1], "lacks partisipa-staging-postgres-password"),
        (DECLARED, [*GIVEN, ("partisipa-staging-typo", "x")], "gives partisipa-staging-typo"),
        (DECLARED, [("partisipa-staging-dotenv", "A=1"), GIVEN[1]], "DOMAIN, which the copy's dotenv doesn't set"),
        (DECLARED, [("partisipa-staging-dotenv", "DOMAIN=live.example"), GIVEN[1]], "'live.example'"),
        ({**DECLARED, "health": "/x;id"}, GIVEN, "health"),
    ],
)
def test_a_copy_that_cannot_run_is_refused(declared, given, message):
    with pytest.raises(AppCopyError, match=message):
        _check(declared, given)


# --- ps and logs, and the command line -------------------------------------------------------------


def test_logs_are_one_units_or_the_whole_copys():
    app = parse_app_copy(INFO)
    assert logs_command(app, ["backend", "-f", "-n", "50"], prog="x") == (
        "journalctl --user --no-pager -u partisipa-backend@staging.service -n 50 -f", True
    )  # fmt: skip
    command, follow = logs_command(app, [], prog="x")
    assert command == "journalctl --user --no-pager -u 'partisipa*@staging.*'" and not follow
    with pytest.raises(AppCopyError, match="unit name"):
        logs_command(app, ["x;id"], prog="x")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A repo with one app_copy env; returns (run the env's command, what reached the server)."""
    import argparse
    from types import SimpleNamespace

    from catalpa_tooling.fcos import cli
    from catalpa_tooling.fcos import host as h

    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsO x"
    files = {
        "docker/hosts/s1/host.yaml": yaml.safe_dump({
            "hostname": "s1", "admin_keys": [key], "ssh_authorized_keys": [key], "edge": {"tls": "internal"},
            "accounts": [{"name": "pstaging", "slot": 1, "project": "partisipa", "env": "staging",
                          "names": ["staging.example"]}],
        }),
        "docker/envs/staging/info.yaml": yaml.safe_dump({
            "runtime": "quadlet", "host": "docker/hosts/s1", "docker_host": "ssh://pstaging@s1.example",
            "app_copy": {**INFO["app_copy"], "ref": "HEAD"},
        }),
        "infra/quadlets/app.toml": 'set = "partisipa"\nsecrets = ["dotenv"]\naddress_key = "DOMAIN"\n',
    }  # fmt: skip
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], check=True)
    rec = Recorder()
    monkeypatch.setattr(h, "host_from_docker_host", lambda *_a: Host("s1.example", runner=rec))
    monkeypatch.setattr("catalpa_tooling.ssh_known_hosts.ensure_known_host", lambda *_a, **_k: 0)
    creds = {"app_copy": {"dotenv": "DOMAIN=staging.example"}}
    monkeypatch.setattr(cli, "_credentials", lambda *_a: creds)
    config = SimpleNamespace(
        repo_root=tmp_path, deploy_envs_dir=tmp_path / "docker/envs", meta=SimpleNamespace(name="partisipa")
    )

    def command(cmd=None, **kw):
        return cli.route_app_copy(argparse.Namespace(env_command=cmd, **kw), config, "staging")

    return SimpleNamespace(run=command, server=rec, creds=creds, info=tmp_path / "docker/envs/staging/info.yaml",
                           host=tmp_path / "docker/hosts/s1/host.yaml")  # fmt: skip


def test_dk_deploy_runs_the_whole_deploy(project):
    assert project.run("deploy", wait=0) == 1  # the page isn't up at the first ask, and wait is 0
    project.server.healthy_after = 0
    assert project.run("deploy", wait=0) == 0
    assert any("start partisipa@staging.target" in c for _l, c, _i in project.server.calls)


def test_a_dry_run_reaches_no_server(project, capsys):
    assert project.run("deploy", dry_run=True) == 0
    assert project.run(implicit_compose_argv=["logs"], dry_run=True) == 0
    assert project.server.calls == [] and "would deploy HEAD" in capsys.readouterr().err


def test_settings_for_another_address_reach_no_server(project, capsys):
    project.creds["app_copy"]["dotenv"] = "DOMAIN=live.example"
    assert project.run("deploy") == 1
    assert project.server.calls == [] and "live.example" in capsys.readouterr().err


def _publish(project, rel: str, line: str) -> None:
    repo = project.host.parents[3]
    unit = repo / "infra/quadlets" / rel
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(f"[Pod]\n{line}\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    for args in (["add", "-A"], ["commit", "-qm", "unit"]):
        subprocess.run([*git, *args], check=True)


@pytest.mark.parametrize(
    "value",
    [
        "127.0.0.1:20021:5432", "127.0.0.1:20020:5432", "127.0.0.1:20010:80", "0.0.0.0:20011:5432", "20011:5432",
        "5432", "127.0.0.1::5432", "127.0.0.1:20011:5432/udp", "127.0.0.1:20011-20025:11-25", "127.0.0.1:%i:5432",
    ],
    ids=["another-accounts", "just-past-the-last", "dks-own", "every-address", "no-address", "any-port",
         "loopback-any-port", "udp", "range", "specifier"],
)  # fmt: skip
def test_a_port_the_firewall_does_not_keep_to_the_account_is_refused(project, capsys, value):
    _publish(project, "units/partisipa-db@.pod", f"PublishPort={value}")
    assert project.run("deploy", wait=0) == 1
    err = capsys.readouterr().err
    assert project.server.calls == [] and f"units/partisipa-db@.pod: PublishPort={value} " in err
    assert "from 20011 to 20019" in err


@pytest.mark.parametrize("rel", ["a.container", "a.kube", "deep/a@.pod.d/10-port.conf"])
def test_every_kind_of_quadlet_file_is_checked_for_ports(project, rel):
    _publish(project, rel, " PublishPort = 8080:80")
    assert project.run("deploy", dry_run=True) == 1


@pytest.mark.parametrize(
    "rel, line",
    [
        ("a.pod", "PublishPort=127.0.0.1:20011:5432"), ("a.pod", "PublishPort=[::1]:20019:5432/tcp"),
        ("a.pod", "PublishPort="), ("a.pod", "#PublishPort=8080:80"), ("README.md", "PublishPort=8080:80"),
        ("../elsewhere/a.pod", "PublishPort=8080:80"),
    ],
    ids=["first", "last-ipv6", "cleared", "comment", "not-a-unit", "not-the-apps-units"],
)  # fmt: skip
def test_the_accounts_own_ports_and_lines_quadlet_does_not_read_are_let_through(project, rel, line):
    _publish(project, rel, line)
    assert project.run("deploy", dry_run=True) == 0


def test_ps_and_logs_run_as_the_account(project):
    assert project.run(implicit_compose_argv=["ps"]) == 0
    assert project.run(implicit_compose_argv=["logs", "backend"]) == 0
    (ps, logs) = project.server.calls
    assert ps[0] == logs[0] == "pstaging"
    assert "list-units" in ps[1] and "partisipa-backend@staging.service" in logs[1]


def test_commands_that_would_drive_another_runtime_are_refused(project):
    for ns in ({"cmd": "apply"}, {"cmd": None}, {"cmd": "secrets", "secrets_command": "push"},
               {"cmd": None, "implicit_compose_argv": ["up", "-d"]}):  # fmt: skip
        assert project.run(**ns) == 2
    assert project.server.calls == []
    assert project.run("info") is None and project.run("secrets") is None


def _follow(project, image: str) -> None:
    info = yaml.safe_load(project.info.read_text())
    info["app_copy"]["follow_images"] = {"backend": image}
    project.info.write_text(yaml.safe_dump(info))


def test_following_a_private_registry_needs_its_login_in_credentials(project, capsys):
    _follow(project, "ghcr.io/example/app/backend:staging")
    assert project.run("deploy") == 1
    assert project.server.calls == [] and "registry_token" in capsys.readouterr().err
    project.server.healthy_after = 0
    project.creds.update(registry_user="bot", registry_token="t0ken")
    assert project.run("deploy") == 0
    assert any("podman login" in c for _l, c, _i in project.server.calls)


def test_a_test_registry_without_logins_needs_none(project):
    _follow(project, "registry.example:5000/app/backend:staging")
    host = yaml.safe_load(project.host.read_text())
    project.host.write_text(yaml.safe_dump({**host, "insecure_registries": ["registry.example:5000"]}))
    project.server.healthy_after = 0
    assert project.run("deploy") == 0
    assert not any("podman login" in c for _l, c, _i in project.server.calls)
    # A login that is given is used all the same: a test registry may want one.
    project.creds.update(registry_user="bot", registry_token="t0ken")
    assert project.run("deploy") == 0
    assert any("podman login" in c and "registry.example:5000" in c for _l, c, _i in project.server.calls)


# --- a redeploy builds before it restarts -----------------------------------------------------------


def test_ctrl_c_during_the_build_is_undone_too():
    rec = Recorder(exits={"bin/build-image": (0, KeyboardInterrupt())})
    with pytest.raises(KeyboardInterrupt):
        _deploy(rec)
    commands = [c for _l, c, _i in rec.calls]
    assert put_back_command(parse_app_copy(INFO)) in commands and commands[-1].startswith("rmdir ")


def test_a_put_back_that_cannot_run_says_to_deploy_again():
    rec = Recorder(exits={"bin/build-image": (255, b""), "before/src; rm -rf": (255, b"")})
    with pytest.raises(HostError, match="could not be put back.*deploy again"):
        _deploy(rec)


def test_secrets_that_fail_are_undone_as_far_as_they_can_be(capsys):
    with pytest.raises(HostError, match="settings are back, .*deploy again; some secrets may already be the new ones"):
        _deploy(rec := Recorder(pushed=False))
    assert put_back_command(parse_app_copy(INFO)) in [c for _l, c, _i in rec.calls]
    assert not any("start partisipa@staging.target" in c for _l, c, _i in rec.calls)


def test_the_copy_does_not_move_itself_during_a_deploy():
    rec = Recorder(exits={"bin/build-image": (1, b"")})
    with pytest.raises(HostError):
        _deploy(rec, FOLLOW)
    commands = [c for _l, c, _i in rec.calls]
    stop = next(i for i, c in enumerate(commands) if "stop partisipa-follow@staging.timer partisipa-follow@staging.service" in c)
    keep = commands.index(keep_command(parse_app_copy(FOLLOW)))
    back = commands.index(put_back_command(parse_app_copy(FOLLOW)))
    again = next(i for i, c in enumerate(commands) if "start partisipa-follow@staging.timer" in c)
    assert stop < keep < back < again


def test_a_second_deploy_at_once_is_refused_and_leaves_the_firsts_lock():
    rec = Recorder(exits={"/lock": (1, b"File exists")})
    with pytest.raises(HostError, match="another deploy.*rmdir"):
        _deploy(rec)
    assert not any("tar -x" in c or c.startswith("rmdir") for _l, c, _i in rec.calls)


def test_the_lock_goes_when_the_deploy_ends():
    rec = Recorder()
    _deploy(rec)
    assert sum(c.startswith("rmdir ") for _l, c, _i in rec.calls) == 1


def test_what_install_units_said_is_shown(capsys):
    rec = Recorder()
    rec.installed = b"podman 6.2.1\nkept the installed units (version 15)\n"
    _deploy(rec)
    assert "kept the installed units (version 15)" in capsys.readouterr().err


def test_an_unfinished_deploys_copy_of_what_runs_is_kept(tmp_path, monkeypatch):
    data = tmp_path / "home/.local/share/partisipa/copies/staging"
    (data / "src").mkdir(parents=True)
    (data / "src/a").write_text("running")
    (data / "commit").write_text("1")
    app = parse_app_copy(INFO)
    _run_in(tmp_path, lambda: keep_command(app), monkeypatch)
    (data / "src/a").write_text("never started")  # cut off here; the next deploy begins
    _run_in(tmp_path, lambda: keep_command(app), monkeypatch)
    _run_in(tmp_path, lambda: put_back_command(app), monkeypatch)
    assert (data / "src/a").read_text() == "running"


@pytest.mark.parametrize("step", ["tar -x", "install-units", "bin/build-image"])
def test_a_failure_before_the_restart_leaves_the_running_copy_and_its_secrets_alone(step):
    rec = Recorder(exits={step: (1, b"")})
    with pytest.raises(HostError, match="settings are back"):
        _deploy(rec)
    commands = [c for _l, c, _i in rec.calls]
    assert put_back_command(parse_app_copy(INFO)) in commands
    assert not any("podman secret create" in c or "start partisipa@" in c for c in commands)


def _tree(tmp_path) -> dict[str, str]:
    home = tmp_path / "home"
    return {str(p.relative_to(home)): p.read_text() for p in home.rglob("*") if p.is_file()}


@pytest.mark.parametrize("followed", [True, False])
def test_a_deploy_that_stops_before_the_restart_is_undone_exactly(tmp_path, monkeypatch, followed):
    import io
    import tarfile

    data = tmp_path / "home/.local/share/partisipa/copies/staging"
    flags = tmp_path / "home/.config/partisipa/copies/staging"
    (data / "src").mkdir(parents=True)
    flags.mkdir(parents=True)
    (data / "src/old.py").write_text("old")
    (data / "commit").write_text("b" * 40 + "\n")
    (flags / "db-restored").write_text("kept")
    (flags / "staging").write_text("")  # restore-from-production is new in this deploy
    if followed:
        (flags / "backend-image").write_text("x@sha256:1")
        (flags / "follow-images").write_text("backend x:staging")
    before = _tree(tmp_path)

    app = parse_app_copy(FOLLOW)
    _run_in(tmp_path, lambda: keep_command(app), monkeypatch)
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w") as t:
        t.addfile(tarfile.TarInfo("new.py"), io.BytesIO())
    subprocess.run(["sh", "-c", receive_tree_command(app, COMMIT)], input=tar.getvalue(), check=True,
                   env={**os.environ, "HOME": str(tmp_path / "home")})  # fmt: skip
    _run_in(tmp_path, lambda: flags_command(app), monkeypatch)
    assert (data / "src/new.py").exists() and not (data / "src/old.py").exists()
    _run_in(tmp_path, lambda: put_back_command(app), monkeypatch)
    assert _tree(tmp_path) == before


def test_a_deploy_that_sent_everything_forgets_what_it_set_aside(tmp_path, monkeypatch):
    app = parse_app_copy(INFO)
    rec = Recorder()
    _deploy(rec)
    commands = [c for _l, c, _i in rec.calls]
    pushed = next(i for i, c in enumerate(commands) if "podman secret create" in c)
    restarted = next(i for i, c in enumerate(commands) if "start partisipa@staging.target" in c)
    assert pushed < commands.index(forget_command(app)) < restarted
    _run_in(tmp_path, lambda: keep_command(app), monkeypatch)
    assert list(tmp_path.rglob("before"))
    _run_in(tmp_path, lambda: forget_command(app), monkeypatch)
    assert not list(tmp_path.rglob("before*"))


def test_forgetting_cut_off_halfway_leaves_nothing_to_put_back(tmp_path, monkeypatch):
    app = parse_app_copy(INFO)
    _run_in(tmp_path, lambda: keep_command(app), monkeypatch)
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "rm").write_text('#!/bin/sh\n[ ! -e "$2" ]\n')  # the connection goes as it starts to delete
    (stub / "rm").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub}:{os.environ['PATH']}")
    _run_in(tmp_path, lambda: forget_command(app) + " || true", monkeypatch)
    assert not list(tmp_path.rglob("before"))


def test_a_first_deploy_has_nothing_to_set_aside(tmp_path, monkeypatch):
    _run_in(tmp_path, lambda: keep_command(parse_app_copy(INFO)), monkeypatch)


@pytest.mark.parametrize("active, script, builds", [(True, True, True), (False, True, False), (True, False, False)])
def test_only_a_running_copy_with_the_script_is_built_first(tmp_path, monkeypatch, active, script, builds):
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "systemctl").write_text(f"#!/bin/sh\nexit {0 if active else 3}\n")
    (stub / "systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub}:{os.environ['PATH']}")
    if script:
        built = tmp_path / "home/.config/partisipa/bin/build-image"
        built.parent.mkdir(parents=True)
        built.write_text("#!/bin/sh\necho built $1\n")
        built.chmod(0o755)
    out = _run_in(tmp_path, lambda: build_command(parse_app_copy(INFO)), monkeypatch)
    assert out == ("built staging" if builds else "")


# --- refresh-data ---------------------------------------------------------------------------------


def test_refresh_data_runs_the_apps_script_then_starts_and_waits(project):
    project.server.healthy_after = 0
    assert project.run("refresh-data", yes=True, wait=0) == 0
    commands = [c for _l, c, _i in project.server.calls]
    marks = ["bin/refresh-data\" staging", "start partisipa@staging.target", "curl"]
    at = [next(i for i, c in enumerate(commands) if m in c) for m in marks]
    assert at == sorted(at) and {login for login, _c, _i in project.server.calls} == {"pstaging"}


def test_a_failed_refresh_leaves_the_copy_stopped(project, capsys):
    project.server.exits = {"bin/refresh-data": (2, b"")}
    assert project.run("refresh-data", yes=True) == 1
    assert not any("start partisipa@" in c for _l, c, _i in project.server.calls)
    assert "refresh-data failed (2)" in capsys.readouterr().err


def test_refresh_data_asks_first(project, monkeypatch):
    monkeypatch.setattr("catalpa_tooling.cli_confirm.confirm_yes_default_no", lambda _q: False)
    assert project.run("refresh-data") == 1
    assert project.server.calls == []
    assert project.run("refresh-data", dry_run=True) == 0
    assert project.server.calls == []


def test_refresh_data_is_only_for_a_copy(project, capsys):
    info = yaml.safe_load(project.info.read_text())
    del info["app_copy"]
    project.info.write_text(yaml.safe_dump(info))
    assert project.run("refresh-data") == 2
    assert "app_copy" in capsys.readouterr().err
    assert project.run("render") is None  # an env of another kind has the other commands


def test_the_health_page_after_a_refresh_is_the_deployed_apps(project):
    project.server.healthy_after = 0
    project.server.app_toml = b'health = "/up"'
    assert project.run("refresh-data", yes=True) == 0
    assert any("curl" in c and c.endswith("20010/up || true") for _l, c, _i in project.server.calls)
