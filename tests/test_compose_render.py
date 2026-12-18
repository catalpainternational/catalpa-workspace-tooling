"""Tooling 2.0 M7, slice 1: ``render: true`` on a compose env, and its storage-only render."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from catalpa_tooling.compose_render.cli import handle
from catalpa_tooling.compose_render.render import generated_dir, render_compose_env
from catalpa_tooling.compose_render.settings import RenderSettingError, render_enabled
from catalpa_tooling.config import load_project_config
from tests.helpers import write_minimal_tooling_tree

INFO = """name: prod
render: true
storage:
  volumes:
    caddy_data:
      path: /srv/caddy
      digitalocean:
        size_gib: 5
        filesystem: ext4
"""


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    write_minimal_tooling_tree(tmp_path)
    d = tmp_path / "docker" / "envs" / "prod"
    d.mkdir(parents=True)
    (d / "info.yaml").write_text(INFO, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return load_project_config(tmp_path)


def ns(command: str, **kw) -> argparse.Namespace:
    return argparse.Namespace(env_command=command, **kw)


def test_render_enabled() -> None:
    assert render_enabled({}) is False
    assert render_enabled({"render": False}) is False
    assert render_enabled({"render": True}) is True
    with pytest.raises(RenderSettingError, match="true or false"):
        render_enabled({"render": "yes"})
    with pytest.raises(RenderSettingError, match="always rendered"):
        render_enabled({"render": True, "runtime": "quadlet"})


def test_manifest_holds_the_storage_section(config) -> None:
    files = render_compose_env(config, "prod").files
    manifest = json.loads(files["manifest.json"])
    assert manifest["runtime"] == "compose" and [i["file"] for i in manifest["install"]] == ["manifest.json"]
    vol = manifest["storage"]["volumes"]["caddy_data"]
    assert vol == {"path": "/srv/caddy", "digitalocean": {"size_gib": 5, "filesystem": "ext4"}}


def test_render_then_check(config, capsys) -> None:
    assert handle(ns("check"), config, "prod") == 1  # nothing committed yet
    assert handle(ns("render", dry_run=True), config, "prod") == 0
    assert not generated_dir(config, "prod").exists()
    assert handle(ns("render"), config, "prod") == 0
    assert (generated_dir(config, "prod") / "manifest.json").is_file()
    assert handle(ns("check"), config, "prod") == 0
    # info.yaml changes: the committed render is stale.
    info = config.deploy_envs_dir / "prod" / "info.yaml"
    info.write_text(INFO.replace("/srv/caddy", "/srv/caddy2"), encoding="utf-8")
    assert handle(ns("check"), config, "prod") == 1
    assert "differs from a fresh render" in capsys.readouterr().err


def test_check_reports_a_compose_that_refuses_without_a_traceback(config, monkeypatch, capsys) -> None:
    """#356: `docker compose config` refusing (a credential `credentials.yaml` lacks) is a message and exit 1."""
    from catalpa_tooling.fcos.render import RenderError

    assert handle(ns("render"), config, "prod") == 0

    def refuse(*_a, **_k):
        raise RenderError(
            "docker compose config failed: required variable DJANGO_SECRET_KEY is missing a value"
        )

    monkeypatch.setattr("catalpa_tooling.compose_render.cli.declared_secret_problems_for_env", refuse)
    assert handle(ns("check"), config, "prod") == 1
    err = capsys.readouterr().err
    assert "dk prod check: docker compose config failed: required variable DJANGO_SECRET_KEY" in err


def test_host_commands_wait_for_a_committed_render(config, capsys) -> None:
    for command in ("diff", "apply"):
        assert handle(ns(command), config, "prod") == 1
    assert "not touching the host until the render is committed" in capsys.readouterr().err


def test_routed_from_the_env_command(config, capsys) -> None:
    from catalpa_tooling.cli.dk_argv import normalize_dk_env_argv
    from catalpa_tooling.dk_parser import build_dk_parser
    from catalpa_tooling.env_handlers import handle_env_command

    def run(*argv: str) -> int:
        return handle_env_command(build_dk_parser(config).parse_args(normalize_dk_env_argv(list(argv))), config)

    assert run("prod", "render") == 0
    assert run("prod", "check") == 0
    assert run("prod", "apply") == 1  # no ssh docker_host in this fixture: refused before the host
    capsys.readouterr()
    info = config.deploy_envs_dir / "prod" / "info.yaml"
    info.write_text("name: prod\nrender: maybe\n", encoding="utf-8")
    assert run("prod", "check") == 1
    assert "true or false" in capsys.readouterr().err


# --- Slice 2: the backup files ---------------------------------------------------------------

import shutil  # noqa: E402

from catalpa_tooling.compose_render import host as ch  # noqa: E402
from catalpa_tooling.compose_render.backups import secret_env_text  # noqa: E402

BERO = Path(__file__).resolve().parent / "fixtures" / "fcos" / "bero"


@pytest.fixture
def bero(tmp_path: Path):
    root = tmp_path / "bero"
    shutil.copytree(BERO, root, ignore=shutil.ignore_patterns("expected"))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    text = info.read_text(encoding="utf-8").replace("runtime: quadlet\n", "render: true\n")
    text = text.split("fcos:\n")[0] + "backups: [db, files]\n"
    text = text.replace("monitoring: zabbix\n", "")
    info.write_text(text, encoding="utf-8")
    return load_project_config(root)


def test_backups_are_rendered_as_files(bero) -> None:
    files = render_compose_env(bero, "staging").files
    manifest = json.loads(files["manifest.json"])
    dests = {i["dest"] for i in manifest["install"]}
    assert "/etc/systemd/system/bero_shape-pgbackrest-backup-full.timer" in dests
    assert "/etc/systemd/system/bero_shape-restic-files-backup.service" in dests
    assert any(d.endswith("/pgbackrest-backup.sh") for d in dests)
    assert manifest["timers"] == [
        "bero_shape-pgbackrest-backup-full.timer",
        "bero_shape-pgbackrest-backup-incr.timer",
        "bero_shape-restic-files-backup.timer",
    ]
    sf = manifest["secret_files"]
    assert sorted(sf) == [
        "/etc/bero_shape/pgbackrest-backup.secret.env",
        "/etc/bero_shape/restic-secrets/aws_credentials",
        "/etc/bero_shape/restic-secrets/region.env",
        "/etc/bero_shape/restic-secrets/restic_password",
        "/etc/bero_shape/restic-secrets/restic_repository",
    ]  # restic has no `*.secret.env` any more (#149 slice 4)
    assert all(v["mode"] == "0600" for v in sf.values())
    d = "/etc/bero_shape/restic-secrets"
    assert sf[f"{d}/restic_repository"] == {"kind": "value", "mode": "0600", "dir_mode": "0700", "key": "RESTIC_WRITE_REPOSITORY"}
    assert sf[f"{d}/aws_credentials"]["from"] == {
        "aws_access_key_id": "RESTIC_WRITE_S3_ACCESS_KEY_ID",
        "aws_secret_access_key": "RESTIC_WRITE_S3_SECRET_ACCESS_KEY",
    }
    assert sf[f"{d}/region.env"]["var"] == "AWS_DEFAULT_REGION"
    assert f"RESTIC_SECRETS_DIR={d}" in files["env/restic-files-backup.env"]
    assert "secret.env" not in files["systemd/bero_shape-restic-files-backup.service"]
    service = files["systemd/bero_shape-pgbackrest-backup-full.service"]
    assert "EnvironmentFile=-/etc/bero_shape/pgbackrest-backup.secret.env" in service
    assert "PGBR_DB_CONTAINER=bero_shape-db-1" in files["env/pgbackrest-backup.env"]
    env_files = "".join(v for k, v in files.items() if k.startswith("env/"))  # unit comments name them
    assert "RESTIC_PASSWORD" not in env_files and "RESTIC_REPOSITORY" not in env_files
    assert "PGBR_STANZA" not in env_files


