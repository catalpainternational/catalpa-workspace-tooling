"""pgBackRest settings as PGBACKREST_* variables for compose (#149 slice 1)."""

from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalpa_tooling import pgbackrest_env
from catalpa_tooling.dc_backup.hosts import DC_BACKUP_CA_CONTAINER_PATH
from catalpa_tooling.fcos.backups import PGBR_OPTION, pgbackrest_env_var
from catalpa_tooling.pgbackrest_env import (
    SECRET_SOURCES,
    apply_pgbackrest_env,
    apply_pgbackrest_env_from_compose,
    declares_pgbackrest_secrets,
    pgbackrest_container_env,
)
from catalpa_tooling.pgbackrest_volume_config import (
    _extract_stanza_vars,
    render_pgbackrest_ini,
)

FIXTURES = Path(__file__).parent / "fixtures" / "pgbackrest_env"
KEY, SECRET = "AKIA-TEST-KEY-1234", "test-secret-value-5678"

WRITE = {
    "PGBR_S3_WRITE_BUCKET": "bkt",
    "PGBR_S3_WRITE_REGION": "ams3",
    "PGBR_S3_WRITE_ENDPOINT": "ams3.example.com",
    "PGBR_S3_WRITE_KEY": KEY,
    "PGBR_S3_WRITE_SECRET": SECRET,
    "PGBR_S3_WRITE_REPO_PATH": "/prod",
    "PGBR_S3_WRITE_URI_STYLE": "path",
    "PGBR_S3_WRITE_VERIFY_TLS": "n",
    "PGBR_S3_WRITE_STANZA": "prod",
    "PGBR_S3_WRITE_RETENTION_FULL": "14",
}
SECRET_VARS = {"PGBACKREST_REPO1_S3_KEY", "PGBACKREST_REPO1_S3_KEY_SECRET"}

needs_compose = pytest.mark.skipif(
    shutil.which("docker") is None
    or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode != 0,
    reason="docker compose not installed",
)


# --- the mapping table ----------------------------------------------------------------------


def test_every_non_secret_credential_maps_to_its_documented_variable() -> None:
    out = pgbackrest_container_env(WRITE)
    expected = {
        "PGBACKREST_REPO1_S3_BUCKET": "bkt",
        "PGBACKREST_REPO1_S3_REGION": "ams3",
        "PGBACKREST_REPO1_S3_ENDPOINT": "ams3.example.com",
        "PGBACKREST_REPO1_PATH": "/prod",
        "PGBACKREST_REPO1_S3_URI_STYLE": "path",
        "PGBACKREST_REPO1_STORAGE_VERIFY_TLS": "n",
        "PGBACKREST_STANZA": "prod",
        "PGBACKREST_REPO1_RETENTION_FULL": "14",
        "PGBACKREST_REPO1_TYPE": "s3",
    }
    assert {k: out[k] for k in expected} == expected


def test_the_table_is_the_quadlet_renders() -> None:
    from catalpa_tooling.fcos import backups

    assert backups.PGBR_OPTION is PGBR_OPTION
    non_secret = {s: o for s, o in PGBR_OPTION.items() if s not in ("KEY", "SECRET")}
    out = pgbackrest_container_env(WRITE)
    for option in non_secret.values():
        assert pgbackrest_env_var(option) in out


def test_defaults_without_tuning_match_what_the_conf_volume_gets_today() -> None:
    out = pgbackrest_container_env(WRITE)
    assert out["PGBACKREST_REPO1_BUNDLE"] == "y"
    assert out["PGBACKREST_REPO1_BLOCK"] == "y"
    assert out["PGBACKREST_PROCESS_MAX"] == "2"
    assert out["PGBACKREST_ARCHIVE_ASYNC"] == "y"
    assert out["PGBACKREST_REPO1_RETENTION_FULL_TYPE"] == "time"
    assert out["PGBACKREST_COMPRESS_LEVEL"] == "3"
    assert "PGBACKREST_START_FAST" not in out  # only when asked for (#250)


