"""``dk <env> up`` refuses before compose runs when a declared secret has no source (#149).

A real ``up`` with an unset ``environment:`` source exits 1 but leaves the container created and
not started, so the check has to come first, on every compose env (docs/COMPOSE_SECRETS.md).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalpa_tooling import compose_secrets, env_handlers
from catalpa_tooling.compose_secrets import compose_secret_preflight
from catalpa_tooling.config import ProjectConfig, load_project_config
from tests.helpers import write_minimal_tooling_tree

FIXTURES = Path(__file__).parent / "fixtures" / "pgbackrest_env"
_REAL = compose_secrets.declared_secret_problems
needs_compose = pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker compose config")


@pytest.fixture
def config(tmp_path: Path, isolated_tooling: None) -> ProjectConfig:
    write_minimal_tooling_tree(tmp_path)
    return load_project_config(tmp_path)


def _preflight(config, secrets, env, monkeypatch, *, raises=None) -> int:
    """The preflight with ``docker compose config`` replaced by ``secrets``."""

    def resolver(_root, _file, run_env):
        if raises:
            raise raises
        assert env.items() <= run_env.items()  # dk's env is what gets resolved
        return {"secrets": secrets}

    monkeypatch.setattr(
        compose_secrets,
        "declared_secret_problems",
        lambda cfg, f, e, exempt: _REAL(cfg, f, e, resolver=resolver, exempt=exempt),
    )
    return compose_secret_preflight(config, "compose.yml", env)


def test_unset_source_is_refused_with_the_check_message(config, monkeypatch, capsys) -> None:
    monkeypatch.delenv("TOK_SRC", raising=False)
    rc = _preflight(config, {"tok": {"environment": "TOK_SRC"}}, {"OTHER": "x"}, monkeypatch)
    err = capsys.readouterr().err
    assert rc == 1
    assert "compose secrets whose source variable is not defined:" in err
    assert "secret tok: its source variable TOK_SRC is not defined" in err
    assert "define TOK_SRC" in err and "let dk define it" in err
    assert "Nothing was started." in err


def test_empty_and_defined_sources_are_accepted(config, monkeypatch, capsys) -> None:
    secrets = {"a": {"environment": "A_SRC"}, "b": {"environment": "B_SRC"}}
    assert _preflight(config, secrets, {"A_SRC": "", "B_SRC": "v"}, monkeypatch) == 0
    assert capsys.readouterr().err == ""


def test_source_from_the_operators_environment_counts(config, monkeypatch) -> None:
    """Compose reads the operator's environment too, so `up` would succeed."""
    monkeypatch.setenv("TOK_SRC", "from-the-shell")
    assert _preflight(config, {"tok": {"environment": "TOK_SRC"}}, {}, monkeypatch) == 0


def test_dk_defined_pgbackrest_sources_are_not_exempt_here(config, monkeypatch, capsys) -> None:
    """By `up`, dk has defined them (slice 1); a missing one is a bug, not an exemption."""
    monkeypatch.delenv("PGBR_S3_WRITE_KEY", raising=False)
    secrets = {"k": {"environment": "PGBR_S3_WRITE_KEY"}}
    assert _preflight(config, secrets, {}, monkeypatch) == 1
    assert _preflight(config, secrets, {"PGBR_S3_WRITE_KEY": ""}, monkeypatch) == 0


def test_no_secrets_declared_is_a_silent_no_op(config, monkeypatch, capsys) -> None:
    assert _preflight(config, {}, {}, monkeypatch) == 0
    assert _preflight(config, {"f": {"file": "./x"}}, {}, monkeypatch) == 0
    assert capsys.readouterr().err == ""


def test_compose_that_does_not_resolve_is_skipped(config, monkeypatch, capsys) -> None:
    from catalpa_tooling.fcos.render import RenderError

    for exc in (RenderError("docker compose config failed"), subprocess.TimeoutExpired("docker", 1),
                ValueError("bad json")):
        assert _preflight(config, {}, {}, monkeypatch, raises=exc) == 0
    assert capsys.readouterr().err == ""


# --- through the real `up` handler, compose mocked ------------------------------------------


