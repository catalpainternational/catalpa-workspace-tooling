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
    assert sorted(v["kind"] for v in manifest["secret_files"].values()) == ["pgbackrest", "restic"]
    assert all(v["mode"] == "0600" for v in manifest["secret_files"].values())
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
    _t, problems = secret_env_text("restic", {"restic_write_repository": "s3:x"})
    assert "restic_password" in problems[0]
    text, problems = secret_env_text("restic", {"restic_write_repository": "s3:x", "restic_write_password": "pw"})
    assert problems == [] and "RESTIC_REPOSITORY=s3:x" in text
    _t, problems = secret_env_text("pgbackrest", {"pgbr_s3_write_stanza": "a\nb"})
    assert "line break" in problems[0]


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
    assert len(plan.links) == 3 and len(plan.secrets_missing) == 2
    # A host that has everything.
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={p: 0o600 for p in c.manifest["secret_files"]},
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
        secret_files={p: 0o600 for p in c.manifest["secret_files"]},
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

from catalpa_tooling.compose_render.monitoring import merge_env_text  # noqa: E402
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
    assert "--group-add 988" in unit
    env = files["zabbix/zabbix-agent2.docker.env"]
    assert "ZBX_HOSTNAME=bero-staging.example" in env and "ZBX_TLSCONNECT=psk" in env
    assert "ZBX_METADATA=docker app" in env
    assert "@@dk-secret" not in "".join(files.values())
    secret = manifest["secret_files"]["/etc/bero_shape/zabbix-agent2.secret.env"]
    assert secret == {"kind": "zabbix", "mode": "0600", "keys": ["ZBX_TLSPSK", "ZBX_TLSPSKIDENTITY"]}
    assert manifest["services"] == ["bero_shape-zabbix-agent2.service"]
    assert list(manifest["merge_env"]) == ["/etc/bero_shape/zabbix-agent2.docker.env"]
    up = files["zabbix/99-bero_shape-userparams.conf"] if "zabbix/99-bero_shape-userparams.conf" in files else next(
        v for k, v in files.items() if k.startswith("zabbix/") and k.endswith(".conf")
    )
    restic_item = next(ln for ln in up.splitlines() if ln.startswith("UserParameter=restic.snapshots,"))
    assert "--env-file /etc/bero_shape/restic-files-backup.env --env-file /etc/bero_shape/restic-files-backup.secret.env" in restic_item
    assert "zabbix install" not in up and "docs/M7_COMPOSE_RENDER.md" in up


def test_zabbix_needs_the_docker_group_id(bero_zabbix) -> None:
    info = bero_zabbix.deploy_envs_dir / "staging" / "info.yaml"
    info.write_text(info.read_text(encoding="utf-8").replace('  zabbix_docker_group_gid: "988"\n', ""), encoding="utf-8")
    with pytest.raises(RenderError, match="docker group id"):
        render_compose_env(bero_zabbix, "staging")


def test_merge_env_text_keeps_the_hosts_other_keys() -> None:
    host = "# mine\nZBX_SERVER_HOST=old\nZBX_EXTRA=keep\nZBX_SERVER_HOST=dup\nZBX_TLSPSK=oldpsk\n"
    merged = merge_env_text(host, {"ZBX_SERVER_HOST": "new", "ZBX_HOSTNAME": "h"})
    assert merged == "# mine\nZBX_SERVER_HOST=new\nZBX_EXTRA=keep\nZBX_TLSPSK=oldpsk\nZBX_HOSTNAME=h\n"
    assert merge_env_text(merged, {"ZBX_SERVER_HOST": "new", "ZBX_HOSTNAME": "h"}) == merged  # idempotent
    assert merge_env_text(None, {"A": "1"}) == "A=1\n"


def _zbx_state(c: ch.Committed, *, env_text: str | None):
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={p: 0o600 for p in c.manifest["secret_files"]},
        links=dict(ch._timer_links(c)),
    )
    for dest in c.manifest["merge_env"]:
        state.files[dest] = None if env_text is None else ch.HostFile(mode=0o600, owner="root", text=env_text)
    return state


def test_zabbix_env_is_merged_never_replaced_and_never_shown(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    owned = c.files["zabbix/zabbix-agent2.docker.env"]
    host_env = "ZBX_LOCAL=mine\nZBX_TLSPSK=topsecretpsk\nZBX_SERVER_HOST=stale.example\n"
    plan = ch.make_plan(c, _zbx_state(c, env_text=host_env))
    change = next(x for x in plan.changes if x.dest.endswith("zabbix-agent2.docker.env"))
    assert "ZBX_LOCAL=mine" in change.new and "ZBX_TLSPSK=topsecretpsk" in change.new  # kept on the host
    assert "ZBX_SERVER_HOST=stale.example" not in change.new
    shown = "\n".join(ch.describe_plan(plan))
    assert "topsecretpsk" not in shown and "ZBX_TLSPSK=<redacted>" in shown
    # A host that already has the owned keys is in sync, and the committed owned file is not copied over it.
    merged = merge_env_text(host_env, ch.parse_env_text(owned))
    plan = ch.make_plan(c, _zbx_state(c, env_text=merged))
    assert plan.files_in_sync and plan.secrets_in_sync


def test_changed_agent_files_restart_it_and_a_new_one_is_enabled(bero_zabbix) -> None:
    c = _committed(bero_zabbix)
    owned = ch.parse_env_text(c.files["zabbix/zabbix-agent2.docker.env"])
    state = _zbx_state(c, env_text=merge_env_text(None, owned))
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
