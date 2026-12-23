"""#327: a backend-only project (no ``paths.frontend``, ``stack.healthcheck`` or ``ops:``).

Each of those keys belongs to the commands that use it. The local compose path
(``dk dev compose config|up``) needs none of them; the commands that do need one fail
naming it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from catalpa_tooling.config import ProjectConfig, ProjectConfigError, load_project_config

TOOLING = """\
project:
  name: bo
  root_marker: pyproject.toml
paths:
  backend: backend
  scripts: scripts
  env_local: .env.local
  email_backend_dir: email_out
  fetch_db_dump: docker/dumps/bo.custom
  deploy:
    envs_dir: docker/envs
    images_config: docker/images.yaml
    default_compose: compose.yml
    dev_compose: compose.yml
    credentials_optional_envs: [dev]
stack:
  compose_project_default: bo
  images:
    components: {web: bo-django, proxy: bo-caddy, db: bo-postgres}
"""


@pytest.fixture
def local_defaults():
    """What `dk <env> compose ...` enters: a missing `ops:` falls back to its defaults."""
    from catalpa_tooling.config import local_ops_defaults

    with local_ops_defaults():
        yield


@pytest.fixture(autouse=True)
def no_host_effects(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Nothing in this module may touch the host (#327).

    `dk dev` on a developer machine talks to the shared local proxy's admin API
    (127.0.0.1:2019) and to Docker. A run that reached them once registered a stray route on a
    real proxy, and on CI it failed because no proxy was there. So: the proxy sync is replaced,
    every socket connect fails the test, and `subprocess.run` is a recorder that answers success
    and fails the test on anything that would start a long-lived container or leave the machine
    (`docker run -d|exec|start|restart|create`, `doctl`, `ssh`; a one-shot `docker run --rm` is
    only recorded). Returns the recorded argv lists.
    """
    import socket
    import subprocess

    from catalpa_tooling import env_handlers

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
    monkeypatch.setattr(
        env_handlers, "sync_local_proxy_for_compose_action", lambda *_a, **_k: 0
    )
    return ran


@pytest.fixture
def backend_only(tmp_path: Path) -> ProjectConfig:
    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(TOOLING, encoding="utf-8")
    return load_project_config(tmp_path)


def test_loads_without_frontend_healthcheck_or_ops(backend_only: ProjectConfig) -> None:
    assert backend_only.paths.frontend == ()
    assert backend_only.has_frontend is False
    assert backend_only.stack.healthcheck is None
    assert backend_only.has_ops is False
    assert backend_only.frontend_dirs == ()


def test_frontend_primary_names_the_key_instead_of_index_error(backend_only: ProjectConfig) -> None:
    with pytest.raises(ProjectConfigError, match=r"`paths\.frontend`"):
        _ = backend_only.frontend_dir
    with pytest.raises(ProjectConfigError, match=r"`paths\.frontend`"):
        _ = backend_only.paths.frontend_primary


def test_smoke_build_gate_names_paths_frontend(backend_only: ProjectConfig) -> None:
    from catalpa_tooling import smoke_cli

    with pytest.raises(ProjectConfigError, match=r"paths\.frontend"):
        smoke_cli._run_frontend_build(backend_only)


def test_scripts_env_omits_frontend_dir(backend_only: ProjectConfig) -> None:
    from catalpa_tooling.script_runner import script_process_env

    assert "CATALPA_FRONTEND_DIR" not in script_process_env(backend_only)


def test_compliance_without_frontend_infers_nothing(backend_only: ProjectConfig) -> None:
    from catalpa_tooling.config import resolve_compliance_config

    assert resolve_compliance_config(backend_only) is None


def test_compliance_block_without_frontend_loads(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        TOOLING + "compliance:\n  project_license: MIT\n", encoding="utf-8"
    )
    config = load_project_config(tmp_path)
    assert config.compliance is not None
    assert config.compliance.license_files == ()


def test_healthcheck_wait_names_the_key(backend_only: ProjectConfig) -> None:
    from catalpa_tooling.compose import _is_web_service_healthy

    with pytest.raises(ProjectConfigError, match=r"`stack\.healthcheck`.*dk tests guest"):
        _is_web_service_healthy("compose.yml", backend_only)