def _handler(tmp_path: Path, monkeypatch, *, extra_secret: bool, token: str | None, argv=None):
    """``handle_env_command`` for the slice-1 fixture (plus an ``API_TOKEN`` secret when asked),
    with ``_compose`` recording instead of running. Returns (call, compose argvs)."""
    from tests.test_pgbackrest_env import _context

    text = (FIXTURES / "compose.new.yaml").read_text(encoding="utf-8")
    if extra_secret:
        text = text.replace("secrets: [pgbackrest_s3_key,", "secrets: [api_token, pgbackrest_s3_key,")
        text += "  api_token:\n    environment: API_TOKEN\n"
    fixture = tmp_path / "fixtures"
    fixture.mkdir()
    (fixture / "compose.custom.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setattr("tests.test_pgbackrest_env.FIXTURES", fixture)
    for name in ("API_TOKEN", "PGBR_S3_WRITE_KEY", "PGBR_S3_WRITE_SECRET"):
        monkeypatch.delenv(name, raising=False)
    config, ctx = _context(tmp_path / "proj", "compose.custom.yaml", {})
    if token is not None:
        ctx.env_add["API_TOKEN"] = token
    ctx.info["backups"] = ["db"]  # else slice 1's empty PGBR_S3_WRITE_* defaults trip `_backup_roles` (see PR)
    compose_file = str(config.repo_root / "compose.test.yaml")
    runs: list[tuple] = []
    monkeypatch.setattr(env_handlers, "resolve_compose_file_from_info", lambda *_: compose_file)
    monkeypatch.setattr(env_handlers, "load_managed_deploy_context", lambda *_a, **_k: ctx)
    monkeypatch.setattr(env_handlers, "resolve_env_with_compose_project", lambda _f, env, **_k: env)
    monkeypatch.setattr(env_handlers, "ensure_stack_matches_checkout", lambda *_a, **_k: (0, None))
    monkeypatch.setattr(env_handlers, "pre_up_build_is_redundant", lambda *_a, **_k: False)
    for step in ("_ensure_stack_volumes", "_ensure_local_stack_images_built", "materialize_configs"):
        monkeypatch.setattr(env_handlers, step, lambda *_a, **_k: 0)
    monkeypatch.setattr(env_handlers, "sync_local_proxy_for_compose_action", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        env_handlers,
        "_compose",
        lambda _f, *args, **_k: runs.append(args) or SimpleNamespace(returncode=0),
    )
    ns = argparse.Namespace(
        env_name="dev", env_command="compose", compose_argv=argv or [], dry_run=False, tag=None, yes=False
    )
    return (lambda: env_handlers.handle_env_command(ns, config)), runs


@needs_compose
def test_up_is_refused_before_compose_runs(tmp_path, monkeypatch, capsys) -> None:
    call, runs = _handler(tmp_path, monkeypatch, extra_secret=True, token=None)
    assert call() == 1
    assert runs == []  # `up` was never invoked
    assert "secret api_token: its source variable API_TOKEN is not defined" in capsys.readouterr().err


@needs_compose
@pytest.mark.parametrize("token", ["", "s3cret"])
def test_up_runs_when_the_source_is_defined_even_empty(tmp_path, monkeypatch, token) -> None:
    call, runs = _handler(tmp_path, monkeypatch, extra_secret=True, token=token)
    assert call() == 0
    assert [a[0] for a in runs] == ["up"]


@needs_compose
def test_slice_1_fixture_alone_passes_with_dks_own_defaults(tmp_path, monkeypatch, capsys) -> None:
    """The pgBackRest sources are defined by dk before `up`, so no exemption is needed."""
    call, runs = _handler(tmp_path, monkeypatch, extra_secret=False, token=None)
    assert call() == 0
    assert [a[0] for a in runs] == ["up"]
    assert "not defined" not in capsys.readouterr().err


@needs_compose
def test_other_compose_verbs_are_not_preflighted(tmp_path, monkeypatch) -> None:
    call, runs = _handler(tmp_path, monkeypatch, extra_secret=True, token=None, argv=["ps"])
    assert call() == 0
    assert [a[0] for a in runs] == ["ps"]
