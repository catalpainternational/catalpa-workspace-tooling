"""What dk refuses for a project that opted in to pgBackRest-secrets-as-files (#149).

A: the `db` service still mounts the old pgBackRest conf volume (the overlay that drops it was listed
before the base compose file, or the Compose is too old for `!override`).
B: the write configuration is incomplete (stanza and bucket set, key or secret missing).

The compose fixtures are REAL output: ``tests/fixtures/pgbackrest_optin_guards/`` holds a tiny project
(base + overlay, both include orders) and the ``docker compose config --no-interpolate --format json``
that Compose 5.6.0 printed for each. Nothing here tests an older Compose.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from catalpa_tooling import env_handlers, pgbackrest_oneoff as oneoff
from catalpa_tooling.pgbackrest_env import (
    apply_pgbackrest_env,
    incomplete_write_config,
    old_conf_mount_findings,
    optin_guard_problems,
    optin_preflight,
    refuse_incomplete_write_config,
)
from tests.test_pgbackrest_env import KEY, NEW_CONFIG, SECRET, WRITE, needs_compose

FIXTURES = Path(__file__).parent / "fixtures" / "pgbackrest_optin_guards"
RIGHT = json.loads((FIXTURES / "config.right-order.json").read_text(encoding="utf-8"))
WRONG = json.loads((FIXTURES / "config.wrong-order.json").read_text(encoding="utf-8"))

#: stanza and bucket, but no key or secret (and no region, path…): the incomplete write configuration.
INCOMPLETE = {"PGBR_S3_WRITE_STANZA": "prod", "PGBR_S3_WRITE_BUCKET": "bkt"}
READ = {
    "PGBR_S3_READ_BUCKET": "bkt",
    "PGBR_S3_READ_KEY": KEY,
    "PGBR_S3_READ_SECRET": SECRET,
    "PGBR_S3_READ_STANZA": "prod",
}


# --- A: the old conf volume, from real `docker compose config` output ---------------------------


def test_fixture_orders_really_differ() -> None:
    """The fixtures are the point: the overlay listed after the base drops the conf mounts; before
    it, they stay (Compose 5.6.0)."""
    targets = lambda cfg: [m["target"] for m in cfg["services"]["db"]["volumes"]]  # noqa: E731
    assert targets(RIGHT) == ["/var/lib/postgresql"]
    assert targets(WRONG) == ["/var/lib/postgresql", "/etc/postgresql/conf.d", "/etc/pgbackrest/conf.d"]
    assert {m["type"] for m in WRONG["services"]["db"]["volumes"]} == {"volume"}  # normalised objects


def test_the_right_order_is_quiet() -> None:
    assert old_conf_mount_findings(RIGHT, "db") == ([], [])


def test_the_wrong_order_is_an_error_naming_the_mount_and_the_causes() -> None:
    errors, warnings = old_conf_mount_findings(WRONG, "db")
    assert warnings == []
    assert len(errors) == 2  # both conf volumes are the old ones
    text = "\n".join(errors)
    assert "pgbackrest_conf -> /etc/pgbackrest/conf.d" in text
    assert "postgres_conf -> /etc/postgresql/conf.d" in text
    assert "[031]" in text and "repo1-s3-key" in text
    assert "BEFORE the base compose file" in text and "`!override`" in text and "2.24" in text


def test_a_postgres_conf_mount_of_the_projects_own_is_only_a_warning() -> None:
    cfg = copy.deepcopy(WRONG)
    cfg["services"]["db"]["volumes"] = [
        {"type": "volume", "source": "postgres_data", "target": "/var/lib/postgresql", "volume": {}},
        {"type": "volume", "source": "pg_settings", "target": "/etc/postgresql/conf.d", "volume": {}},
    ]
    errors, warnings = old_conf_mount_findings(cfg, "db")
    assert errors == []
    assert len(warnings) == 1 and "pg_settings -> /etc/postgresql/conf.d" in warnings[0]


def test_a_bind_mount_at_the_pgbackrest_conf_target_is_an_error() -> None:
    cfg = copy.deepcopy(RIGHT)
    cfg["services"]["db"]["volumes"].append(
        {"type": "bind", "source": "/srv/pgbackrest", "target": "/etc/pgbackrest/conf.d/", "bind": {}}
    )
    errors, _ = old_conf_mount_findings(cfg, "db")
    assert len(errors) == 1 and "/etc/pgbackrest/conf.d" in errors[0]


def test_a_conf_volume_is_recognised_by_its_docker_name_too() -> None:
    cfg = copy.deepcopy(RIGHT)
    cfg["volumes"] = {"cfg": {"name": "proj_postgres_conf"}, "other": {"name": "elsewhere"}}
    cfg["services"]["db"]["volumes"] += [
        {"type": "volume", "source": "cfg", "target": "/somewhere/else", "volume": {}},
        {"type": "volume", "source": "other", "target": "/other", "volume": {}},
    ]
    errors, _ = old_conf_mount_findings(cfg, "db", volume_names=("proj_postgres_conf", "proj_pgbackrest_conf"))
    assert len(errors) == 1 and "cfg -> /somewhere/else" in errors[0]


def test_the_configured_db_service_name_is_the_one_checked() -> None:
    cfg = copy.deepcopy(WRONG)
    cfg["services"] = {"database": cfg["services"]["db"], "db": {"volumes": []}}
    assert old_conf_mount_findings(cfg, "db") == ([], [])
    assert len(old_conf_mount_findings(cfg, "database")[0]) == 2
    assert old_conf_mount_findings(cfg, "missing") == ([], [])


# --- A: the same through `docker compose config` (needs the Compose installed here) -------------


def _config(root: Path, *, has_stack: bool = False, service: str = "db") -> SimpleNamespace:
    return SimpleNamespace(
        repo_root=root,
        has_stack=has_stack,
        stack_service=lambda name: service,
        stack=SimpleNamespace(compose_project_default="proj"),
    )


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "optin_guards"
    shutil.copytree(FIXTURES, root, ignore=shutil.ignore_patterns("*.json"))
    return root


OPTED_IN = {oneoff.OPT_IN_ENV: "1", **WRITE}


@needs_compose
def test_real_compose_output_matches_the_stored_fixtures(tmp_path: Path) -> None:
    """The stored JSON is what this Compose prints (so a changed Compose output shows up here)."""
    root = _project(tmp_path)
    for order, stored in (("right", RIGHT), ("wrong", WRONG)):
        out = subprocess.run(
            ["docker", "compose", "-f", f"compose.{order}-order.yaml", "config", "--no-interpolate", "--format", "json"],
            cwd=root, capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
        assert json.loads(out) == stored


@needs_compose
def test_optin_guard_with_real_compose(tmp_path: Path) -> None:
    root = _project(tmp_path)
    config = _config(root)
    wrong = str(root / "compose.wrong-order.yaml")
    right = str(root / "compose.right-order.yaml")
    errors, warnings = optin_guard_problems(config, wrong, dict(OPTED_IN))
    assert len(errors) == 2 and warnings == []
    assert optin_guard_problems(config, right, dict(OPTED_IN)) == ([], [])
    # Not opted in (no marker): the same wrong order is nobody's business.
    assert optin_guard_problems(config, wrong, dict(WRITE)) == ([], [])
    # A compose file with no pgBackRest secrets at all, even with the marker.
    plain = root / "compose.plain.yaml"
    plain.write_text("services:\n  db:\n    image: x\n    volumes: ['pgbackrest_conf:/etc/pgbackrest/conf.d']\n"
                     "volumes:\n  pgbackrest_conf:\n", encoding="utf-8")  # fmt: skip
    assert optin_guard_problems(config, str(plain), dict(OPTED_IN)) == ([], [])


@needs_compose
def test_preflight_prints_and_refuses_before_anything_starts(tmp_path: Path, capsys) -> None:
    root = _project(tmp_path)
    config = _config(root)
    assert optin_preflight(config, str(root / "compose.wrong-order.yaml"), dict(OPTED_IN), what="dk dev up") == 1
    err = capsys.readouterr().err
    assert "pgbackrest_conf -> /etc/pgbackrest/conf.d" in err and "dk dev up: refused" in err
    assert optin_preflight(config, str(root / "compose.right-order.yaml"), dict(OPTED_IN)) == 0
    assert capsys.readouterr().err == ""


@needs_compose
def test_preflight_warns_but_goes_ahead_for_a_postgres_conf_mount_alone(tmp_path: Path, capsys) -> None:
    root = _project(tmp_path)
    (root / "compose.warn.yaml").write_text(
        (root / "compose.base.yaml").read_text(encoding="utf-8")
        .replace("      - pgbackrest_conf:/etc/pgbackrest/conf.d\n", "")
        .replace("postgres_conf:/etc/postgresql/conf.d", "pg_settings:/etc/postgresql/conf.d")
        .replace("  pgbackrest_conf:\n", "  pg_settings:\n"),
        encoding="utf-8",
    )  # fmt: skip
    assert optin_preflight(_config(root), str(root / "compose.warn.yaml"), dict(OPTED_IN)) == 0
    err = capsys.readouterr().err
    assert err.startswith("Warning:") and "pg_settings -> /etc/postgresql/conf.d" in err


@needs_compose
def test_preflight_checks_the_configured_db_service(tmp_path: Path) -> None:
    root = _project(tmp_path)
    renamed = root / "compose.renamed.yaml"
    renamed.write_text(
        (root / "compose.base.yaml").read_text(encoding="utf-8").replace("  db:", "  database:"), encoding="utf-8"
    )  # fmt: skip
    wrong = str(renamed)
    assert optin_preflight(_config(root, has_stack=True, service="database"), wrong, dict(OPTED_IN)) == 1
    assert optin_preflight(_config(root, has_stack=True, service="db"), wrong, dict(OPTED_IN)) == 0


def test_preflight_costs_nothing_for_a_project_that_did_not_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("must not run docker compose")

    monkeypatch.setattr("catalpa_tooling.pgbackrest_env._declared_compose_config", boom)
    assert optin_preflight(SimpleNamespace(), "compose.yml", dict(WRITE)) == 0
    assert optin_preflight(SimpleNamespace(), "", dict(OPTED_IN)) == 0


# --- B: an incomplete write configuration ---------------------------------------------------------


def test_incomplete_opted_in_env_exports_no_pgbackrest_variables(capsys) -> None:
    env = dict(INCOMPLETE)
    assert apply_pgbackrest_env(NEW_CONFIG, env) is True
    assert not any(k.startswith("PGBACKREST_") for k in env), sorted(env)
    assert env[oneoff.OPT_IN_ENV] == "1"
    assert env["PGBR_S3_WRITE_KEY"] == "" and env["PGBR_S3_WRITE_SECRET"] == ""  # sources stay defined
    err = capsys.readouterr().err
    assert "missing required env for write mode: PGBR_S3_WRITE_REGION, PGBR_S3_WRITE_KEY" in err
    assert "pg_wal" in err


def test_complete_opted_in_env_is_unchanged() -> None:
    env = dict(WRITE)
    apply_pgbackrest_env(NEW_CONFIG, env)
    assert env["PGBACKREST_STANZA"] == "prod" and env["PGBACKREST_REPO1_S3_BUCKET"] == "bkt"
    assert incomplete_write_config(env) == []
    assert refuse_incomplete_write_config(env) == 0


@pytest.mark.parametrize(
    ("env", "refused"),
    [
        (INCOMPLETE, True),
        ({"PGBR_S3_WRITE_KEY": KEY}, True),
        (WRITE, False),  # complete
        ({}, False),  # mode none
        ({"PGBR_S3_WRITE_KEY": "", "PGBR_S3_WRITE_SECRET": ""}, False),  # no-backup defaults
        (READ, False),  # read mode: its own keys
        ({"PGBR_S3_READ_BUCKET": "bkt"}, False),  # incomplete READ is not this check's
    ],
    ids=["incomplete", "key-only", "complete", "none", "empty-defaults", "read", "read-incomplete"],
)
def test_refusal_applies_to_an_incomplete_write_configuration_only(env, refused, capsys) -> None:
    opted_in = {oneoff.OPT_IN_ENV: "1", **env}
    assert (refuse_incomplete_write_config(opted_in, what="dk x up") == 1) is refused
    err = capsys.readouterr().err
    assert ("missing required env for write mode" in err) is refused
    assert ("dk x up: refused, nothing was started or changed." in err) is refused
    # A project that did not opt in is never refused here (the conf-volume path has its own check).
    assert refuse_incomplete_write_config(dict(env)) == 0
    assert capsys.readouterr().err == ""


def test_both_write_and_read_credentials_are_still_a_conflict() -> None:
    env = {oneoff.OPT_IN_ENV: "1", **WRITE, **READ}
    assert "mutually exclusive" in incomplete_write_config(env)[0]


def test_materialize_configs_refuses_like_the_old_path(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    import catalpa_tooling.pgbackrest_volume_config as vc

    assert vc.materialize_configs({oneoff.OPT_IN_ENV: "1", **INCOMPLETE}, dry_run=False, postgres_image="img") == 1
    assert "missing required env for write mode" in capsys.readouterr().err
    # The same missing values on the conf-volume path (not opted in) are refused with the same message.
    config = SimpleNamespace(ops=SimpleNamespace(pgbackrest=SimpleNamespace(postgres_conf="x", pgbackrest_conf="y")))
    monkeypatch.setattr(vc, "_ensure_volume", lambda *a, **k: None)
    old = {**INCOMPLETE, "COMPOSE_PROJECT_NAME": "p"}
    assert vc.materialize_configs(old, dry_run=False, postgres_image="img", config=config) == 1  # type: ignore[arg-type]
    assert "missing required env for write mode" in capsys.readouterr().err


def test_materialize_configs_for_a_complete_opted_in_env_is_unchanged(capsys) -> None:
    from catalpa_tooling.pgbackrest_volume_config import materialize_configs

    assert materialize_configs({oneoff.OPT_IN_ENV: "1", **WRITE}, dry_run=False, postgres_image="img") == 0
    assert "missing required env" not in capsys.readouterr().err


# --- B: the db / restore commands (stack_commands), a recording backend ----------------------------


class _Backend:
    def __init__(self, env: dict[str, str]) -> None:
        self.env = env
        self.env_name = "stg"
        self.calls: list[str] = []

    def refused_subcommand(self, verb, sub):
        return None

    def ensure_backup_credentials(self, *a, **k):
        self.calls.append("credentials")
        return 0

    def pgbackrest(self, sub, ns, *, dry_run):
        self.calls.append(f"db {sub}")
        return 0

    def restore_all(self, *a, **k):
        self.calls.append("restore")
        return 0


@pytest.fixture(autouse=True)
def _stub_stack_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backup-settings refusal and `db restore`'s own work are not under test here."""
    from catalpa_tooling import stack_commands

    monkeypatch.setattr(stack_commands, "_refuse_write", lambda *a, **k: None)
    monkeypatch.setattr(stack_commands, "db_restore", lambda b, **k: b.calls.append("db restore") or 0)