def test_secret_env_text_needs_the_credentials() -> None:
    text, problems = secret_env_text("pgbackrest", {"pgbr_s3_write_stanza": "app"})
    assert problems == [] and "PGBR_STANZA=app" in text
    _t, problems = secret_env_text("pgbackrest", {})
    assert "stanza" in problems[0]
    _t, problems = secret_env_text("pgbackrest", {"pgbr_s3_write_stanza": "a\nb"})
    assert "line break" in problems[0]


def test_secret_env_text_stanza_falls_back_to_info_env() -> None:
    # A fresh host: credentials has no stanza yet (stanza-create needs a running db), info.yaml does.
    text, problems = secret_env_text("pgbackrest", {}, env={"PGBR_S3_WRITE_STANZA": "app"})
    assert problems == [] and "PGBR_STANZA=app" in text
    text, problems = secret_env_text("pgbackrest", {}, env={"pgbr_s3_write_stanza": "app"})
    assert problems == [] and "PGBR_STANZA=app" in text


def test_secret_env_text_credentials_stanza_wins_over_info_env() -> None:
    text, problems = secret_env_text(
        "pgbackrest", {"pgbr_s3_write_stanza": "from-creds"}, env={"PGBR_S3_WRITE_STANZA": "from-info"}
    )
    assert problems == [] and "PGBR_STANZA=from-creds" in text and "from-info" not in text


def test_secret_env_text_no_stanza_anywhere_names_both_places() -> None:
    _t, problems = secret_env_text("pgbackrest", {}, env={"OTHER": "x"})
    assert len(problems) == 1 and "credentials.yaml" in problems[0] and "info.yaml" in problems[0]


def _committed(bero) -> ch.Committed:
    render = render_compose_env(bero, "staging")
    gen = generated_dir(bero, "staging")
    from catalpa_tooling.fcos.render import write_render

    write_render(gen, render.files)
    return ch.load_committed(gen)


def test_plan_on_an_empty_host_then_in_sync(bero) -> None:
    c = _committed(bero)
    empty = ch.parse_state("")
    plan = ch.make_plan(c, empty)
    assert len(plan.changes) == len(c.manifest["install"])
    assert len(plan.links) == 3 and len(plan.secrets_missing) == 5
    # A host that has everything.
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={p: int(spec["mode"], 8) for p, spec in c.manifest["secret_files"].items()},
        secret_owners={p: f"0:{spec['group']}" for p, spec in c.manifest["secret_files"].items() if "group" in spec},
        links=dict(ch._timer_links(c)),
    )
    plan = ch.make_plan(c, state)
    assert plan.files_in_sync and plan.secrets_in_sync


def test_plan_removes_files_a_render_dropped_and_restarts_changed_timers(bero) -> None:
    c = _committed(bero)
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={p: int(spec["mode"], 8) for p, spec in c.manifest["secret_files"].items()},
        secret_owners={p: f"0:{spec['group']}" for p, spec in c.manifest["secret_files"].items() if "group" in spec},
        links=dict(ch._timer_links(c)),
    )
    timer = "/etc/systemd/system/bero_shape-restic-files-backup.timer"
    old = state.files[timer]
    state.files[timer] = ch.HostFile(mode=old.mode, owner="root", text=old.text + "OnBootSec=5min\n")
    old_manifest = json.loads(state.files[c.manifest_dest].text)
    old_manifest["install"].append({"dest": "/etc/systemd/system/old.timer"})
    state.files[c.manifest_dest] = ch.HostFile(mode=0o644, owner="root", text=json.dumps(old_manifest))
    plan = ch.make_plan(c, state)
    assert plan.remove == ["/etc/systemd/system/old.timer"]
    r = ch.restarts_for(c, plan)
    assert r.timers == ["bero_shape-restic-files-backup.timer"] and r.reload
    script = ch.apply_script(c, plan, r)
    assert "systemctl disable --now old.timer" in script and "rm -f /etc/systemd/system/old.timer" in script
    assert "systemctl daemon-reload" in script
    assert "systemctl restart bero_shape-restic-files-backup.timer" in script
    assert "enable --now" not in script
    assert "docker" not in script  # never touches the app's containers


def test_a_new_host_enables_its_timers(bero) -> None:
    c = _committed(bero)
    plan = ch.make_plan(c, ch.parse_state(""))
    script = ch.apply_script(c, plan, ch.restarts_for(c, plan))
    assert "systemctl enable --now bero_shape-pgbackrest-backup-full.timer" in script


def test_install_systemd_is_refused_with_render_on(bero, capsys) -> None:
    from types import SimpleNamespace

    from catalpa_tooling import compose_backups

    b = SimpleNamespace(config=bero, env_name="staging")
    rc = compose_backups._install_systemd(b, SimpleNamespace(), dry_run=False, only="pgbackrest")
    assert rc == 2 and "render: true" in capsys.readouterr().err


def test_diff_never_shows_secrets_from_an_old_env_file(bero) -> None:
    c = _committed(bero)
    env = "/etc/bero_shape/restic-files-backup.env"
    old = "RESTIC_PASSWORD=hunter2\nRESTIC_S3_SECRET_ACCESS_KEY=abc123\nRESTIC_REPOSITORY=s3:bucket/path\n"
    state = ch.parse_state("")
    state.files[env] = ch.HostFile(mode=0o600, owner="root", text=old)
    plan = ch.make_plan(c, state)
    shown = "\n".join(ch.describe_plan(plan))
    assert "hunter2" not in shown and "abc123" not in shown
    assert "RESTIC_PASSWORD=<redacted>" in shown


# --- Slice 3: the Zabbix agent ---------------------------------------------------------------

from catalpa_tooling.fcos.render import RenderError  # noqa: E402


@pytest.fixture
def bero_zabbix(bero):
    info = bero.deploy_envs_dir / "staging" / "info.yaml"
    text = info.read_text(encoding="utf-8")
    text = text.replace("env:\n", "monitoring: zabbix\nenv:\n  zabbix_docker_group_gid: \"988\"\n", 1)
    info.write_text(text, encoding="utf-8")
    return bero


