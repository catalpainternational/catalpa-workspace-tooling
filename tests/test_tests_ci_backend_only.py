"""#327: `dk tests ci` on a project with no `paths.frontend`.

The gate skips the frontend type-check/build with one stderr line and its exit code comes from
the steps that ran. `tests guest` / `tests functional` drive Playwright and keep the strict error.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from catalpa_tooling.config import ProjectConfig, ProjectConfigError, load_project_config
from catalpa_tooling.managed_deploy_env import ManagedDeployContext
from catalpa_tooling.smoke_cli import run_smoke

from tests.test_backend_only_project import TOOLING

SKIP_LINE = "smoke: frontend type-check/build skipped: `paths.frontend` is not set in tooling.yaml"


@pytest.fixture(autouse=True)
def no_host_effects(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Nothing in this module may touch the host: no socket connect (the shared local proxy's
    admin API at 127.0.0.1:2019 included), no `doctl`/`ssh`, no detached or exec'd container,
    no Popen. `subprocess.run` is a recorder that answers success."""
    import socket
    import subprocess

    ran: list[list[str]] = []

    def fake_run(cmd, *_a, **_k):
        argv = [str(c) for c in cmd] if not isinstance(cmd, str) else [cmd]
        ran.append(argv)
        verb = argv[1] if argv[0] == "docker" and len(argv) > 1 else ""
        detached_run = verb == "run" and bool({"-d", "--detach"} & set(argv))
        if argv[0] in {"doctl", "ssh"} or detached_run or verb in {"exec", "start", "restart", "create"}:
            pytest.fail(f"host command attempted in a test: {argv}")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def no_connect(*args, **_k):
        pytest.fail(f"network connect attempted in a test: {args!r}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **_k: pytest.fail(f"Popen: {a!r}"))
    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket, "create_connection", no_connect)
    return ran


def _load(tmp_path: Path, *, frontend: bool) -> ProjectConfig:
    text = TOOLING.replace("  backend: backend\n", "  backend: backend\n  frontend: web\n") if frontend else TOOLING
    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(text, encoding="utf-8")
    return load_project_config(tmp_path)


def _resolved(config: ProjectConfig):
    ctx = ManagedDeployContext(
        env_name="dev",
        compose_file="compose.yml",
        env_add={},
        docker_host="",
        dc_backup_docker_host="",
        site_origin="http://localhost:8000",
        site_origins=("http://localhost:8000",),
        use_prepulled_registry=False,
        image_registry="",
        info_tag=None,
        config=config,
        storage_volumes={},
        info={},
    )
    return ("compose.yml", {}, "http://localhost:8000", ctx, {})


def _gate_steps_green(config: ProjectConfig):
    """Fake every gate step before the frontend build as green."""
    return (
        patch("catalpa_tooling.smoke_cli._resolve_deploy_context", return_value=_resolved(config)),
        patch("catalpa_tooling.smoke_cli._wait_for_db", return_value=True),
        patch("catalpa_tooling.smoke_cli._fresh_db_smoke", return_value=0),
        patch("catalpa_tooling.smoke_cli._run_compose_manage", return_value=0),
    )


def test_ci_gate_skips_the_frontend_build_without_paths_frontend(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _load(tmp_path, frontend=False)
    a, b, c, d = _gate_steps_green(config)
    with a, b, c, d, patch("catalpa_tooling.smoke_cli._run_frontend_build") as build:
        rc = run_smoke(config, no_up=True)
    err = capsys.readouterr().err
    assert rc == 0, err
    build.assert_not_called()
    assert err.splitlines().count(SKIP_LINE) == 1
    assert err.rstrip().splitlines()[-1] == "smoke: CI gate OK"


def test_ci_gate_exit_code_still_comes_from_the_steps_that_ran(tmp_path: Path) -> None:
    config = _load(tmp_path, frontend=False)
    with (
        patch("catalpa_tooling.smoke_cli._resolve_deploy_context", return_value=_resolved(config)),
        patch("catalpa_tooling.smoke_cli._wait_for_db", return_value=True),
        patch("catalpa_tooling.smoke_cli._fresh_db_smoke", return_value=0),
        patch("catalpa_tooling.smoke_cli._run_compose_manage", return_value=1),
        patch("catalpa_tooling.smoke_cli._run_frontend_build") as build,
    ):
        assert run_smoke(config, no_up=True) == 1
    build.assert_not_called()


def test_ci_gate_with_paths_frontend_still_runs_the_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _load(tmp_path, frontend=True)
    a, b, c, d = _gate_steps_green(config)
    with a, b, c, d, patch("catalpa_tooling.smoke_cli._run_frontend_build", return_value=0) as build:
        assert run_smoke(config, no_up=True) == 0
    build.assert_called_once()
    assert SKIP_LINE not in capsys.readouterr().err

    a, b, c, d = _gate_steps_green(config)
    with a, b, c, d, patch("catalpa_tooling.smoke_cli._run_frontend_build", return_value=1):
        assert run_smoke(config, no_up=True) == 1


@pytest.mark.parametrize("mode", ["guest", "functional"])
def test_guest_and_functional_keep_the_strict_error(tmp_path: Path, mode: str) -> None:
    config = _load(tmp_path, frontend=False)
    with (
        patch("catalpa_tooling.smoke_cli._resolve_deploy_context", return_value=_resolved(config)),
        patch("catalpa_tooling.smoke_cli._wait_for_web_service", return_value=True),
        patch("catalpa_tooling.smoke_cli._wait_for_frontend_url", return_value=True),
        pytest.raises(ProjectConfigError, match=r"`paths\.frontend`"),
    ):
        run_smoke(config, no_up=True, **{mode: True})
