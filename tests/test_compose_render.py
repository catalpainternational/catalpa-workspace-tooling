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
    shown = "\n".join(ch.describe(plan))
    assert "hunter2" not in shown and "abc123" not in shown
    assert "RESTIC_PASSWORD=<redacted>" in shown