def _run(env, verb, sub=None):
    from catalpa_tooling import stack_commands

    ns = argparse.Namespace(db_command=sub, restore_from_dumps=False, archive_file=None, yes=True,
                            configure_mode=None, restore_dry_run=False, pgbackrest_args=[], snapshot=None)  # fmt: skip
    b = _Backend(env)
    return stack_commands.run(b, verb, ns, dry_run=False), b.calls


@pytest.mark.parametrize("sub", ["backup", "init", "configure", "install-systemd", "restore"])
def test_db_changes_refuse_an_incomplete_write_configuration(sub, capsys) -> None:
    rc, calls = _run({oneoff.OPT_IN_ENV: "1", **INCOMPLETE}, "db", sub)
    assert rc == 1
    assert f"db {sub}" not in calls  # nothing ran
    assert "missing required env for write mode" in capsys.readouterr().err


def test_restore_refuses_an_incomplete_write_configuration(capsys) -> None:
    rc, calls = _run({oneoff.OPT_IN_ENV: "1", **INCOMPLETE}, "restore")
    assert rc == 1 and calls == []
    assert "refused" in capsys.readouterr().err


def test_the_credentials_step_still_comes_first(capsys) -> None:
    """`db backup` may complete the configuration by provisioning; the refusal comes after it."""
    rc, calls = _run({oneoff.OPT_IN_ENV: "1", **INCOMPLETE}, "db", "backup")
    assert rc == 1 and calls == ["credentials"]


