"""#241: dk assumed a Django project in a few places (found setting up a Laravel app)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from catalpa_tooling import post_db_restore, stale_stack
from catalpa_tooling.pgbackrest_db import (
    _pg_restore_compose_inner_script,
    copy_archive_into_db,
    ensure_db_service_running,
    run_db_sh,
)
from catalpa_tooling.stack_backend import ComposeBackend


def _argvs(run_cmd: MagicMock) -> list[list[str]]:
    return [c.args[0] for c in run_cmd.call_args_list]


# --- 5: `dk --version` needs no project ------------------------------------------------------


def test_dk_version_works_outside_a_project(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "TOOLING_CONFIG"}
    result = subprocess.run(
        [sys.executable, "-c", "from catalpa_tooling.dk_cli import main; main()", "--version"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("dk ")
    assert "Traceback" not in result.stderr


# --- 1: the db service name comes from stack.services.db -----------------------------------------


def test_run_db_sh_and_copy_use_the_named_service() -> None:
    with patch("catalpa_tooling.pgbackrest_db.run_cmd") as run_cmd:
        run_cmd.return_value = SimpleNamespace(returncode=0)
        run_db_sh("c.yml", {}, "true", root=True, service="postgres")
        copy_archive_into_db("c.yml", {}, Path(__file__), "/tmp/x.dump", "postgres")
    argvs = _argvs(run_cmd)
    assert argvs[0][-4:] == ["postgres", "sh", "-c", "true"]
    assert any(a.startswith("postgres:/tmp/x.dump") for a in argvs[1])
    assert all("db" not in a for a in argvs[2][6:])  # the chmod exec


def test_the_default_service_is_still_db() -> None:
    with patch("catalpa_tooling.pgbackrest_db.run_cmd") as run_cmd:
        run_cmd.return_value = SimpleNamespace(returncode=0)
        run_db_sh("c.yml", {}, "true")
    assert _argvs(run_cmd)[0][-4:] == ["db", "sh", "-c", "true"]


def test_ensure_db_starts_the_named_service() -> None:
    config = MagicMock()
    config.has_stack = True
    config.stack_service.return_value = "postgres"
    responds = iter([False, True])
    with (
        patch("catalpa_tooling.pgbackrest_db.db_service_responds", side_effect=lambda *a: next(responds)) as r,
        patch("catalpa_tooling.pgbackrest_db.ensure_db_compose_volumes", return_value=0),
        patch("catalpa_tooling.pgbackrest_db.compose_dash_f_args", return_value=["-f", "c.yml"]),
        patch("catalpa_tooling.pgbackrest_db.run_cmd") as run_cmd,
    ):
        run_cmd.return_value = SimpleNamespace(returncode=0)
        assert ensure_db_service_running("c.yml", {}, config=config) == 0
    assert _argvs(run_cmd)[0][-4:] == ["up", "-d", "postgres", "--wait"]
    assert all(c.args[2] == "postgres" for c in r.call_args_list)


def test_compose_backend_runs_db_commands_in_the_configured_service() -> None:
    config = MagicMock()
    config.stack_service.return_value = "postgres"
    ctx = SimpleNamespace(compose_file="c.yml", env_add={}, config=config, env_name="dev")
    backend = ComposeBackend(ctx)
    with patch("catalpa_tooling.pgbackrest_db.run_cmd") as run_cmd:
        run_cmd.return_value = SimpleNamespace(returncode=0)
        backend.db_sh("true")
    assert "postgres" in _argvs(run_cmd)[0]
    config.stack_service.assert_called_with("db")


def test_post_restore_db_psql_hook_uses_the_configured_service(tmp_path: Path) -> None:
    (tmp_path / "x.sql").write_text("select 1;")
    config = MagicMock()
    config.stack_service.return_value = "postgres"
    config.repo_root = tmp_path
    config.ops.pgbackrest.restore_temp_prefix = "p-"
    entry = SimpleNamespace(file="x.sql", target="app")
    with patch("catalpa_tooling.post_db_restore.run_cmd") as run_cmd:
        run_cmd.return_value = SimpleNamespace(returncode=0)
        rc, path = post_db_restore._resolve_db_psql_container_path(
            config, entry, compose_file="c.yml", env_add={}, hook_label="post_db_restore"
        )
    assert rc == 0 and path
    cp, chmod = _argvs(run_cmd)
    assert cp[-1].startswith("postgres:")
    assert "postgres" in chmod and "db" not in chmod[5:]


# --- 2: only services that build get the build label ---------------------------------------------


def test_label_override_skips_a_role_that_only_pulls_an_image(monkeypatch: pytest.MonkeyPatch) -> None:
    config = MagicMock()
    config.stack_service.side_effect = lambda role: role
    resolved = {
        "services": {
            "web": {"image": "reg/web:t", "build": {"context": "."}},
            "proxy": {"image": "reg/proxy:t", "build": {"context": "."}},
            "db": {"image": "postgres:16"},
        }
    }
    monkeypatch.setattr(stale_stack, "_compose_config", lambda *_a, **_k: resolved)
    targets = stale_stack.label_target_services(config, "compose.yml", {})
    assert set(targets) == {"web", "proxy"}
    text = stale_stack.label_override_yaml(config, targets)
    assert "  db:" not in text


# --- 3: ignored pg_restore errors are not a failed restore ---------------------------------------

_IGNORED = "pg_restore: warning: errors ignored on restore: 2"


def _run_script(tmp_path: Path, script: str, *, restore_rc: int, message: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stubs = {
        "pg_restore": f"#!/bin/sh\n{'echo ' + repr(message) + ' >&2' if message else ':'}\nexit {restore_rc}\n",
        "psql": "#!/bin/sh\ncat >/dev/null\nexit 0\n",
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "POSTGRES_PASSWORD": "x"}
    return subprocess.run(
        ["sh", "-c", script], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )


def _script(kind: str) -> str:
    opts = {
        "plain": dict(promote_app_superuser=False, postgis=False, restore_as_super=False),
        "reassign": dict(promote_app_superuser=False, postgis=True, restore_as_super=False),
        "promote": dict(promote_app_superuser=True, postgis=False, restore_as_super=True),
    }[kind]
    return _pg_restore_compose_inner_script("app", ["--no-acl"], container_path="/tmp/d.dump", **opts)


@pytest.mark.parametrize("kind", ["plain", "reassign", "promote"])
def test_ignored_errors_count_as_a_finished_restore(tmp_path: Path, kind: str) -> None:
    result = _run_script(tmp_path, _script(kind), restore_rc=1, message=_IGNORED)
    assert result.returncode == 0, result.stderr
    assert _IGNORED in result.stderr  # still shown
    assert "ignored some errors" in result.stderr


@pytest.mark.parametrize("kind", ["plain", "reassign", "promote"])
def test_other_pg_restore_failures_still_fail(tmp_path: Path, kind: str) -> None:
    assert _run_script(tmp_path, _script(kind), restore_rc=1, message="pg_restore: error: connection failed").returncode == 1
    assert _run_script(tmp_path, _script(kind), restore_rc=2, message=_IGNORED).returncode == 2
    assert _run_script(tmp_path, _script(kind), restore_rc=0, message="").returncode == 0