def test_zabbix_files_are_rendered(bero_zabbix) -> None:
    files = render_compose_env(bero_zabbix, "staging").files
    manifest = json.loads(files["manifest.json"])
    unit = files["zabbix/bero_shape-zabbix-agent2.service"]
    assert unit.count("--env-file") == 2 and "zabbix-agent2.secret.env" in unit
    # The PSK is a read-only bind-mounted file, not an environment variable.
    assert "--mount type=bind,source=/etc/bero_shape/zabbix-agent2.psk,target=/run/secrets/zbx_tlspsk,readonly" in unit
    assert "--group-add" not in unit  # the agent has no Docker access
    env = files["zabbix/zabbix-agent2.docker.env"]
    assert "ZBX_HOSTNAME=bero-staging.example" in env and "ZBX_TLSCONNECT=psk" in env
    assert "ZBX_METADATA=docker app" in env
    assert "@@dk-secret" not in "".join(files.values())
    secret = manifest["secret_files"]["/etc/bero_shape/zabbix-agent2.secret.env"]
    assert secret == {"kind": "zabbix", "mode": "0600", "keys": ["ZBX_TLSPSKIDENTITY"]}  # no PSK in an env file
    assert manifest["secret_files"]["/etc/bero_shape/zabbix-agent2.psk"] == {"kind": "zabbix-psk", "mode": "0640", "group": 1995}
    assert "ZBX_TLSPSKFILE=/run/secrets/zbx_tlspsk" in env
    assert "ZBX_TLSPSK=" not in env
    assert manifest["services"] == ["bero_shape-zabbix-agent2-docker-ro.service", "bero_shape-zabbix-agent2.service"]
    assert "bero_shape-zabbix-agent2-backup-status.timer" in manifest["timers"]
    assert "merge_env" not in manifest  # the env file is an ordinary, whole-file install entry
    env_entry = next(e for e in manifest["install"] if e["dest"] == "/etc/bero_shape/zabbix-agent2.docker.env")
    assert env_entry["mode"] == "0600" and env_entry["file"] == "zabbix/zabbix-agent2.docker.env"
    assert "a key added on the host is removed" in env
    up = files["zabbix/99-bero_shape-userparams.conf"] if "zabbix/99-bero_shape-userparams.conf" in files else next(
        v for k, v in files.items() if k.startswith("zabbix/") and k.endswith(".conf")
    )
    assert "zabbix install" not in up.replace("as `zabbix install`", "") and "Generated by catalpa-workspace-tooling" in up
    # The agent only reads files: the same item keys, no chroot and no Docker.
    assert "UserParameter=pgbackrest.info,cat /var/lib/bero_shape-monitor/pgbackrest-info.json" in up
    assert "UserParameter=restic.snapshots,cat /var/lib/bero_shape-monitor/restic-snapshots.json" in up
    assert "chroot" not in up and "docker" not in up.replace("Docker", "")
    assert "Alias=backup.status.restic.mtime:vfs.file.time[/var/lib/bero_shape-monitor/restic-snapshots.json,modify]" in up
    # ... and a root timer runs what the userparameters used to.
    script = files["zabbix/zabbix-backup-status.sh"]
    assert "exec -i -u postgres bero_shape-db-1 pgbackrest info --output=json" in script
    # restic's status command mounts the pushed files; no secret is an --env-file or a variable
    assert (
        "--env-file /etc/bero_shape/restic-files-backup.env -v /etc/bero_shape/restic-secrets:/run/secrets:ro "
        "-e RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository -e RESTIC_PASSWORD_FILE=/run/secrets/restic_password "
        "-e AWS_SHARED_CREDENTIALS_FILE=/run/secrets/aws_credentials --env-file /etc/bero_shape/restic-secrets/region.env"
    ) in script
    assert "restic-files-backup.secret.env" not in script
    assert "chroot" not in script and 'mv "$D/.restic-snapshots.json"' in script
    dests = {e["file"]: e for e in manifest["install"]}
    assert dests["zabbix/zabbix-backup-status.sh"]["mode"] == "0755" and dests["zabbix/zabbix-backup-status.sh"]["owner"] == "root"
    assert "OnCalendar=hourly" in files["zabbix/bero_shape-zabbix-agent2-backup-status.timer"]


def test_zabbix_agent_is_unprivileged_and_pinned(bero_zabbix) -> None:
    files = render_compose_env(bero_zabbix, "staging").files
    unit = files["zabbix/bero_shape-zabbix-agent2.service"]
    for bad in ("--privileged", "--user 0", "docker.sock", "docker pull", "/proc", "/sys", "alpine-latest", "--group-add"):
        assert bad not in unit, bad
    for want in ("--user 1997:1995", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pid=host",
                 "-v /:/host/root:ro,rslave", "zabbix/zabbix-agent2:alpine-7.0.32\n"):
        assert want in unit, want
    assert "Requires=docker.service bero_shape-zabbix-agent2-docker-ro.service" in unit
    proxy = files["zabbix/bero_shape-zabbix-agent2-docker-ro.service"]
    for want in ("--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "--user 99:1995", "--group-add 988", "-v /var/run/docker.sock:/var/run/docker.sock \\\n",
                 "haproxy:3.0.32-alpine\n"):
        assert want in proxy, want
    assert "--privileged" not in proxy and "--user 0" not in proxy
    cfg = files["zabbix/zabbix-docker-ro-proxy.cfg"]
    assert "unless { method GET HEAD }" in cfg and "exec" not in cfg.replace("# ", "").split("path -m reg")[1]
    assert files["zabbix/zabbix-docker-plugin.conf"].endswith("Plugins.Docker.Endpoint=unix:///run/docker-ro/docker.sock\n")
    assert ":latest" not in "".join(files.values())


def test_zabbix_image_override_and_toggles(bero_zabbix) -> None:
    info = bero_zabbix.deploy_envs_dir / "staging" / "info.yaml"
    info.write_text(
        info.read_text(encoding="utf-8").replace(
            '  zabbix_docker_group_gid: "988"\n',
            '  zabbix_docker_group_gid: "988"\n  zabbix_image: zabbix/zabbix-agent2:alpine-7.0.31\n'
            "  zabbix_userparameter_restic: false\n",
        ),
        encoding="utf-8",
    )
    files = render_compose_env(bero_zabbix, "staging").files
    assert "zabbix/zabbix-agent2:alpine-7.0.31\n" in files["zabbix/bero_shape-zabbix-agent2.service"]
    script = files["zabbix/zabbix-backup-status.sh"]
    assert "pgbackrest" in script and "restic" not in script


def test_zabbix_needs_the_docker_group_id(bero_zabbix) -> None:
    info = bero_zabbix.deploy_envs_dir / "staging" / "info.yaml"
    info.write_text(info.read_text(encoding="utf-8").replace('  zabbix_docker_group_gid: "988"\n', ""), encoding="utf-8")
    with pytest.raises(RenderError, match="docker group id"):
        render_compose_env(bero_zabbix, "staging")


def _info_without_explicit_gid(bero, extra: str = "") -> None:
    info = bero.deploy_envs_dir / "staging" / "info.yaml"
    text = info.read_text(encoding="utf-8").replace('  zabbix_docker_group_gid: "988"\n', "")
    info.write_text(text + extra, encoding="utf-8")


def test_zabbix_docker_group_defaults_to_the_one_host_create_recorded(bero_zabbix) -> None:
    _info_without_explicit_gid(bero_zabbix, "docker_group_gid: 900\n")
    proxy = render_compose_env(bero_zabbix, "staging").files["zabbix/bero_shape-zabbix-agent2-docker-ro.service"]
    assert "--group-add 900" in proxy


def test_explicit_zabbix_docker_group_wins_over_the_recorded_one(bero_zabbix) -> None:
    info = bero_zabbix.deploy_envs_dir / "staging" / "info.yaml"
    info.write_text(info.read_text(encoding="utf-8") + "docker_group_gid: 900\n", encoding="utf-8")
    proxy = render_compose_env(bero_zabbix, "staging").files["zabbix/bero_shape-zabbix-agent2-docker-ro.service"]
    assert "--group-add 988" in proxy and "--group-add 900" not in proxy


def test_zabbix_without_the_marker_still_needs_the_id_and_says_how(bero_zabbix) -> None:
    _info_without_explicit_gid(bero_zabbix)
    with pytest.raises(RenderError, match="host create") as exc:
        render_compose_env(bero_zabbix, "staging")
    assert "zabbix_docker_group_gid" in str(exc.value)


def test_a_bad_recorded_group_id_is_refused(bero_zabbix) -> None:
    _info_without_explicit_gid(bero_zabbix, "docker_group_gid: nine hundred\n")
    with pytest.raises(RenderError, match="docker_group_gid"):
        render_compose_env(bero_zabbix, "staging")


def test_render_output_is_unchanged_for_an_env_that_sets_the_id(bero_zabbix) -> None:
    """The proxy unit and the manifest carry nothing new: existing renders stay byte-identical."""
    files = render_compose_env(bero_zabbix, "staging").files
    assert "docker_group_gid" not in "".join(files.values())