@pytest.mark.parametrize("sub", ["info", "check", "version"])
def test_read_only_db_commands_are_not_refused_by_the_guard(sub) -> None:
    rc, calls = _run({oneoff.OPT_IN_ENV: "1", **INCOMPLETE}, "db", sub)
    assert (rc, calls) == (0, [f"db {sub}"])


@pytest.mark.parametrize(
    "env",
    [{**WRITE, oneoff.OPT_IN_ENV: "1"}, dict(INCOMPLETE), {oneoff.OPT_IN_ENV: "1", **READ}, {oneoff.OPT_IN_ENV: "1"}],
    ids=["complete", "not-opted-in", "read", "none"],
)
def test_other_configurations_go_ahead(env) -> None:
    rc, calls = _run(env, "db", "backup")
    assert rc == 0 and "db backup" in calls
    assert _run(env, "restore")[0] == 0


def test_db_exec_commands_refuse_through_validate_pgbackrest_env() -> None:
    from catalpa_tooling.pgbackrest_db import validate_pgbackrest_env

    err = validate_pgbackrest_env({oneoff.OPT_IN_ENV: "1", **INCOMPLETE})
    assert err and "missing required env for write mode" in err
    assert validate_pgbackrest_env({oneoff.OPT_IN_ENV: "1", **WRITE}) is None
    assert validate_pgbackrest_env(dict(INCOMPLETE)) is None  # not opted in: as before


