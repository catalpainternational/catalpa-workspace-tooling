"""#149 slice 7: dk's own ``db`` commands read the superuser password from
``/run/secrets/postgres_password`` or, failing that, ``$POSTGRES_PASSWORD`` (never both needed)."""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from catalpa_tooling.db_password import PG_PASSWORD_FILE, PGPASSWORD_EXPORT
from catalpa_tooling.pgbackrest_db import (
    _pg_dump_inner_script,
    _pg_restore_compose_inner_script,
    drop_create_app_database_script,
)

FILE_PW = "file-secret"
ENV_PW = "env-secret"
NO_PW_MESSAGE = "no database password"


@pytest.fixture
def box(tmp_path):
    """A fake container: a ``bin`` with psql/pg_dump/pg_restore/dropdb/createdb that print the
    ``PGPASSWORD`` they were given, and a secret file path to point the snippet at."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("psql", "pg_dump", "pg_restore", "dropdb", "createdb"):
        f = bin_dir / tool
        f.write_text(f'#!/bin/sh\ncat >/dev/null 2>&1 </dev/null\necho "{tool}:PGPASSWORD=[$PGPASSWORD]"\n')
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return tmp_path


def _run(script: str, box, *, file: str | None, env: dict[str, str] | None = None):
    secret = box / "postgres_password"
    secret.unlink(missing_ok=True)
    if file is not None:
        secret.write_text(file)
    # A secret that does not exist at the real path: point the snippet at the test's.
    script = script.replace(PG_PASSWORD_FILE, str(secret))
    full_env = {"PATH": f"{box / 'bin'}:{os.environ['PATH']}", "HOME": str(box)}
    full_env.update(env or {})
    return subprocess.run(
        ["sh", "-c", script], env=full_env, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False
    )


def _pw(proc) -> str:
    return re.search(r"PGPASSWORD=\[(.*)\]\n", proc.stdout, re.DOTALL).group(1)


def _probe(box, **kw):
    return _run(PGPASSWORD_EXPORT + "psql", box, **kw)


def test_file_only(box) -> None:
    assert _pw(_probe(box, file=FILE_PW)) == FILE_PW


def test_env_only(box) -> None:
    assert _pw(_probe(box, file=None, env={"POSTGRES_PASSWORD": ENV_PW})) == ENV_PW


def test_both_file_wins(box) -> None:
    assert _pw(_probe(box, file=FILE_PW, env={"POSTGRES_PASSWORD": ENV_PW})) == FILE_PW


def test_empty_file_falls_back_to_env(box) -> None:
    assert _pw(_probe(box, file="", env={"POSTGRES_PASSWORD": ENV_PW})) == ENV_PW


def test_neither_fails_with_a_message_and_runs_nothing(box) -> None:
    r = _probe(box, file=None)
    assert r.returncode == 1 and NO_PW_MESSAGE in r.stderr and "psql:" not in r.stdout
    r = _probe(box, file="", env={"POSTGRES_PASSWORD": ""})
    assert r.returncode == 1 and NO_PW_MESSAGE in r.stderr


def test_neither_is_fine_under_trust_auth(box) -> None:
    r = _probe(box, file=None, env={"POSTGRES_HOST_AUTH_METHOD": "trust"})
    assert r.returncode == 0 and _pw(r) == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pw\n", "pw"),  # one trailing newline stripped
        ("pw\n\n", "pw\n"),  # only one
        ("pw ", "pw "),  # other whitespace is part of the password
        ("a b\"c'd$e`f\\g", "a b\"c'd$e`f\\g"),  # no expansion, no quoting trouble
        ("-n\n", "-n"),
        ("*", "*"),
    ],
)
def test_file_value_is_taken_literally(box, raw, expected) -> None:
    assert _pw(_probe(box, file=raw)) == expected


def test_runs_under_set_eu_and_dash(box) -> None:
    r = _run("set -eu\n" + PGPASSWORD_EXPORT + "psql", box, file=FILE_PW)
    assert _pw(r) == FILE_PW
    r = _run("set -eu\n" + PGPASSWORD_EXPORT + "psql", box, file=None, env={"POSTGRES_PASSWORD": ENV_PW})
    assert _pw(r) == ENV_PW


def test_the_secret_is_not_printed_or_on_a_command_line(box) -> None:
    assert FILE_PW not in PGPASSWORD_EXPORT
    r = _run(PGPASSWORD_EXPORT + "true", box, file=FILE_PW)
    assert FILE_PW not in r.stdout + r.stderr


# --- every call site ----------------------------------------------------------------------------

_APP_ENV = {"DJANGO_DB": "app_db", "DJANGO_DB_USER": "app_user"}


def _each_script():
    yield "pg_dump", _pg_dump_inner_script(None), "pg_dump"
    yield "pg_dump-extra", _pg_dump_inner_script(["--no-owner"], "other"), "pg_dump"
    yield "drop_create", drop_create_app_database_script(postgis=False), "dropdb"
    yield "drop_create_metabase", drop_create_app_database_script(postgis=True, target="metabase"), "dropdb"
    for label, kw in (
        ("plain", {"promote_app_superuser": False}),
        ("reassign", {"promote_app_superuser": False}),
        ("promote", {"promote_app_superuser": True}),
    ):
        yield (
            f"restore-{label}",
            _pg_restore_compose_inner_script("app", (), container_path="/tmp/x.dump", **kw),
            "pg_restore",
        )


@pytest.mark.parametrize(("name", "script", "tool"), list(_each_script()), ids=lambda v: v if isinstance(v, str) else "")
def test_call_site_has_no_bare_variable_export(name, script, tool) -> None:
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' not in script
    assert PGPASSWORD_EXPORT in script


@pytest.mark.parametrize(("name", "script", "tool"), list(_each_script()), ids=lambda v: v if isinstance(v, str) else "")
def test_call_site_file_env_both_neither(box, name, script, tool) -> None:
    env = dict(_APP_ENV)
    only_file = _run(script, box, file=FILE_PW, env=env)
    assert f"{tool}:PGPASSWORD=[{FILE_PW}]" in only_file.stdout, only_file.stderr
    only_env = _run(script, box, file=None, env={**env, "POSTGRES_PASSWORD": ENV_PW})
    assert f"{tool}:PGPASSWORD=[{ENV_PW}]" in only_env.stdout, only_env.stderr
    both = _run(script, box, file=FILE_PW, env={**env, "POSTGRES_PASSWORD": ENV_PW})
    assert f"{tool}:PGPASSWORD=[{FILE_PW}]" in both.stdout and ENV_PW not in both.stdout
    neither = _run(script, box, file=None, env=env)
    assert neither.returncode == 1 and NO_PW_MESSAGE in neither.stderr
    assert "PGPASSWORD=[" not in neither.stdout


def test_post_db_restore_db_psql_hook(box, minimal_project) -> None:
    from dataclasses import replace

    from catalpa_tooling.config import DbPsqlRestoreEntry, PostDbRestoreOpsConfig
    from catalpa_tooling.post_db_restore import run_db_psql_hooks

    hooks = PostDbRestoreOpsConfig(
        envs=None, db_psql=(DbPsqlRestoreEntry(target="app", file="/sql/fix.sql"),), manage_commands=()
    )
    cfg = replace(minimal_project, ops_optional=replace(minimal_project.ops, post_db_restore=hooks))
    seen: list[list[str]] = []

    def fake_run(argv, **kw):
        seen.append(list(argv))
        return MagicMock(returncode=0)

    with patch("catalpa_tooling.post_db_restore.run_cmd", side_effect=fake_run):
        assert run_db_psql_hooks(cfg, hooks.db_psql, compose_file="compose.yml", env_add={}, hook_label="t") == 0
    argv = seen[-1]
    assert argv[-3:-1] == ["sh", "-c"]
    inner = argv[-1]
    assert PGPASSWORD_EXPORT in inner
    assert f"psql:PGPASSWORD=[{FILE_PW}]" in _run(inner, box, file=FILE_PW, env=_APP_ENV).stdout
    assert f"psql:PGPASSWORD=[{ENV_PW}]" in _run(
        inner, box, file=None, env={**_APP_ENV, "POSTGRES_PASSWORD": ENV_PW}
    ).stdout
    assert _run(inner, box, file=None, env=_APP_ENV).returncode == 1


def test_fcos_db_psql_hook(box, minimal_project) -> None:
    """The quadlet ``db_psql`` hook: ``podman exec db sh -c <script>`` over ssh."""
    from dataclasses import replace

    from catalpa_tooling.config import DbPsqlRestoreEntry
    from catalpa_tooling.fcos import dbdump

    hooks = replace(
        minimal_project.ops.post_db_restore,
        envs=None,
        db_psql=(DbPsqlRestoreEntry(target="app", file="/sql/fix.sql"),),
        manage_commands=(),
    )
    calls: list[str] = []
    b = MagicMock()
    b.config = minimal_project
    b.info = {}
    b.env_name = "staging"
    b._ssh = lambda cmd, tty=False: calls.append(cmd) or 0
    assert dbdump._run_hooks(b, hooks, "t", lambda argv, path: 0) == 0
    inner = shlex.split(calls[-1])[-1]  # podman exec <db> sh -c <script>
    assert PGPASSWORD_EXPORT in inner
    assert f"psql:PGPASSWORD=[{FILE_PW}]" in _run(inner, box, file=FILE_PW, env=_APP_ENV).stdout
    assert f"psql:PGPASSWORD=[{ENV_PW}]" in _run(
        inner, box, file=None, env={**_APP_ENV, "POSTGRES_PASSWORD": ENV_PW}
    ).stdout