def test_diff_warns_when_the_host_docker_group_differs_from_the_render(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    assert ch.rendered_docker_gid(c) == 988
    assert "G\t" in ch.state_script(c) or "getent group docker" in ch.state_script(c)
    assert ch.docker_gid_note(c, ch.parse_state("G\t988\n")) is None
    note = ch.docker_gid_note(c, ch.parse_state("G\t987\n"))
    assert note and "group id 987" in note and "adds 988" in note
    assert "no docker group" in ch.docker_gid_note(c, ch.parse_state("G\t\n"))


def test_no_docker_group_probe_without_the_proxy(bero) -> None:
    """An env without the Zabbix proxy asks nothing new of the host."""
    c = _committed(bero)
    assert ch.rendered_docker_gid(c) is None
    assert "getent" not in ch.state_script(c)
    assert ch.docker_gid_note(c, ch.parse_state("")) is None


def _zbx_state(c: ch.Committed, *, env_text: str | None = None):
    """A host that has every rendered file; ``env_text`` replaces the Zabbix env file's content."""
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={p: int(spec["mode"], 8) for p, spec in c.manifest["secret_files"].items()},
        secret_owners={p: f"0:{spec['group']}" for p, spec in c.manifest["secret_files"].items() if "group" in spec},
        links=dict(ch._timer_links(c)),
    )
    if env_text is not None:
        dest = _env_dest(c)
        state.files[dest] = ch.HostFile(mode=0o600, owner="root", text=env_text)
    return state


def _env_dest(c: ch.Committed) -> str:
    return next(e["dest"] for e in c.manifest["install"] if e["dest"].endswith("zabbix-agent2.docker.env"))