# --- A and B through the real `dk <env> up` handler, compose mocked ---------------------------------


def _handler(tmp_path: Path, monkeypatch, compose: str, credentials: dict[str, str], argv=None, extra_files=None):
    """``handle_env_command`` over the guard fixtures, with ``_compose`` recording. Returns
    (call, compose argvs, steps that ran before compose)."""
    import yaml as _yaml

    from catalpa_tooling.config import load_project_config
    from catalpa_tooling.managed_deploy_env import load_managed_deploy_context
    from tests.helpers import write_minimal_tooling_tree

    monkeypatch.delenv("TOOLING_CONFIG", raising=False)
    for name in ("PGBR_S3_WRITE_KEY", "PGBR_S3_WRITE_SECRET"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "optin_guards"
    write_minimal_tooling_tree(root)
    shutil.copytree(FIXTURES, root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.json"))
    for name, text in (extra_files or {}).items():
        (root / name).write_text(text, encoding="utf-8")
    (root / "docker" / "envs" / "dev").mkdir(parents=True)
    info = {"compose_file": compose, "site_origin": "https://minimal-dev.localdev.temp.build",
            "env": {"postgres_password": "pw"}, "backups": ["db"]}  # fmt: skip
    (root / "docker" / "envs" / "dev" / "info.yaml").write_text(_yaml.safe_dump(info), encoding="utf-8")
    config = load_project_config(root)
    ctx = load_managed_deploy_context(config, "dev", credentials=credentials, register_host_key=False)
    assert ctx is not None
    ran: list[str] = []
    runs: list[tuple] = []
    monkeypatch.setattr(env_handlers, "resolve_compose_file_from_info", lambda *_: ctx.compose_file)
    monkeypatch.setattr(env_handlers, "load_managed_deploy_context", lambda *_a, **_k: ctx)
    monkeypatch.setattr(env_handlers, "resolve_env_with_compose_project", lambda _f, env, **_k: env)
    monkeypatch.setattr(env_handlers, "ensure_stack_matches_checkout", lambda *_a, **_k: (0, None))
    monkeypatch.setattr(env_handlers, "pre_up_build_is_redundant", lambda *_a, **_k: False)
    monkeypatch.setattr(env_handlers, "materialize_configs", lambda *_a, **_k: 0)  # never a real docker run
    for step in ("_ensure_stack_volumes", "_ensure_local_stack_images_built"):
        monkeypatch.setattr(env_handlers, step, lambda *_a, _s=step, **_k: ran.append(_s) or 0)
    monkeypatch.setattr(env_handlers, "sync_local_proxy_for_compose_action", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        env_handlers, "_compose", lambda _f, *args, **_k: runs.append(args) or SimpleNamespace(returncode=0)
    )
    ns = argparse.Namespace(env_name="dev", env_command="compose", compose_argv=argv or [], dry_run=False,
                            tag=None, yes=False)  # fmt: skip
    return (lambda: env_handlers.handle_env_command(ns, config)), runs, ran


LOWER_WRITE = {k.lower(): v for k, v in WRITE.items()}
LOWER_INCOMPLETE = {k.lower(): v for k, v in INCOMPLETE.items()}


@needs_compose
def test_up_refuses_the_old_conf_volume_before_anything_runs(tmp_path, monkeypatch, capsys) -> None:
    call, runs, ran = _handler(tmp_path, monkeypatch, "compose.wrong-order.yaml", LOWER_WRITE)
    assert call() == 1
    assert runs == [] and ran == []  # no volumes, no build, no `up`
    err = capsys.readouterr().err
    assert "pgbackrest_conf -> /etc/pgbackrest/conf.d" in err and "refused, nothing was started" in err


@needs_compose
def test_up_goes_ahead_with_the_overlay_after_the_base(tmp_path, monkeypatch) -> None:
    call, runs, _ran = _handler(tmp_path, monkeypatch, "compose.right-order.yaml", LOWER_WRITE)
    assert call() == 0
    assert [a[0] for a in runs] == ["up"]


@needs_compose
def test_up_refuses_an_incomplete_write_configuration(tmp_path, monkeypatch, capsys) -> None:
    call, runs, ran = _handler(tmp_path, monkeypatch, "compose.right-order.yaml", LOWER_INCOMPLETE)
    assert call() == 1
    assert runs == [] and ran == []
    err = capsys.readouterr().err
    assert "missing required env for write mode: PGBR_S3_WRITE_REGION" in err
    assert "PGBACKREST_STANZA" not in err.replace("PGBACKREST_* settings", "")


@needs_compose
@pytest.mark.parametrize("verb", ["ps", "logs"])
def test_diagnostic_compose_verbs_are_not_refused(tmp_path, monkeypatch, verb) -> None:
    for credentials, compose in ((LOWER_INCOMPLETE, "compose.right-order.yaml"), (LOWER_WRITE, "compose.wrong-order.yaml")):
        call, runs, _ran = _handler(tmp_path / compose, monkeypatch, compose, credentials, argv=[verb])
        assert call() == 0
        assert [a[0] for a in runs] == [verb]


@needs_compose
def test_not_opted_in_is_unaffected(tmp_path, monkeypatch, capsys) -> None:
    """The old conf volume mounted and no pgBackRest secrets declared: that is the conf-volume path,
    which this check has nothing to say about."""
    plain = (
        "services:\n  db:\n    image: x\n    volumes: ['pgbackrest_conf:/etc/pgbackrest/conf.d']\n"
        "volumes:\n  pgbackrest_conf:\n"
    )
    call, runs, _ran = _handler(
        tmp_path, monkeypatch, "compose.plain.yaml", LOWER_WRITE, extra_files={"compose.plain.yaml": plain}
    )
    assert call() == 0
    assert [a[0] for a in runs] == ["up"]
    assert "refused" not in capsys.readouterr().err


# --- `dk <env> check` / `apply` on a rendered compose host --------------------------------------------


@needs_compose
@pytest.mark.parametrize("command", ["check", "apply"])
def test_rendered_check_and_apply_report_and_refuse(tmp_path, monkeypatch, capsys, command) -> None:
    from catalpa_tooling.compose_render import cli as render_cli

    monkeypatch.setattr(render_cli, "_host_command", lambda *a, **k: pytest.fail("touched the host"))
    monkeypatch.setattr(render_cli, "compare_render", lambda *a, **k: [])
    monkeypatch.setattr(render_cli, "render_compose_env", lambda *a, **k: SimpleNamespace(files={}))
    monkeypatch.setattr(render_cli, "generated_dir", lambda c, e: c.repo_root / "gen")
    monkeypatch.setattr(render_cli, "declared_secret_problems_for_env", lambda *a, **k: [])
    ns = argparse.Namespace(env_command=command, secrets_command=None)

    def run(compose: str, credentials: dict[str, str], sub: str) -> int:
        _call, _runs, _ran = _handler(tmp_path / sub, monkeypatch, compose, {})
        from catalpa_tooling.compose_render import render as render_mod

        config_root = tmp_path / sub / "optin_guards"
        from catalpa_tooling.config import load_project_config

        config = load_project_config(config_root)
        monkeypatch.setattr(
            "catalpa_tooling.fcos.render.compose_env",
            lambda cfg, env_name, info, markers: (str(config_root / compose), {**{k.upper(): "m" for k in credentials}}, False),
        )
        monkeypatch.setattr(render_mod, "credential_markers", lambda *a, **k: {})
        monkeypatch.setattr("catalpa_tooling.fcos.render._read_info", lambda *a, **k: {})
        return render_cli.handle(ns, config, "dev")

    assert run("compose.wrong-order.yaml", LOWER_WRITE, "a") == 1
    err = capsys.readouterr().err
    assert "pgbackrest_conf -> /etc/pgbackrest/conf.d" in err
    assert run("compose.right-order.yaml", LOWER_INCOMPLETE, "b") == 1
    assert "missing required env for write mode" in capsys.readouterr().err
    if command == "check":
        assert run("compose.right-order.yaml", LOWER_WRITE, "c") == 0
    else:
        # `apply` of a clean project goes on to the host step (stubbed to fail the test above): skip.
        pass


def test_the_fixture_compose_files_are_valid_yaml() -> None:
    for name in ("compose.base.yaml", "compose.overlay.yaml", "compose.right-order.yaml", "compose.wrong-order.yaml"):
        assert yaml.safe_load((FIXTURES / name).read_text(encoding="utf-8").replace("!override", "")) is not None
    assert os.path.isdir(FIXTURES)
