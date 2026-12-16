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
    for attr in ("frontend_dir",):
        with pytest.raises(ProjectConfigError, match=r"`paths\.frontend`"):
            getattr(backend_only, attr)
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

    with pytest.raises(ProjectConfigError, match=r"`stack\.healthcheck`.*dk tests smoke"):
        _is_web_service_healthy("compose.yml", backend_only)


def test_a_declared_healthcheck_is_still_parsed(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('name = "bo"\n', encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        TOOLING + "  healthcheck:\n    url: http://127.0.0.1:8000/h/\n", encoding="utf-8"
    )
    hc = load_project_config(tmp_path).stack.healthcheck
    assert hc is not None and hc.url == "http://127.0.0.1:8000/h/" and hc.service == "django"


def test_backup_logging_env_does_not_need_ops(backend_only: ProjectConfig) -> None:
    from catalpa_tooling.backup_logging_env import merge_backup_logging_env

    merged = merge_backup_logging_env(backend_only, None)
    assert merged["PGBR_RESTORE_LOG_LEVEL_CONSOLE"]


def test_volume_names_use_ops_defaults(backend_only: ProjectConfig) -> None:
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