def test_tuning_from_info_yaml_env() -> None:
    env = {
        **WRITE,
        "PGBR_REPO1_BUNDLE": "false",
        "PGBR_REPO1_BLOCK": "no",
        "PGBR_PROCESS_MAX": "4",
        "PGBR_START_FAST": "true",
        "PGBR_ARCHIVE_ASYNC": "0",
        "PGBR_REPO1_RETENTION_FULL_TYPE": "count",
        "PGBR_COMPRESS_LEVEL": "6",
    }
    out = pgbackrest_container_env(env)
    assert out["PGBACKREST_REPO1_BUNDLE"] == "n"
    assert out["PGBACKREST_REPO1_BLOCK"] == "n"
    assert out["PGBACKREST_PROCESS_MAX"] == "4"
    assert out["PGBACKREST_START_FAST"] == "y"
    assert out["PGBACKREST_ARCHIVE_ASYNC"] == "n"
    assert out["PGBACKREST_REPO1_RETENTION_FULL_TYPE"] == "count"
    assert out["PGBACKREST_COMPRESS_LEVEL"] == "6"


def test_retention_credential_beats_tuning_beats_default() -> None:
    base = {k: v for k, v in WRITE.items() if k != "PGBR_S3_WRITE_RETENTION_FULL"}
    assert pgbackrest_container_env(base)["PGBACKREST_REPO1_RETENTION_FULL"] == "30"
    tuned = {**base, "PGBR_REPO1_RETENTION_FULL": "7"}
    assert pgbackrest_container_env(tuned)["PGBACKREST_REPO1_RETENTION_FULL"] == "7"
    both = {**tuned, "PGBR_S3_WRITE_RETENTION_FULL": "14"}
    assert pgbackrest_container_env(both)["PGBACKREST_REPO1_RETENTION_FULL"] == "14"


def test_ca_file_when_the_dc_backup_ca_is_mounted() -> None:
    out = pgbackrest_container_env({**WRITE, "DC_BACKUP_CA_FILE": "/etc/ssl/ca.pem"})
    assert out["PGBACKREST_REPO1_STORAGE_CA_FILE"] == DC_BACKUP_CA_CONTAINER_PATH
    assert "PGBACKREST_REPO1_STORAGE_CA_FILE" not in pgbackrest_container_env(WRITE)


def test_the_conf_volume_ini_and_the_variables_agree() -> None:
    """Until the volume path goes (slice 2) both exist: they must say the same."""
    env = {**WRITE, "PGBR_PROCESS_MAX": "3", "PGBR_COMPRESS_LEVEL": "5", "PGBR_START_FAST": "y"}
    ini = configparser.ConfigParser()
    ini.read_string(render_pgbackrest_ini("write", _extract_stanza_vars(env, "PGBR_S3_WRITE_"), env))
    out = pgbackrest_container_env(env)
    for section in ("global", "global:archive-push"):
        for option, value in ini[section].items():
            if option in ("repo1-s3-key", "repo1-s3-key-secret"):
                continue
            assert out[pgbackrest_env_var(option)] == value, option
    # ... and the file has nothing the variables lack.
    assert out["PGBACKREST_STANZA"] == "prod"


# --- secrets and empties --------------------------------------------------------------------


def test_the_secrets_are_never_container_variables() -> None:
    out = pgbackrest_container_env(WRITE)
    assert not SECRET_VARS & set(out)
    assert not {KEY, SECRET} & set(out.values())
    assert not any(KEY in v or SECRET in v for v in out.values())


