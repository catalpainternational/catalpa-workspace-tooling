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


# --- The `tests` entry point itself (#327): a real backend-only project has no `ops:` either ---


def _backend_only_with_dev_env(root: Path) -> ProjectConfig:
    config = _load(root, frontend=False)
    (root / "docker" / "envs" / "dev").mkdir(parents=True)
    (root / "docker" / "images.yaml").write_text("image_registry: ghcr.io/x/bo\n", encoding="utf-8")
    (root / "compose.yml").write_text("services: {}\n", encoding="utf-8")
    (root / "docker" / "envs" / "dev" / "info.yaml").write_text(
        "compose_file: compose.yml\ncredentials_decrypt_optional: true\nenv: {postgres_password: dev}\n",
        encoding="utf-8",
    )
    return config


def _run_tests_cli(monkeypatch: pytest.MonkeyPatch, root: Path, *argv: str) -> int:
    from catalpa_tooling import test_cli

    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.argv", ["tests", *argv])
    with pytest.raises(SystemExit) as exc:
        test_cli._test_main()
    return exc.value.code


def test_tests_ci_through_the_entry_point_needs_no_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], no_host_effects
) -> None:
    _backend_only_with_dev_env(tmp_path)
    # The deploy context and the lean stack start run for real (that is where `ops` is read); only
    # the steps that need a live Postgres are faked.
    with (
        patch("catalpa_tooling.smoke_cli._wait_for_db", return_value=True),
        patch("catalpa_tooling.smoke_cli._fresh_db_smoke", return_value=0),
        patch("catalpa_tooling.smoke_cli._run_compose_manage", return_value=0),
    ):
        rc = _run_tests_cli(monkeypatch, tmp_path, "ci")
    err = capsys.readouterr().err
    assert rc == 0, err
    assert "no `ops:` section" not in err
    assert err.splitlines().count(SKIP_LINE.replace("smoke:", "ci:", 1)) == 1  # `tests ci` logs as `ci:`
    assert any(c[:2] == ["docker", "compose"] and "up" in c for c in no_host_effects)  # stack start, faked


@pytest.mark.parametrize("mode", ["guest", "functional"])
def test_tests_guest_and_functional_through_the_entry_point_get_past_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """They need `paths.frontend` (the strict error), not `ops:`: that is the error a
    backend-only project should see."""
    _backend_only_with_dev_env(tmp_path)
    with (
        patch("catalpa_tooling.smoke_cli._wait_for_web_service", return_value=True),
        patch("catalpa_tooling.smoke_cli._wait_for_frontend_url", return_value=True),
        pytest.raises(ProjectConfigError, match=r"`paths\.frontend`"),
    ):
        _run_tests_cli(monkeypatch, tmp_path, mode, "--no-up")


@pytest.mark.parametrize("command", ["backend", "workspace"])
def test_other_tests_commands_do_not_get_ops_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from catalpa_tooling import test_cli
    from catalpa_tooling.config import ops_or_default

    config = _backend_only_with_dev_env(tmp_path)
    seen: list[bool] = []

    def spy(*_a, **_k):
        try:
            ops_or_default(config)
            seen.append(True)
        except ProjectConfigError:
            seen.append(False)
        return 0

    monkeypatch.setattr(test_cli, "_run_pytest", spy)
    monkeypatch.setattr(test_cli, "_run_workspace_tests", spy)
    assert _run_tests_cli(monkeypatch, tmp_path, command) == 0
    assert seen == [False]