def test_a_declared_healthcheck_is_still_parsed(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        TOOLING + "  healthcheck:\n    url: http://127.0.0.1:8000/h/\n", encoding="utf-8"
    )
    hc = load_project_config(tmp_path).stack.healthcheck
    assert hc is not None and hc.url == "http://127.0.0.1:8000/h/" and hc.service == "django"


def test_backup_logging_env_does_not_need_ops(
    local_defaults, backend_only: ProjectConfig) -> None:
    from catalpa_tooling.backup_logging_env import merge_backup_logging_env

    merged = merge_backup_logging_env(backend_only, None)
    assert merged["PGBR_RESTORE_LOG_LEVEL_CONSOLE"]


def test_volume_names_use_ops_defaults(
    local_defaults, backend_only: ProjectConfig) -> None:
    from catalpa_tooling import stack_volumes as sv

    env = {"COMPOSE_PROJECT_NAME": "bo_dev"}
    assert sv.postgres_data_volume_name(env, config=backend_only) == "bo_dev_postgres_data"
    assert sv.django_media_volume_name(env, config=backend_only) == "bo_dev_django_media"
    keys = [k for _, k in sv._db_volumes_with_compose_keys(env, config=backend_only)]
    assert keys[0] == "postgres_data"
    assert sv.stack_volume_docker_name(env, "django_media", config=backend_only) == "bo_dev_django_media"


def test_host_ops_commands_still_need_ops(backend_only: ProjectConfig) -> None:
    with pytest.raises(ProjectConfigError, match=r"`ops:` section.*dk transfer"):
        _ = backend_only.ops


# --- Each command that needs a missing key fails, naming the key and itself (no traceback) ---


def _as_cwd(monkeypatch: pytest.MonkeyPatch, config: ProjectConfig) -> None:
    monkeypatch.chdir(config.repo_root)