def test_no_empty_values() -> None:
    env = {
        **WRITE,
        "PGBR_S3_WRITE_ENDPOINT": "",
        "PGBR_S3_WRITE_URI_STYLE": "  ",
        "PGBR_S3_WRITE_RETENTION_FULL": "",
        "PGBR_PROCESS_MAX": "",
        "PGBR_COMPRESS_LEVEL": "   ",
        "PGBR_REPO1_BUNDLE": "",
    }
    out = pgbackrest_container_env(env)
    assert all(v.strip() for v in out.values())
    assert "PGBACKREST_REPO1_S3_ENDPOINT" not in out
    assert "PGBACKREST_REPO1_S3_URI_STYLE" not in out
    assert out["PGBACKREST_PROCESS_MAX"] == "2"  # the default, not an empty string


@pytest.mark.parametrize(
    "env",
    [
        {},  # no backups
        {"PGBR_S3_WRITE_KEY": "", "PGBR_S3_WRITE_SECRET": ""},  # credentials present but empty
        {  # read mode (restore_from): db never gets the read keys
            "PGBR_S3_READ_BUCKET": "bkt",
            "PGBR_S3_READ_KEY": KEY,
            "PGBR_S3_READ_SECRET": SECRET,
            "PGBR_S3_READ_STANZA": "prod",
        },
    ],
)
def test_nothing_for_an_env_that_does_not_write(env: dict[str, str]) -> None:
    assert pgbackrest_container_env(env) == {}


# --- opt-in ---------------------------------------------------------------------------------


NEW_CONFIG = {
    "services": {"db": {}},
    "secrets": {
        "pgbackrest_s3_key": {"environment": "PGBR_S3_WRITE_KEY"},
        "pgbackrest_s3_key_secret": {"environment": "PGBR_S3_WRITE_SECRET"},
    },
}


def test_old_compose_is_untouched() -> None:
    for config in ({}, {"services": {"db": {}}}, {"secrets": {"x": {"file": "./x"}}},
                   {"secrets": {"x": {"environment": "OTHER"}}}):
        env = dict(WRITE)
        before = dict(env)
        assert apply_pgbackrest_env(config, env) is False
        assert env == before


def test_new_compose_gets_variables_and_secret_sources() -> None:
    env = dict(WRITE)
    assert apply_pgbackrest_env(NEW_CONFIG, env) is True
    assert env["PGBACKREST_STANZA"] == "prod"
    assert env["PGBR_S3_WRITE_KEY"] == KEY and env["PGBR_S3_WRITE_SECRET"] == SECRET
    assert not SECRET_VARS & set(env)


def test_new_compose_without_backups_defines_empty_sources_and_no_variables() -> None:
    env = {"POSTGRES_PASSWORD": "x"}
    assert apply_pgbackrest_env(NEW_CONFIG, env) is True
    # The opt-in marker for dk's one-offs (#149 slice 2a) is the only addition: a flag, no targets
    # (the secrets sit at the helper's default paths).
    assert env == {
        "POSTGRES_PASSWORD": "x",
        "PGBR_S3_WRITE_KEY": "",
        "PGBR_S3_WRITE_SECRET": "",
        "DK_PGBACKREST_SECRETS_AS_FILES": "1",
    }


def test_one_declared_secret_is_enough_to_opt_in() -> None:
    config = {"secrets": {"k": {"environment": "PGBR_S3_WRITE_KEY"}}}
    assert declares_pgbackrest_secrets(config)
    env: dict[str, str] = {}
    apply_pgbackrest_env(config, env)
    assert set(SECRET_SOURCES) <= set(env)


def test_incomplete_credentials_are_reported(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"PGBR_S3_WRITE_BUCKET": "bkt", "PGBR_S3_WRITE_STANZA": "prod"}
    apply_pgbackrest_env(NEW_CONFIG, env)
    err = capsys.readouterr().err
    assert "PGBR_S3_WRITE_KEY" in err and "PGBR_S3_WRITE_REGION" in err


# --- with a real compose file (resolved by `docker compose config`, no daemon needed) ----------