def test_zabbix_env_is_owned_whole_and_never_shown(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    host_env = "ZBX_LOCAL=mine\nZBX_TLSPSK=topsecretpsk\nZBX_SERVER_HOST=stale.example\n"
    plan = ch.make_plan(c, _zbx_state(c, env_text=host_env))
    change = next(x for x in plan.changes if x.dest.endswith("zabbix-agent2.docker.env"))
    assert change.new == c.files["zabbix/zabbix-agent2.docker.env"]  # the render, whole
    assert "ZBX_LOCAL" not in change.new  # a key only the host has is not kept
    shown = "\n".join(ch.describe_plan(plan))
    assert "ZBX_LOCAL=mine" in shown  # ... and diff shows it going
    assert "topsecretpsk" not in shown and "ZBX_TLSPSK=<redacted>" in shown
    plan = ch.make_plan(c, _zbx_state(c))
    assert plan.files_in_sync and plan.secrets_in_sync


def test_changed_agent_files_restart_it_and_a_new_one_is_enabled(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    state = _zbx_state(c)
    unit = "/etc/systemd/system/bero_shape-zabbix-agent2.service"
    state.files[unit] = ch.HostFile(mode=0o644, owner="root", text=state.files[unit].text + "# x\nRestartSec=1\n")
    plan = ch.make_plan(c, state)
    r = ch.restarts_for(c, plan)
    assert r.services == ["bero_shape-zabbix-agent2.service"] and r.reload
    script = ch.apply_script(c, plan, r)
    assert "systemctl restart bero_shape-zabbix-agent2.service" in script and "enable --now" not in script
    assert "--no-restart" not in script
    # Not enabled yet: enable --now starts it with the new files; no separate restart.
    state.links.pop("/etc/systemd/system/multi-user.target.wants/bero_shape-zabbix-agent2.service")
    plan = ch.make_plan(c, state)
    r = ch.restarts_for(c, plan)
    assert r.services == []
    assert "systemctl enable --now bero_shape-zabbix-agent2.service" in ch.apply_script(c, plan, r)


def test_zabbix_install_is_refused_with_render_on(bero_zabbix, capsys) -> None:
    from catalpa_tooling.cli.dk_argv import normalize_dk_env_argv
    from catalpa_tooling.dk_parser import build_dk_parser
    from catalpa_tooling.env_handlers import handle_env_command

    ns_ = build_dk_parser(bero_zabbix).parse_args(normalize_dk_env_argv(["staging", "zabbix", "install"]))
    assert handle_env_command(ns_, bero_zabbix) == 2
    assert "`zabbix install` is refused" in capsys.readouterr().err


# --- The apply script, run for real in a sandbox ---------------------------------------------

import os  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
from dataclasses import replace as _replace  # noqa: E402


def _sandbox(c: ch.Committed, root: Path) -> ch.Committed:
    """The same render with every host path moved under ``root``, so the script can run here."""
    m = json.loads(json.dumps(c.manifest))
    m["config_dir"] = f"{root}{m['config_dir']}"
    for e in m["install"]:
        e["dest"] = f"{root}{e['dest']}"
    m["secret_files"] = {f"{root}{d}": v for d, v in m["secret_files"].items()}
    m["service_files"] = {u: [f"{root}{d}" for d in reads] for u, reads in m["service_files"].items()}
    files = {**c.files, "manifest.json": json.dumps(m, indent=2) + "\n"}  # the host keeps its own copy
    return ch.Committed(manifest=m, files=files)


def _stubs(bin_dir: Path, log: Path) -> None:
    bin_dir.mkdir()
    for name in ("systemctl", "chown", "restorecon", "systemd-tmpfiles"):
        f = bin_dir / name
        f.write_text(f'#!/bin/sh\necho "{name} $*" >> {log}\n', encoding="utf-8")
        f.chmod(0o755)


def _host_state(c: ch.Committed) -> ch.HostState:
    """What the sandbox holds now, read the way ``state_script`` reads a host."""
    files = {}
    for dest in [e["dest"] for e in c.manifest["install"]]:
        p = Path(dest)
        files[dest] = (
            ch.HostFile(mode=stat.S_IMODE(p.stat().st_mode), owner="root", text=p.read_text(encoding="utf-8"))
            if p.is_file()
            else None
        )
    return ch.HostState(
        files=files,
        secret_files={d: (stat.S_IMODE(Path(d).stat().st_mode) if Path(d).is_file() else None) for d in c.manifest["secret_files"]},
        links={},
    )


def _run(script: str, bin_dir: Path) -> None:
    subprocess.run(["sh", "-c", script], check=True, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})


def test_the_apply_script_runs_and_is_idempotent(bero_zabbix, tmp_path) -> None:
    c = _sandbox(_committed(bero_zabbix), tmp_path / "host")
    log = tmp_path / "calls.log"
    _stubs(tmp_path / "bin", log)

    # First apply on an empty host: every file lands with its mode, then reload, enable, no restart.
    state = _host_state(c)
    state.links = {}
    plan = ch.make_plan(c, state)
    r = _replace(ch.restarts_for(c, plan), reload=True)  # the sandbox's paths aren't /etc/systemd/system
    _run(ch.apply_script(c, plan, r), tmp_path / "bin")
    modes = {e["dest"]: stat.S_IMODE(Path(e["dest"]).stat().st_mode) for e in c.manifest["install"]}
    assert all(modes[e["dest"]] == int(e["mode"], 8) for e in c.manifest["install"])
    env_dest = _env_dest(c)
    assert stat.S_IMODE(Path(env_dest).stat().st_mode) == 0o600
    assert "ZBX_HOSTNAME=bero-staging.example" in Path(env_dest).read_text(encoding="utf-8")
    calls = [x for x in log.read_text(encoding="utf-8").splitlines() if x.startswith("systemctl")]
    assert calls[0] == "systemctl daemon-reload"
    enabled = [x.split()[-1] for x in calls if x.startswith("systemctl enable --now")]
    assert sorted(enabled) == sorted([*c.manifest["timers"], *c.manifest["services"]])
    assert not any(x.startswith("systemctl restart") for x in calls)
    assert not list((tmp_path / "host").rglob("*.dk-*"))  # no temp file left behind

    # The files it wrote are what the render says: a second plan has nothing to do.
    state = _host_state(c)
    state.links = dict(ch._timer_links(c))
    plan = ch.make_plan(c, state)
    assert plan.files_in_sync, ch.describe_plan(plan)

    # Change what the agent reads and a timer's schedule: reload, and restart both (they stay enabled).
    log.write_text("")
    for dest in (_env_dest(c), next(d["dest"] for d in c.manifest["install"] if d["dest"].endswith("restic-files-backup.timer"))):
        p = Path(dest)
        p.write_text(p.read_text(encoding="utf-8") + ("ZBX_SERVER_HOST=stale\n" if dest.endswith(".env") else "# drift\nOnBootSec=1\n"), encoding="utf-8")
    state = _host_state(c)
    state.links = dict(ch._timer_links(c))
    plan = ch.make_plan(c, state)
    r = _replace(ch.restarts_for(c, plan), reload=True)
    _run(ch.apply_script(c, plan, r), tmp_path / "bin")
    calls = [x for x in log.read_text(encoding="utf-8").splitlines() if x.startswith("systemctl")]
    assert "systemctl daemon-reload" in calls
    restart = next(x for x in calls if x.startswith("systemctl restart"))
    assert "bero_shape-restic-files-backup.timer" in restart and "bero_shape-zabbix-agent2.service" in restart
    assert not any("enable --now" in x for x in calls)
    assert "ZBX_SERVER_HOST=stale" not in Path(_env_dest(c)).read_text(encoding="utf-8")


def test_the_apply_script_removes_dropped_files_and_survives_odd_names(bero_zabbix, tmp_path) -> None:
    c = _sandbox(_committed(bero_zabbix), tmp_path / "host")
    log = tmp_path / "calls.log"
    _stubs(tmp_path / "bin", log)
    state = _host_state(c)
    state.links = {}
    _run(ch.apply_script(c, ch.make_plan(c, state), ch.Restarts([], True)), tmp_path / "bin")
    # An earlier render also had a timer the new one dropped: its path is in the host's manifest.
    gone = Path(f"{tmp_path}/host/etc/systemd/system/old timer's.timer")
    gone.write_text("[Timer]\n", encoding="utf-8")
    applied = Path(c.manifest_dest)
    manifest = json.loads(applied.read_text(encoding="utf-8"))
    manifest["install"].append({"dest": str(gone)})
    applied.write_text(json.dumps(manifest), encoding="utf-8")
    state = _host_state(c)
    state.links = dict(ch._timer_links(c))
    plan = ch.make_plan(c, state)
    assert plan.remove == [str(gone)]
    log.write_text("")
    _run(ch.apply_script(c, plan, ch.restarts_for(c, plan)), tmp_path / "bin")
    assert not gone.exists()
    # (the unit stop is asserted against real /etc/systemd/system paths in the dropped-service test)


# --- Slice 4: storage directories ------------------------------------------------------------


@pytest.fixture
def bero_storage(bero_zabbix):
    info = bero_zabbix.deploy_envs_dir / "staging" / "info.yaml"
    info.write_text(
        info.read_text(encoding="utf-8")
        + "storage:\n  volumes:\n    caddy_data:\n      path: /srv/caddy\n"
        + "    postgres_data:\n      path: /mnt/pg\n      digitalocean:\n        size_gib: 20\n",
        encoding="utf-8",
    )
    return bero_zabbix


def test_state_script_reads_directories_and_mounts(bero_storage) -> None:
    c = _committed(bero_storage)
    script = ch.state_script(c)
    assert "d /srv/caddy" in script and "m /mnt/pg" in script
    state = ch.parse_state("D\t/srv/caddy\nU\t/srv/caddy\nN\t/mnt/pg\nT\t/mnt/pg\n")
    assert state.dirs == {"/srv/caddy": True, "/mnt/pg": False} and state.mounts == {"/srv/caddy": False, "/mnt/pg": True}


def test_plan_makes_missing_directories_and_never_fakes_a_volume(bero_storage) -> None:
    c = _committed(bero_storage)
    plan = ch.make_plan(c, ch.parse_state(""))
    assert plan.make_dirs == [("/srv/caddy", 0o755, 0)]  # a path-only entry: apply creates it
    assert len(plan.dir_problems) == 1 and "/mnt/pg" in plan.dir_problems[0]  # DO-backed: not mounted
    assert "not a mount point" in plan.dir_problems[0]
    assert any(l.startswith("! /mnt/pg") and "not a mount point" in l for l in ch.describe_plan(plan))  # diff says so
    assert "install -d -m 755 -o 0 -g 0 /srv/caddy" in ch.apply_script(c, plan, ch.restarts_for(c, plan))
    assert "/mnt/pg" not in ch.apply_script(c, plan, ch.restarts_for(c, plan))  # never made on the root disk
    # Directory there and the volume mounted: nothing to do.
    state = ch.parse_state("D\t/srv/caddy\nU\t/srv/caddy\nD\t/mnt/pg\nT\t/mnt/pg\n")
    plan = ch.make_plan(c, state)
    assert plan.make_dirs == [] and plan.dir_problems == []
    # A directory that is there but not mounted is still a problem for a DO-backed entry.
    state = ch.parse_state("D\t/srv/caddy\nD\t/mnt/pg\nU\t/mnt/pg\n")
    assert len(ch.make_plan(c, state).dir_problems) == 1


def test_the_apply_script_makes_the_directory_for_real(bero_storage, tmp_path) -> None:
    orig = _committed(bero_storage)
    c = _sandbox(orig, tmp_path / "host")
    c.manifest["storage"]["volumes"] = {
        k: {**v, "path": f"{tmp_path}/host{v['path']}"} for k, v in c.manifest["storage"]["volumes"].items()
    }
    _stubs(tmp_path / "bin", tmp_path / "calls.log")
    state = _host_state(c)
    plan = ch.make_plan(c, state)
    (path, mode, _uid), = plan.make_dirs
    # `install -o 0 -g 0` needs root; the sandbox isn't, so run the directory step as the current user.
    script = ch.apply_script(c, plan, ch.restarts_for(c, plan)).replace("-o 0 -g 0", "")
    _run(script, tmp_path / "bin")
    assert Path(path).is_dir() and stat.S_IMODE(Path(path).stat().st_mode) == 0o755
    assert not Path(f"{tmp_path}/host/mnt/pg").exists()


def test_storage_ensure_only_attaches_digitalocean_volumes_with_render_on(bero_storage, monkeypatch, capsys) -> None:
    import yaml

    from catalpa_tooling import env_handlers
    from catalpa_tooling.storage_config import parse_storage_volumes_from_info

    info = yaml.safe_load((bero_storage.deploy_envs_dir / "staging" / "info.yaml").read_text(encoding="utf-8"))
    specs = parse_storage_volumes_from_info(info, bero_storage)
    seen: list = []
    monkeypatch.setattr(
        env_handlers, "ensure_do_block_volumes_for_specs", lambda cfg, env, i, sp, **k: seen.append(dict(sp)) or 0
    )
    assert env_handlers._storage_ensure_rendered(bero_storage, "staging", info, specs, dry_run=False) == 0
    assert list(seen[0]) == ["postgres_data"]  # only the DO-backed entry
    assert "`apply` makes its directories" in capsys.readouterr().err


def test_db_init_is_refused_with_render_on(bero, capsys) -> None:
    from types import SimpleNamespace

    from catalpa_tooling import compose_backups

    b = SimpleNamespace(config=bero, env_name="staging", env={}, ctx=SimpleNamespace(compose_file="c.yml"))
    assert compose_backups.pgbackrest(b, "init", SimpleNamespace(), dry_run=False) == 2
    err = capsys.readouterr().err
    assert "`db init` is refused" in err and "apply" in err and "stanza-create" in err


# --- Slice 5: a host set up without dk --------------------------------------------------------


def _render_dir(cfg, tmp_path: Path) -> Path:
    from catalpa_tooling.fcos.render import write_render

    out = tmp_path / "render"
    write_render(out, render_compose_env(cfg, "staging").files)
    return out


def test_handover_files_are_rendered_and_say_what_they_are(bero_storage, tmp_path) -> None:
    files = render_compose_env(bero_storage, "staging").files
    assert {"install.sh", "README.md"} <= set(files)
    assert {"secrets/pgbackrest-backup.secret.env.example", "secrets/restic_repository.example",
            "secrets/restic_password.example", "secrets/aws_credentials.example", "secrets/region.env.example",
            "secrets/zabbix-agent2.secret.env.example"} <= set(files)
    assert "secrets/restic-files-backup.secret.env.example" not in files
    assert "[default]\naws_access_key_id = \n" in files["secrets/aws_credentials.example"]
    # The password and repository files ARE the value: an example with a comment would put it in.
    assert "#" not in files["secrets/restic_password.example"] and "AWS_DEFAULT_REGION=\n" in files["secrets/region.env.example"]
    assert "restic's secrets are files" in files["README.md"] and "region.env" in files["README.md"]
    ex = files["secrets/zabbix-agent2.secret.env.example"]
    assert "ZBX_TLSPSKIDENTITY=\n" in ex and "ZBX_TLSPSK=" not in ex.replace("ZBX_TLSPSKIDENTITY=", "")
    assert "@@dk-secret" not in ex
    psk_ex = files["secrets/zabbix-agent2.psk.example"]
    assert "chown 0:1995 /etc/bero_shape/zabbix-agent2.psk; chmod 0640" in psk_ex
    readme = files["README.md"]
    assert "sh install.sh" in readme and "dk staging apply" in readme and "pgBackRest's own configuration" in readme
    assert "/etc/bero_shape/pgbackrest-backup.secret.env" in readme and "/srv/caddy" in readme
    # No credential value anywhere, and no mention of the internal design docs in committed files.
    assert all("docs/M7" not in text for text in files.values())


def test_install_sh_installs_and_is_idempotent(bero_storage, tmp_path) -> None:
    render = _render_dir(bero_storage, tmp_path)
    dest = tmp_path / "host"
    run = lambda: subprocess.run(["sh", "install.sh"], cwd=render, env={**os.environ, "DESTDIR": str(dest)}, check=True, capture_output=True, text=True)  # noqa: E731
    first = run()
    manifest = json.loads((render / "manifest.json").read_text(encoding="utf-8"))
    for e in manifest["install"]:
        p = dest / e["dest"].lstrip("/")
        assert p.read_text(encoding="utf-8") == (render / e["file"]).read_text(encoding="utf-8")
        assert stat.S_IMODE(p.stat().st_mode) == int(e["mode"], 8), e["dest"]
    assert (dest / "srv/caddy").is_dir()  # a path-only storage entry
    assert "missing secret file: /etc/bero_shape/restic-secrets/restic_password" in first.stderr
    assert stat.S_IMODE((dest / "etc/bero_shape/restic-secrets").stat().st_mode) == 0o700  # root-only directory

    # The Zabbix env file is the render's, whole: a key only the host has is removed.
    env = dest / "etc/bero_shape/zabbix-agent2.docker.env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    env.write_text("ZBX_LOCAL=mine\nZBX_SERVER_HOST=stale\n" + env.read_text(encoding="utf-8"), encoding="utf-8")
    run()
    text = env.read_text(encoding="utf-8")
    assert "ZBX_LOCAL" not in text and "ZBX_SERVER_HOST=stale" not in text and text.count("ZBX_SERVER_HOST=") == 1
    # A third run changes nothing.
    before = {p: p.read_text(encoding="utf-8") for p in dest.rglob("*") if p.is_file()}
    run()
    assert before == {p: p.read_text(encoding="utf-8") for p in dest.rglob("*") if p.is_file()}


def test_install_sh_enables_units_and_restarts_by_changed_file(bero_storage) -> None:
    """The systemctl branch only runs on a real host (no DESTDIR), so it is checked as text here and
    by `sh -n` below; the first hand-test covers running it."""
    script = install_script_text(bero_storage)
    assert "systemctl enable --now bero_shape-pgbackrest-backup-full.timer" in script
    restart = next(ln for ln in script.splitlines() if "systemctl restart bero_shape-zabbix-agent2.service" in ln)
    for read in ("/etc/systemd/system/bero_shape-zabbix-agent2.service", "/etc/bero_shape/zabbix-agent2.docker.env",
                 "/etc/bero_shape/zabbix-agent2.secret.env"):
        assert read in restart
    timer = next(ln for ln in script.splitlines() if "systemctl restart bero_shape-restic-files-backup.timer" in ln)
    assert "/etc/systemd/system/bero_shape-restic-files-backup.timer" in timer


def install_script_text(cfg) -> str:
    return render_compose_env(cfg, "staging").files["install.sh"]


def test_install_sh_is_valid_sh(bero_storage, tmp_path) -> None:
    f = tmp_path / "install.sh"
    f.write_text(install_script_text(bero_storage), encoding="utf-8")
    subprocess.run(["sh", "-n", str(f)], check=True)


def test_nothing_is_rendered_beside_an_env_with_nothing_to_install(config) -> None:
    bare = config.deploy_envs_dir / "bare"
    bare.mkdir()
    (bare / "info.yaml").write_text("name: bare\nrender: true\n", encoding="utf-8")
    files = render_compose_env(config, "bare").files
    assert set(files) == {"manifest.json"}


_ALPINE = "alpine:3.21"
_LINUX_SCRIPT = r"""
set -eu
mkdir -p /stubs /tmp/active
cat > /stubs/systemctl <<'STUB'
#!/bin/sh
echo "systemctl $*" >> /tmp/calls.log
case "$1" in
  is-active) shift; [ "$1" = "--quiet" ] && shift; [ -f "/tmp/active/$1" ] ;;
  enable) shift; [ "$1" = "--now" ] && shift; touch "/tmp/active/$1" ;;
esac
STUB
printf '#!/bin/sh\n' > /stubs/restorecon; chmod +x /stubs/systemctl /stubs/restorecon
PATH=/stubs:$PATH; export PATH
cp -r /render /work && cd /work
sh install.sh >/dev/null 2>&1
echo "first: $(grep -c restart /tmp/calls.log || true)"; : > /tmp/calls.log
sh install.sh >/dev/null 2>&1
echo "again: $(grep -c restart /tmp/calls.log || true)"; : > /tmp/calls.log
printf '# drift\nOnBootSec=1\n' >> /etc/systemd/system/bero_shape-restic-files-backup.timer
printf 'ZBX_LOCAL=mine\nZBX_SERVER_HOST=stale\n' >> /etc/bero_shape/zabbix-agent2.docker.env
sh install.sh >/dev/null 2>&1
grep restart /tmp/calls.log | sed 's/^/drift: /'
grep -c '^ZBX_SERVER_HOST=' /etc/bero_shape/zabbix-agent2.docker.env | sed 's/^/owned lines: /'
grep -c '^ZBX_LOCAL=mine' /etc/bero_shape/zabbix-agent2.docker.env | sed 's/^/kept lines: /'
stat -c 'mode %a %U' /etc/bero_shape/zabbix-agent2.docker.env /opt/bero_shape/pgbackrest-backup.sh
"""


@pytest.mark.skipif(
    subprocess.run(["docker", "image", "inspect", _ALPINE], capture_output=True).returncode != 0
    if shutil.which("docker")
    else True,
    reason=f"needs docker and the local {_ALPINE} image (never pulled by the tests)",
)
def test_install_sh_as_root_on_linux_with_systemctl_stubbed(bero_storage, tmp_path) -> None:
    render = _render_dir(bero_storage, tmp_path)
    script = tmp_path / "t.sh"
    script.write_text(_LINUX_SCRIPT, encoding="utf-8")
    out = subprocess.run(
        ["docker", "run", "--rm", "--pull=never", "-v", f"{render}:/render:ro", "-v", f"{script}:/t.sh:ro", _ALPINE, "sh", "/t.sh"],
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert "first: 0" in out and "again: 0" in out  # a new unit is started by enable --now, not restarted
    drift = [ln for ln in out if ln.startswith("drift: ")]
    assert sorted(drift) == [
        "drift: systemctl restart bero_shape-restic-files-backup.timer",
        "drift: systemctl restart bero_shape-zabbix-agent2.service",
    ]
    assert "owned lines: 1" in out and "kept lines: 0" in out  # a host-only key does not survive
    assert "mode 600 root" in out and "mode 755 root" in out


def test_a_dropped_service_is_stopped_before_its_file_is_removed(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    state = _zbx_state(c)
    old = json.loads(state.files[c.manifest_dest].text)
    old["install"] += [{"dest": "/etc/systemd/system/old-agent.service"}, {"dest": "/etc/bero_shape/old.conf"}]
    old["secret_files"] = {**old["secret_files"], "/etc/bero_shape/old.secret.env": {"kind": "zabbix"}}
    state.files[c.manifest_dest] = ch.HostFile(mode=0o644, owner="root", text=json.dumps(old))
    plan = ch.make_plan(c, state)
    script = ch.apply_script(c, plan, ch.restarts_for(c, plan))
    stop = script.index("systemctl disable --now old-agent.service")
    assert stop < script.index("rm -f /etc/systemd/system/old-agent.service")
    assert "disable --now old.conf" not in script  # only units are stopped
    assert "rm -f /etc/bero_shape/old.secret.env" in script  # a dropped feature's credential file goes too


class _RecordingHost:
    def __init__(self) -> None:
        self.scripts: list[str] = []

    def root_script(self, script: str) -> str:
        self.scripts.append(script)
        return ""


_CREDS = {
    "zbx_tlspsk": "0123456789abcdef0123456789abcdef", "zbx_tlspskidentity": "t",
    "pgbr_s3_write_stanza": "main", "restic_write_repository": "r", "restic_write_password": "p",
    "restic_write_s3_access_key_id": "AK", "restic_write_s3_secret_access_key": "SK", "restic_write_s3_default_region": "sgp1",
}


def test_secrets_push_restarts_only_the_services_that_read_a_pushed_file_when_asked(bero_zabbix, capsys) -> None:
    c = _committed(bero_zabbix)
    host = _RecordingHost()
    assert ch.push_secret_files(host, c, _CREDS, dry_run=False, restart=False) == 0
    assert "systemctl restart" not in host.scripts[-1]  # the default writes the files and nothing else
    assert ch.push_secret_files(host, c, _CREDS, dry_run=False, restart=True) == 0
    assert host.scripts[-1].rstrip().endswith("systemctl restart bero_shape-zabbix-agent2.service")
    assert "restarted" in capsys.readouterr().err
    # A dry run restarts and writes nothing, and says what it would restart.
    assert ch.push_secret_files(host, c, _CREDS, dry_run=True, restart=True) == 0
    assert len(host.scripts) == 2
    assert "would restart bero_shape-zabbix-agent2.service" in capsys.readouterr().err


def test_the_readme_says_a_missing_secret_file_stops_the_agent_starting(bero_zabbix) -> None:
    text = render_compose_env(bero_zabbix, "staging").files["README.md"]
    assert "can't start until the file exists" in text and "status 125" in text



def test_zabbix_status_script_is_valid_shell(bero_zabbix, tmp_path) -> None:
    import subprocess

    script = tmp_path / "status.sh"
    script.write_text(render_compose_env(bero_zabbix, "staging").files["zabbix/zabbix-backup-status.sh"], encoding="utf-8")
    assert subprocess.run(["sh", "-n", str(script)], capture_output=True).returncode == 0


def test_zabbix_config_mounts_are_in_an_included_directory(bero_zabbix) -> None:
    """zabbix-agent2:alpine-7.0.32's zabbix_agent2.conf includes only
    /etc/zabbix/zabbix_agent2.d/plugins.d/*.conf and /etc/zabbix/zabbix_agentd.d/*.conf; a file
    mounted elsewhere is silently ignored (every item in it is "Unknown metric")."""
    import re

    unit = render_compose_env(bero_zabbix, "staging").files["zabbix/bero_shape-zabbix-agent2.service"]
    targets = re.findall(r"-v \S+:(/etc/zabbix/\S+?\.conf):ro", unit)
    assert len(targets) == 2
    included = ("/etc/zabbix/zabbix_agent2.d/plugins.d/", "/etc/zabbix/zabbix_agentd.d/")
    for t in targets:
        assert t.rsplit("/", 1)[0] + "/" in included, t


# --- #149 slice 5: `check` and compose `secrets:` ---------------------------------------------

import shutil  # noqa: E402
import subprocess  # noqa: E402

needs_compose = pytest.mark.skipif(
    shutil.which("docker") is None
    or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode != 0,
    reason="docker compose not installed",
)
SECRET_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "pgbackrest_env" / "compose.new.yaml"


def _with_secret_fixture(config, extra_secret: bool) -> None:
    text = SECRET_FIXTURE.read_text(encoding="utf-8")
    if extra_secret:
        # `config` drops a top-level secret no service uses, so db has to use this one.
        text = text.replace("pgbackrest_s3_key_secret]", "pgbackrest_s3_key_secret, api_token]")
        text += "  api_token:\n    environment: API_TOKEN\n"
    (config.repo_root / config.compose_prod).write_text(text, encoding="utf-8")
    d = config.deploy_envs_dir / "prod"
    (d / "credentials.yaml").write_text(
        "postgres_password: ENC[AES256_GCM,data:x,type:str]\nsops:\n  version: 3.9.0\n", encoding="utf-8"
    )


@needs_compose
def test_check_refuses_an_unset_declared_secret_then_accepts_it(config, capsys) -> None:
    assert handle(ns("render"), config, "prod") == 0
    _with_secret_fixture(config, extra_secret=True)
    # PGBR_S3_WRITE_* are dk's to define; API_TOKEN is in no credentials file.
    assert handle(ns("check"), config, "prod") == 1
    err = capsys.readouterr().err
    assert "API_TOKEN is not defined" in err and "PGBR_S3_WRITE_KEY" not in err
    creds = config.deploy_envs_dir / "prod" / "credentials.yaml"
    creds.write_text(
        creds.read_text(encoding="utf-8").replace("sops:", "api_token: ENC[AES256_GCM,data:x,type:str]\nsops:"),
        encoding="utf-8",
    )
    assert handle(ns("check"), config, "prod") == 0
    assert "every declared secret has a source" in capsys.readouterr().err


@needs_compose
def test_check_with_only_the_pgbackrest_secrets_is_clean(config) -> None:
    assert handle(ns("render"), config, "prod") == 0
    _with_secret_fixture(config, extra_secret=False)
    assert handle(ns("check"), config, "prod") == 0


# --- Slice 3 of #149: the Zabbix agent reads its PSK from a file ---------------------------------

from catalpa_tooling.compose_render.monitoring import monitoring_files  # noqa: E402
from catalpa_tooling.compose_render.render import _compose_settings  # noqa: E402
from catalpa_tooling.fcos.quadlets import SECRET_MARK  # noqa: E402

PSK_DEST = "/etc/bero_shape/zabbix-agent2.psk"
SECRET_ENV_DEST = "/etc/bero_shape/zabbix-agent2.secret.env"


def _mon(cfg, zbx_env: dict[str, str]):
    from catalpa_tooling.fcos.render import _read_info

    env = _compose_settings(cfg, "staging", _read_info(cfg, "staging"))
    return monitoring_files(cfg, env, {"ZABBIX_DOCKER_GROUP_GID": "988", **zbx_env}, config_dir="/etc/bero_shape")


def _mark(key: str) -> str:
    return SECRET_MARK.format(key=key)


def test_the_psk_is_a_mounted_file_and_in_no_env_file_or_unit(bero_zabbix) -> None:
    m = _mon(bero_zabbix, {"ZBX_TLSPSK": _mark("ZBX_TLSPSK"), "ZBX_TLSPSKIDENTITY": _mark("ZBX_TLSPSKIDENTITY")})
    unit = m.files["zabbix/bero_shape-zabbix-agent2.service"]
    # --mount, not -v: a missing source stops the unit instead of docker making a directory of it.
    assert f"--mount type=bind,source={PSK_DEST},target=/run/secrets/zbx_tlspsk,readonly" in unit
    assert f"-v {PSK_DEST}" not in unit
    env = m.files["zabbix/zabbix-agent2.docker.env"]
    assert "ZBX_TLSPSKFILE=/run/secrets/zbx_tlspsk" in env and "ZBX_TLSCONNECT=psk" in env
    assert m.secret_files[SECRET_ENV_DEST]["keys"] == ["ZBX_TLSPSKIDENTITY"]
    assert m.secret_files[PSK_DEST] == {"kind": "zabbix-psk", "mode": "0640", "group": 1995}
    assert PSK_DEST in m.service_files["bero_shape-zabbix-agent2.service"]  # a new PSK restarts the agent
    assert "TLSPSK=" not in "".join(m.files.values()).replace("TLSPSKIDENTITY", "").replace("TLSPSKFILE", "")


def test_a_psk_without_an_identity_leaves_no_secret_env_at_all(bero_zabbix) -> None:
    m = _mon(bero_zabbix, {"ZBX_TLSPSK": _mark("ZBX_TLSPSK")})
    assert set(m.secret_files) == {PSK_DEST}
    unit = m.files["zabbix/bero_shape-zabbix-agent2.service"]
    assert unit.count("--env-file") == 1 and "secret.env" not in unit


def test_without_a_psk_nothing_about_it_is_rendered(bero_zabbix) -> None:
    m = _mon(bero_zabbix, {})
    assert m.secret_files == {}
    text = "".join(m.files.values())
    assert "TLSPSK" not in text and "zabbix-agent2.psk" not in text and "--mount" not in text
    assert m.files["zabbix/bero_shape-zabbix-agent2.service"].count("--env-file") == 1


def test_setting_the_psk_file_oneself_is_refused_when_dk_mounts_one(bero_zabbix) -> None:
    with pytest.raises(RenderError, match="ZBX_TLSPSKFILE is set"):
        _mon(bero_zabbix, {"ZBX_TLSPSK": _mark("ZBX_TLSPSK"), "ZBX_TLSPSKFILE": "/elsewhere"})


def test_psk_file_text_is_the_key_alone_and_is_never_echoed() -> None:
    psk = "0123456789abcdef" * 4
    text, problems = secret_env_text("zabbix-psk", {"zbx_tlspsk": psk})
    assert (text, problems) == (psk + "\n", [])
    for bad in ({}, {"zbx_tlspsk": "not hex at all, but 32 chars long!!"}, {"zbx_tlspsk": "abcd"}):
        text, problems = secret_env_text("zabbix-psk", bad)
        assert text == "" and len(problems) == 1
        assert all(v not in problems[0] for v in bad.values())  # names only, never the value


def test_the_identity_file_no_longer_gets_the_psk(bero_zabbix) -> None:
    text, problems = secret_env_text("zabbix", _CREDS, ["ZBX_TLSPSKIDENTITY"])
    assert problems == [] and "ZBX_TLSPSKIDENTITY=t" in text and "0123456789abcdef" not in text


def test_diff_reports_a_missing_or_wrongly_owned_or_moded_psk_file(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    state = _zbx_state(c)
    assert ch.make_plan(c, state).secrets_in_sync
    del state.secret_files[PSK_DEST]
    state.secret_files[PSK_DEST] = None
    assert ch.make_plan(c, state).secrets_missing == [PSK_DEST]
    state.secret_files[PSK_DEST] = 0o600  # root only: the agent (uid 1997, group 1995) couldn't read it
    state.secret_owners[PSK_DEST] = "0:1995"
    assert ch.make_plan(c, state).secrets_missing == [f"{PSK_DEST} (mode 600, want 0640)"]
    state.secret_files[PSK_DEST] = 0o640
    state.secret_owners[PSK_DEST] = "0:0"  # the right mode, the wrong group
    assert ch.make_plan(c, state).secrets_missing == [f"{PSK_DEST} (owner 0:0, want 0:1995)"]
    out = "\n".join(ch.describe_plan(ch.make_plan(c, state)))
    assert f"! secret {PSK_DEST} (owner 0:0, want 0:1995) missing (secrets push)" in out


def test_the_state_script_asks_for_numeric_owner_and_group(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    assert "stat -c %u:%g" in ch.state_script(c)
    s = ch.parse_state(f"P\t{PSK_DEST}\t640\t0:1995\nP\t/x\t600\nQ\t/y\n")
    assert s.secret_files == {PSK_DEST: 0o640, "/x": 0o600, "/y": None} and s.secret_owners == {PSK_DEST: "0:1995"}


def test_push_writes_the_psk_file_owned_by_root_in_the_agents_group(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    host = _RecordingHost()
    assert ch.push_secret_files(host, c, _CREDS, dry_run=False) == 0
    script = host.scripts[-1]
    assert "0123456789abcdef" not in script  # the value travels base64 encoded, never in the clear
    psk_block = script[script.index(f"mktemp {PSK_DEST}") : script.index(f"echo pushed {PSK_DEST}")]
    assert 'chown 0:1995 "$t"' in psk_block and 'chmod 0640 "$t"' in psk_block
    assert psk_block.index("chown") < psk_block.index("chmod") < psk_block.index("mv -f")
    secret_env_block = script[script.index(f"mktemp {SECRET_ENV_DEST}") : script.index(f"echo pushed {SECRET_ENV_DEST}")]
    assert "chown" not in secret_env_block and "chmod 0600" in secret_env_block  # the other files are as before


def test_migration_apply_refuses_to_restart_the_agent_until_the_psk_file_is_pushed(bero_zabbix) -> None:
    """A host on the old render: the old unit, and an env file with the PSK in it, no PSK file."""
    c = _committed(bero_zabbix)
    state = _zbx_state(c)
    unit = "/etc/systemd/system/bero_shape-zabbix-agent2.service"
    old_unit = c.files["zabbix/bero_shape-zabbix-agent2.service"].replace(
        f"    --mount type=bind,source={PSK_DEST},target=/run/secrets/zbx_tlspsk,readonly \\\n", ""
    )
    assert old_unit != c.files["zabbix/bero_shape-zabbix-agent2.service"]
    state.files[unit] = ch.HostFile(mode=0o644, owner="root", text=old_unit)
    state.secret_files[PSK_DEST] = None
    plan = ch.make_plan(c, state)
    assert unit in {ch_.dest for ch_ in plan.changes}
    r = ch.restarts_for(c, plan)
    assert "bero_shape-zabbix-agent2.service" in r.services
    assert ch.restarts_blocked_by_secrets(c, plan, r) == [f"bero_shape-zabbix-agent2.service: {PSK_DEST}"]
    # After `secrets push` the file is there, and the restart goes ahead.
    state.secret_files[PSK_DEST] = 0o640
    state.secret_owners[PSK_DEST] = "0:1995"
    plan = ch.make_plan(c, state)
    assert ch.restarts_blocked_by_secrets(c, plan, ch.restarts_for(c, plan)) == []


def test_migration_removes_an_old_secret_env_that_no_longer_exists_in_the_render(bero_zabbix) -> None:
    """A PSK-only host: the render has no secret.env any more, so apply removes the old one (which
    holds the PSK) rather than leave it on the disk."""
    c = _committed(bero_zabbix)
    state = _zbx_state(c)
    old = json.loads(state.files[c.manifest_dest].text)
    old["secret_files"] = {**old["secret_files"], "/etc/bero_shape/zabbix-agent2.legacy.secret.env": {"kind": "zabbix"}}
    state.files[c.manifest_dest] = ch.HostFile(mode=0o644, owner="root", text=json.dumps(old))
    plan = ch.make_plan(c, state)
    assert plan.remove == ["/etc/bero_shape/zabbix-agent2.legacy.secret.env"]
    assert "rm -f /etc/bero_shape/zabbix-agent2.legacy.secret.env" in ch.apply_script(c, plan, ch.restarts_for(c, plan))