def test_native_frontend_fails_naming_the_key(
    backend_only: ProjectConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling import native_cli
    from catalpa_tooling.cli_interrupt import run_cli

    _as_cwd(monkeypatch, backend_only)
    with pytest.raises(SystemExit) as exc:
        run_cli(native_cli._run_frontend_dev, label="native")
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "paths.frontend" in err and "dk native frontend" in err and "Traceback" not in err


def test_tests_frontend_fails_naming_the_key(
    backend_only: ProjectConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling import test_cli
    from catalpa_tooling.cli_interrupt import run_cli

    _as_cwd(monkeypatch, backend_only)
    with pytest.raises(SystemExit) as exc:
        run_cli(lambda: test_cli._run_vitest([]), label="tests")
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "paths.frontend" in err and "dk tests frontend" in err


def test_tests_smoke_fails_naming_the_key(backend_only: ProjectConfig) -> None:
    from catalpa_tooling import smoke_cli

    with pytest.raises(ProjectConfigError, match=r"paths\.frontend.*dk tests guest"):
        smoke_cli._run_pytest_smoke(backend_only, fe_url="http://x", extra_pytest=[])
    with pytest.raises(ProjectConfigError, match=r"paths\.frontend.*dk tests guest"):
        smoke_cli._run_frontend_build(backend_only)


def test_compliance_javascript_scan_fails_naming_the_key(tmp_path: Path) -> None:
    from catalpa_tooling.compliance.javascript_scan import scan_javascript

    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        TOOLING + "compliance:\n  project_license: MIT\n  javascript: {}\n", encoding="utf-8"
    )
    config = load_project_config(tmp_path)
    assert config.compliance is not None and config.compliance.javascript is not None
    with pytest.raises(ProjectConfigError, match=r"paths\.frontend.*dk tests compliance"):
        scan_javascript(config, config.compliance.javascript)


def test_compliance_without_config_or_frontend_exits_1_naming_the_key(
    backend_only: ProjectConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling.compliance_cli import run_compliance

    assert run_compliance(backend_only) == 1
    assert "paths.frontend" in capsys.readouterr().err


# --- A config that sets everything behaves exactly as before ---


def test_fully_configured_project_is_unchanged(tmp_path: Path) -> None:
    from catalpa_tooling.backup_logging_env import merge_backup_logging_env
    from catalpa_tooling.config import ops_or_default
    from catalpa_tooling.script_runner import script_process_env
    from catalpa_tooling import stack_volumes as sv

    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        TOOLING.replace("  backend: backend\n", "  backend: backend\n  frontend: [web, other]\n")
        + "  healthcheck:\n    service: api\n    url: http://127.0.0.1:9/h/\n"
        + "ops:\n  restic:\n    data_volume: media_vol\n  pgbackrest:\n    data_volume: pg_vol\n",
        encoding="utf-8",
    )
    config = load_project_config(tmp_path)
    assert config.paths.frontend == ("web", "other")
    assert config.paths.frontend_primary == "web"
    assert config.frontend_dir == tmp_path.resolve() / "web"
    assert config.frontend_dirs == (tmp_path.resolve() / "web", tmp_path.resolve() / "other")
    hc = config.stack.healthcheck
    assert (hc.service, hc.url) == ("api", "http://127.0.0.1:9/h/")
    assert config.has_ops and ops_or_default(config) is config.ops
    assert script_process_env(config)["CATALPA_FRONTEND_DIR"] == "web"
    env = {"COMPOSE_PROJECT_NAME": "p"}
    assert sv.postgres_data_volume_name(env, config=config) == "p_pg_vol"
    assert sv.django_media_volume_name(env, config=config) == "p_media_vol"
    assert merge_backup_logging_env(config, None)["PGBR_RESTORE_LOG_LEVEL_CONSOLE"]


# --- Readers the first round left uncovered ---


def test_compliance_javascript_cwd_comes_from_the_first_frontend_or_stays_unset(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    block = "compliance:\n  project_license: MIT\n  javascript: {}\n"
    (tmp_path / "tooling.yaml").write_text(TOOLING + block, encoding="utf-8")
    js = load_project_config(tmp_path).compliance.javascript
    assert js is not None and js.cwd is None

    (tmp_path / "tooling.yaml").write_text(
        TOOLING.replace("  backend: backend\n", "  backend: backend\n  frontend: web\n") + block,
        encoding="utf-8",
    )
    js = load_project_config(tmp_path).compliance.javascript
    assert js is not None and js.cwd == "web"


def test_compliance_metadata_check_runs_without_a_frontend(tmp_path: Path) -> None:
    from catalpa_tooling.compliance.metadata import check_metadata

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "bo"\nlicense = "GPL-3.0"\n', encoding="utf-8"
    )
    (tmp_path / "tooling.yaml").write_text(
        TOOLING + "compliance:\n  project_license: MIT\n", encoding="utf-8"
    )
    config = load_project_config(tmp_path)
    assert config.compliance is not None
    codes = [v.code for v in check_metadata(config, config.compliance)]
    assert "missing_license_file" not in codes  # no frontend LICENSE is demanded


def test_media_storage_data_volume_key_defaults(
    local_defaults, backend_only: ProjectConfig) -> None:
    from catalpa_tooling.media_storage import _data_volume_key

    assert _data_volume_key(backend_only) == "django_media"


def test_ensure_db_volumes_and_postgres_data_volume_need_no_ops(
    local_defaults, backend_only: ProjectConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling import stack_volumes as sv

    created: list[str] = []
    monkeypatch.setattr(sv, "_ensure_volume", lambda name, *_a, **_k: created.append(name))
    env = {"COMPOSE_PROJECT_NAME": "bo_dev"}
    assert sv.ensure_db_compose_volumes(env, config=backend_only) == 0
    assert "bo_dev_postgres_data" in created
    created.clear()
    assert sv.ensure_postgres_data_volume(env, config=backend_only) == 0
    assert created == ["bo_dev_postgres_data"]


def test_pgbackrest_volume_config_readers_on_the_up_path_need_no_ops(
    local_defaults, backend_only: ProjectConfig,
) -> None:
    from catalpa_tooling.pgbackrest_volume_config import (
        materialize_configs,
        postgres_image_from_env,
        postgres_pg1_path,
    )

    (backend_only.repo_root / "docker").mkdir(exist_ok=True)
    (backend_only.repo_root / "docker" / "images.yaml").write_text(
        "image_registry: ghcr.io/x/bo\n", encoding="utf-8"
    )
    assert postgres_image_from_env({}, config=backend_only) == "ghcr.io/x/bo/bo-postgres:latest"
    assert postgres_pg1_path({}, config=backend_only).startswith("/var/lib/postgresql/")
    assert materialize_configs({"COMPOSE_PROJECT_NAME": "p"}, dry_run=True, postgres_image="i", config=backend_only) == 0


def test_outside_compose_a_missing_ops_still_raises(
    backend_only: ProjectConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backup, restore, transfer and the `tests ci` gate share these helpers; they must not
    start proceeding with defaults when `ops:` is absent."""
    from catalpa_tooling import stack_volumes as sv
    from catalpa_tooling.backup_logging_env import merge_backup_logging_env
    from catalpa_tooling.media_storage import _data_volume_key
    from catalpa_tooling.pgbackrest_volume_config import (
        _require_pgbackrest_ops,
        materialize_configs,
        postgres_image_from_env,
        postgres_pg1_path,
    )
    from catalpa_tooling.restic_files import restic_backup_mount_path, restic_backup_targets

    monkeypatch.setattr(sv, "_ensure_volume", lambda *_a, **_k: pytest.fail("created a volume"))
    env = {"COMPOSE_PROJECT_NAME": "p"}
    calls = {
        "merge_backup_logging_env": lambda: merge_backup_logging_env(backend_only, None),
        "postgres_data_volume_name": lambda: sv.postgres_data_volume_name(env, config=backend_only),
        "django_media_volume_name": lambda: sv.django_media_volume_name(env, config=backend_only),
        "ensure_db_compose_volumes": lambda: sv.ensure_db_compose_volumes(env, config=backend_only),
        "ensure_postgres_data_volume": lambda: sv.ensure_postgres_data_volume(env, config=backend_only),
        "media_storage._data_volume_key": lambda: _data_volume_key(backend_only),
        "restic_backup_mount_path": lambda: restic_backup_mount_path(config=backend_only),
        "restic_backup_targets": lambda: restic_backup_targets("p", config=backend_only),
        "postgres_pg1_path": lambda: postgres_pg1_path({}, config=backend_only),
        "postgres_image_from_env": lambda: postgres_image_from_env({}, config=backend_only),
        "_require_pgbackrest_ops": lambda: _require_pgbackrest_ops(backend_only),
        # db configure, db init, stanza-create, restore, `tests ci`'s gate all end here:
        "materialize_configs": lambda: materialize_configs(
            env, dry_run=True, postgres_image="img", config=backend_only
        ),
    }
    for name, call in calls.items():
        with pytest.raises(ProjectConfigError, match=r"`ops:` section"):
            call()
        _ = name


def test_the_fallback_is_scoped_to_the_compose_command(backend_only: ProjectConfig) -> None:
    from catalpa_tooling.config import local_ops_defaults, ops_or_default

    with pytest.raises(ProjectConfigError):
        ops_or_default(backend_only)
    with local_ops_defaults():
        assert ops_or_default(backend_only).restic.data_volume == "django_media"
    with pytest.raises(ProjectConfigError):
        ops_or_default(backend_only)


def test_dispatch_defaults_cover_local_stack_commands_and_no_host_op(
    backend_only: ProjectConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins #327: a bare `dk <env>` (env_command None) and the local-stack commands get the
    defaults; backup, restore, transfer-style, systemd and zabbix commands keep raising."""
    import argparse

    from catalpa_tooling import env_handlers
    from catalpa_tooling.config import ops_or_default

    seen: dict[object, bool] = {}

    def spy(ns, config):
        try:
            ops_or_default(config)
            seen[ns.env_command] = True
        except ProjectConfigError:
            seen[ns.env_command] = False
        return 0

    monkeypatch.setattr(env_handlers, "_handle_env_command", spy)
    commands = [
        None, "compose", "manage", "ensure_volumes", "trust-caddy-cert",
        "storage", "docker", "restore", "db", "bkp_db", "files", "bkp_files", "zabbix", "dc-backup", "host", "wipe", "pull_media",
    ]
    for command in commands:
        env_handlers.handle_env_command(argparse.Namespace(env_command=command), backend_only)
    assert {c for c, ok in seen.items() if ok} == {
        None, "compose", "manage", "ensure_volumes", "trust-caddy-cert",
    }
    assert {c for c, ok in seen.items() if not ok} == {
        "storage", "docker", "restore", "db", "bkp_db", "files", "bkp_files", "zabbix", "dc-backup", "host", "wipe", "pull_media",
    }


# --- CLI level: `dk dev compose config` on a backend-only project (the issue's three errors) ---


def test_dev_compose_config_through_the_env_handler(
    backend_only: ProjectConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from catalpa_tooling import env_handlers

    root = backend_only.repo_root
    (root / "docker" / "envs" / "dev").mkdir(parents=True)
    (root / "docker" / "images.yaml").write_text("image_registry: ghcr.io/x/bo\n", encoding="utf-8")
    (root / "compose.yml").write_text("services: {}\n", encoding="utf-8")
    (root / "docker" / "envs" / "dev" / "info.yaml").write_text(
        "compose_file: compose.yml\ncredentials_decrypt_optional: true\nenv: {postgres_password: dev}\n",
        encoding="utf-8",
    )
    runs: list[tuple] = []
    monkeypatch.setattr(
        env_handlers,
        "_compose",
        lambda _f, *args, **_k: runs.append(args) or type("R", (), {"returncode": 0})(),
    )
    ns = argparse.Namespace(
        env_name="dev", env_command="compose", compose_argv=["config"], dry_run=False, tag=None, yes=False
    )
    monkeypatch.chdir(root)
    rc = env_handlers.handle_env_command(ns, backend_only)
    err = capsys.readouterr().err
    assert rc == 0, err
    assert runs and runs[0][0] == "config"
    for fragment in ("paths.frontend", "stack.healthcheck", "no `ops:` section"):
        assert fragment not in err


def test_restic_files_helpers_use_ops_defaults(
    local_defaults, backend_only: ProjectConfig) -> None:
    from catalpa_tooling.restic_files import restic_backup_mount_path, restic_backup_targets

    assert restic_backup_mount_path(config=backend_only) == "/backup/django_media"
    assert [t[0] for t in restic_backup_targets("p", config=backend_only)] == [
        "django_media"
    ]


# --- #327 follow-up: a bare `dk <env>` goes through the real argument path ---


@pytest.fixture
def backend_only_dev(backend_only: ProjectConfig) -> ProjectConfig:
    root = backend_only.repo_root
    (root / "docker" / "envs" / "dev").mkdir(parents=True)
    (root / "docker" / "images.yaml").write_text("image_registry: ghcr.io/x/bo\n", encoding="utf-8")
    (root / "compose.yml").write_text("services: {}\n", encoding="utf-8")
    (root / "docker" / "envs" / "dev" / "info.yaml").write_text(
        "compose_file: compose.yml\ncredentials_decrypt_optional: true\nenv: {postgres_password: dev}\n",
        encoding="utf-8",
    )
    return backend_only


def _run_dk(monkeypatch: pytest.MonkeyPatch, root: Path, *argv: str) -> int:
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.argv", ["dk", *argv])
    with pytest.raises(SystemExit) as exc:
        dk_cli._main_impl()
    return exc.value.code


@pytest.mark.parametrize("argv", [("dev",), ("dev", "ps"), ("dev", "logs")])
def test_bare_dk_env_needs_no_ops(
    backend_only_dev: ProjectConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: tuple[str, ...],
) -> None:
    rc = _run_dk(monkeypatch, backend_only_dev.repo_root, *argv)
    err = capsys.readouterr().err
    assert rc == 0, err
    assert "no `ops:` section" not in err


STORAGE_INFO = (
    "compose_file: compose.yml\ncredentials_decrypt_optional: true\nenv: {postgres_password: dev}\n"
    "storage:\n  volumes:\n    django_media:\n      path: /mnt/media\n"
    "      digitalocean: {size_gb: 10}\n"
)


@pytest.mark.parametrize("argv", [("dev",), ("dev", "ensure_volumes"), ("dev", "storage", "ensure")])
def test_env_declaring_storage_volumes_still_needs_ops(
    backend_only_dev: ProjectConfig, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    """`storage.volumes` (DigitalOcean attach/mount) is a host op: with no `ops:` the env refuses,
    for the bare form, `ensure_volumes` and `storage ensure` alike, and runs nothing."""
    (backend_only_dev.repo_root / "docker" / "envs" / "dev" / "info.yaml").write_text(
        STORAGE_INFO, encoding="utf-8"
    )
    with pytest.raises(ProjectConfigError, match=r"`ops:` section"):
        _run_dk(monkeypatch, backend_only_dev.repo_root, *argv)