def _resolve(compose: str, env: dict[str, str], tmp: Path) -> dict:
    return json.loads(
        subprocess.run(
            ["docker", "compose", "-f", str(FIXTURES / compose), "config", "--format", "json"],
            env={**os.environ, **env},
            cwd=tmp,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )


@needs_compose
def test_fixture_old_compose_does_not_opt_in(tmp_path: Path) -> None:
    config = SimpleNamespace(repo_root=tmp_path)
    env = {**WRITE, "POSTGRES_PASSWORD": "pw"}
    before = dict(env)
    assert apply_pgbackrest_env_from_compose(config, str(FIXTURES / "compose.old.yaml"), env) is False
    assert env == before


@needs_compose
def test_fixture_new_compose_end_to_end(tmp_path: Path) -> None:
    config = SimpleNamespace(repo_root=tmp_path)
    env = {**WRITE, "POSTGRES_PASSWORD": "pw"}
    assert apply_pgbackrest_env_from_compose(config, str(FIXTURES / "compose.new.yaml"), env) is True

    resolved = _resolve("compose.new.yaml", env, tmp_path)
    container_env = resolved["services"]["db"]["environment"]
    assert container_env["PGBACKREST_STANZA"] == "prod"
    assert container_env["PGBACKREST_REPO1_S3_BUCKET"] == "bkt"
    # The project's own entry; dk doesn't supply it.
    assert container_env["PGBACKREST_PG1_PATH"] == "/var/lib/postgresql/data"
    # The secrets reach the container as compose secrets only: not as variables, and not in the
    # resolved config at all.
    assert not SECRET_VARS & set(container_env)
    assert KEY not in json.dumps(resolved) and SECRET not in json.dumps(resolved)
    assert sorted(s["source"] for s in resolved["services"]["db"]["secrets"]) == [
        "pgbackrest_s3_key",
        "pgbackrest_s3_key_secret",
    ]
    # A setting dk has no value for stays a bare name (unset in the container), never "".
    assert container_env["PGBACKREST_REPO1_STORAGE_CA_FILE"] is None
    assert "" not in container_env.values()


@needs_compose
def test_fixture_new_compose_without_backups(tmp_path: Path) -> None:
    config = SimpleNamespace(repo_root=tmp_path)
    env = {"POSTGRES_PASSWORD": "pw"}
    assert apply_pgbackrest_env_from_compose(config, str(FIXTURES / "compose.new.yaml"), env) is True
    container_env = _resolve("compose.new.yaml", env, tmp_path)["services"]["db"]["environment"]
    assert container_env["PGBACKREST_STANZA"] is None
    assert "" not in container_env.values()


def test_apply_from_compose_with_no_compose_file(tmp_path: Path) -> None:
    env = dict(WRITE)
    assert apply_pgbackrest_env_from_compose(SimpleNamespace(repo_root=tmp_path), "", env) is False
    assert env == WRITE


def test_module_documents_its_secret_sources() -> None:
    assert set(pgbackrest_env.SECRET_SOURCES) == {"PGBR_S3_WRITE_KEY", "PGBR_S3_WRITE_SECRET"}


# --- every path that runs compose from a deploy context (dk db / transfer / smoke / worktree) ---


def _context(tmp_path: Path, compose: str, credentials: dict[str, str], info_extra=None, **kwargs):
    """A deploy context for ``compose`` under a throwaway project (no sops: credentials given)."""
    import yaml

    from catalpa_tooling.config import load_project_config
    from catalpa_tooling.managed_deploy_env import load_managed_deploy_context
    from tests.helpers import write_minimal_tooling_tree

    write_minimal_tooling_tree(tmp_path)
    shutil.copy(FIXTURES / compose, tmp_path / "compose.test.yaml")
    env_dir = tmp_path / "docker" / "envs" / "dev"
    env_dir.mkdir(parents=True)
    info = {
        "compose_file": "compose.test.yaml",
        "site_origin": "https://minimal-dev.localdev.temp.build",
        "env": {"postgres_password": "pw"},
        **(info_extra or {}),
    }
    (env_dir / "info.yaml").write_text(yaml.safe_dump(info), encoding="utf-8")
    config = load_project_config(tmp_path)
    ctx = load_managed_deploy_context(config, "dev", credentials=credentials, register_host_key=False, **kwargs)
    assert ctx is not None
    return config, ctx


LOWER = {k.lower(): v for k, v in WRITE.items()}
READ_ONLY = {"pgbr_s3_read_bucket": "bkt", "pgbr_s3_read_key": KEY, "pgbr_s3_read_secret": SECRET,
             "pgbr_s3_read_stanza": "prod"}


@needs_compose
def test_context_env_for_an_opted_in_project_with_credentials(
    tmp_path: Path, isolated_tooling: None
) -> None:
    from catalpa_tooling.stack_backend import ComposeBackend

    _config, ctx = _context(tmp_path, "compose.new.yaml", LOWER)
    for env in (ctx.env_add, ComposeBackend(ctx).env):  # the backend is what ensure-db and transfer use
        assert env["PGBACKREST_STANZA"] == "prod"
        assert env["PGBR_S3_WRITE_KEY"] == KEY
        assert not SECRET_VARS & set(env)


@needs_compose
@pytest.mark.parametrize("credentials", [{}, READ_ONLY], ids=["no-backups", "restore_from"])
def test_context_env_for_an_opted_in_project_without_write_credentials(
    tmp_path: Path, isolated_tooling: None, credentials: dict[str, str]
) -> None:
    from catalpa_tooling.stack_backend import ComposeBackend

    _config, ctx = _context(tmp_path, "compose.new.yaml", credentials)
    for env in (ctx.env_add, ComposeBackend(ctx).env):
        assert env["PGBR_S3_WRITE_KEY"] == "" and env["PGBR_S3_WRITE_SECRET"] == ""
        assert not any(k.startswith("PGBACKREST_") for k in env)


@needs_compose
def test_context_env_for_a_project_that_did_not_opt_in(tmp_path: Path, isolated_tooling: None) -> None:
    _config, ctx = _context(tmp_path, "compose.old.yaml", LOWER)
    assert not any(k.startswith("PGBACKREST_") for k in ctx.env_add)
    _config, ctx = _context(tmp_path / "b", "compose.old.yaml", {})
    assert "PGBR_S3_WRITE_KEY" not in ctx.env_add


@needs_compose
@pytest.mark.parametrize(
    ("credentials", "has_vars"), [(LOWER, True), ({}, False), (READ_ONLY, False)]
)
def test_ensure_db_running_up_sees_the_variables_and_sources(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    credentials: dict[str, str],
    has_vars: bool,
) -> None:
    from catalpa_tooling import pgbackrest_db
    from catalpa_tooling.stack_backend import ComposeBackend

    config, ctx = _context(tmp_path, "compose.new.yaml", credentials)
    seen: list[dict[str, str]] = []

    def fake_run(argv, **kwargs):
        if "up" in argv:
            seen.append(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    answers = iter([False, True])  # not running, then up
    monkeypatch.setattr(pgbackrest_db, "db_service_responds", lambda *a, **k: next(answers))
    monkeypatch.setattr(pgbackrest_db, "ensure_db_compose_volumes", lambda *a, **k: 0)
    monkeypatch.setattr(pgbackrest_db, "run_cmd", fake_run)
    assert ComposeBackend(ctx).ensure_db_running() == 0
    (up_env,) = seen
    assert ("PGBACKREST_STANZA" in up_env) is has_vars
    assert "PGBR_S3_WRITE_KEY" in up_env and "PGBR_S3_WRITE_SECRET" in up_env
    if not has_vars:
        assert up_env["PGBR_S3_WRITE_KEY"] == "" and up_env["PGBR_S3_WRITE_SECRET"] == ""


@needs_compose
def test_a_marker_context_is_not_touched(tmp_path: Path, isolated_tooling: None) -> None:
    """`dk <env> render` and `fetch media` build a context from credentials=markers: the opt-in
    must not add anything to it, whatever the compose file declares."""
    from catalpa_tooling.fcos.quadlets import SECRET_MARK

    markers = {k: SECRET_MARK.format(key=k.upper()) for k in LOWER}
    _config, opted_in = _context(tmp_path / "a", "compose.new.yaml", markers, pgbackrest_env=False)
    _config, plain = _context(tmp_path / "b", "compose.old.yaml", markers)
    assert not any(k.startswith("PGBACKREST_") for k in opted_in.env_add)
    assert opted_in.env_add["PGBR_S3_WRITE_KEY"] == SECRET_MARK.format(key="PGBR_S3_WRITE_KEY")
    # Same settings as a project that never opted in (modulo the dirs each was built under).
    keys = set(opted_in.env_add) ^ set(plain.env_add)
    assert not keys, keys


@needs_compose
def test_render_settings_of_an_opted_in_project_are_unchanged(
    tmp_path: Path, isolated_tooling: None
) -> None:
    """The render's compose_env, which is what the committed files are resolved with."""
    from catalpa_tooling.fcos.quadlets import SECRET_MARK
    from catalpa_tooling.fcos.render import compose_env

    markers = {k: SECRET_MARK.format(key=k.upper()) for k in LOWER}
    config_a, _ = _context(tmp_path / "a", "compose.new.yaml", markers, pgbackrest_env=False)
    config_b, _ = _context(tmp_path / "b", "compose.old.yaml", markers)
    info = {"compose_file": "compose.test.yaml", "site_origin": "https://minimal-dev.localdev.temp.build",
            "env": {"postgres_password": "pw"}}
    _f, env_a, _p = compose_env(config_a, "dev", info, markers)
    _f, env_b, _p = compose_env(config_b, "dev", info, markers)
    assert set(env_a) == set(env_b)
    assert not any(k.startswith("PGBACKREST_") for k in env_a)


# --- the backup-roles check must not read slice 1's empty defaults as credentials ---


def _roles_for(config, ctx):
    from catalpa_tooling.env_handlers import _backup_roles

    return _backup_roles(config, "dev", ctx.info, ctx.env_add)


@needs_compose
def test_opted_in_env_without_backups_and_credentials_is_not_refused(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    config, ctx = _context(tmp_path, "compose.new.yaml", {})
    assert ctx.env_add["PGBR_S3_WRITE_KEY"] == ""  # the defaults are there, as slice 1 defines them
    roles = _roles_for(config, ctx)
    assert roles is not None and not roles.backups
    assert "doesn't back up" not in capsys.readouterr().err


@needs_compose
def test_real_write_credentials_without_backups_are_still_refused(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    config, ctx = _context(tmp_path, "compose.new.yaml", LOWER)
    assert _roles_for(config, ctx) is None
    assert "doesn't back up db" in capsys.readouterr().err


@needs_compose
def test_read_credentials_behave_as_before(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    config, ctx = _context(tmp_path, "compose.new.yaml", READ_ONLY)
    assert _roles_for(config, ctx) is None  # no restore_from: still refused
    assert "read credentials" in capsys.readouterr().err


@needs_compose
def test_empty_write_credentials_with_backups_and_real_ones_with_backups(
    tmp_path: Path, isolated_tooling: None
) -> None:
    config, ctx = _context(tmp_path / "a", "compose.new.yaml", {}, info_extra={"backups": ["db"]})
    roles = _roles_for(config, ctx)
    assert roles is not None and roles.backups == {"db"}
    config, ctx = _context(tmp_path / "b", "compose.new.yaml", LOWER, info_extra={"backups": ["db"]})
    assert _roles_for(config, ctx) is not None
    assert ctx.env_add["PGBACKREST_STANZA"] == "prod"
    assert not SECRET_VARS & set(ctx.env_add)
