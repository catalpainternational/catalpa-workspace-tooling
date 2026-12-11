"""``dk <env> render`` for a compose env that opted in (``render: true``).

Slice 1 of M7: the manifest and the host's storage section (``storage.volumes``). Nothing in
it is a secret, so it is the same whoever renders it and can be committed and compared byte
for byte."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.compose_render.backups import backup_files, restic_container_args
from catalpa_tooling.fcos.render import MANIFEST, Render, RenderError, credential_keys
from catalpa_tooling.storage_config import StorageConfigError, parse_storage_volumes_from_info

#: Under ``docker/envs/<env>/``, beside ``generated/fcos`` for a rendered quadlet host.
GENERATED_DIR = "generated/compose"
#: Bumped when the manifest's shape changes, so an old dk refuses a newer render.
MANIFEST_VERSION = 1


def generated_dir(config: ProjectConfig, env_name: str) -> Path:
    return config.deploy_envs_dir / env_name / GENERATED_DIR


def render_compose_env(config: ProjectConfig, env_name: str) -> Render:
    path = config.deploy_envs_dir / env_name / "info.yaml"
    if not path.is_file():
        raise RenderError(f"Missing {path}")
    info = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        specs = parse_storage_volumes_from_info(info, config)
    except StorageConfigError as exc:
        raise RenderError(str(exc)) from exc
    volumes = {}
    for key, spec in sorted(specs.items()):
        entry: dict = {"path": spec.path}
        if spec.digitalocean is not None:
            do = spec.digitalocean
            entry["digitalocean"] = {
                k: v
                for k, v in (("name", do.name), ("size_gib", do.size_gib), ("filesystem", do.filesystem))
                if v is not None
            }
        volumes[key] = entry
    from catalpa_tooling.backup_settings import BackupSettingsError, backup_settings

    try:
        roles = backup_settings(config, env_name, info)
    except BackupSettingsError as exc:
        raise RenderError(str(exc)) from exc
    config_dir = config.ops.config_dir if config.has_ops else f"/etc/{config.meta.name}"
    from catalpa_tooling.monitoring_setting import MonitoringSettingError, monitoring_of

    try:
        monitored = monitoring_of(info) == "zabbix"
    except MonitoringSettingError as exc:
        raise RenderError(f"{env_name}: {exc}") from exc
    env: dict[str, str] = {}
    if roles.backups or monitored:
        env = _compose_settings(config, env_name, info)
    b = backup_files(config, roles, env, config_dir=config_dir, credential_keys=set(credential_markers(config, env_name)))
    install = list(b.install)
    secret_files = dict(b.secret_files)
    files = dict(b.files)
    services: list[str] = []
    timers = list(b.timers)
    service_files: dict[str, list[str]] = {}
    if monitored:
        from catalpa_tooling.compose_render.monitoring import built_docker_gid, monitoring_files
        from catalpa_tooling.remote_deploy import _zabbix_env_defaults

        restic_args = (
            restic_container_args(b.restic_secrets_dir, b.restic_secret_names) if b.restic_secrets_dir else None
        )
        m = monitoring_files(
            config, env, _zabbix_env_defaults(info, env), config_dir=config_dir, restic_secret_args=restic_args,
            built_docker_gid=built_docker_gid(info),
        )
        files.update(m.files)
        install += m.install
        secret_files = {**secret_files, **m.secret_files}
        services, service_files = m.services, m.service_files
        timers = sorted({*timers, *m.timers})
    install = sorted(install, key=lambda i: i["file"])
    manifest_dest = f"{config_dir}/compose-manifest.json"
    install.append({"file": MANIFEST, "dest": manifest_dest, "owner": "root", "mode": "0644"})
    manifest = {
        "version": MANIFEST_VERSION,
        "runtime": "compose",
        "env": env_name,
        "config_dir": config_dir,
        "storage": {"volumes": volumes},
        "timers": timers,
        "services": services,
        "service_files": service_files,
        "secret_files": dict(sorted(secret_files.items())),
        "install": install,
    }
    files[MANIFEST] = json.dumps(manifest, indent=2) + "\n"
    if len(install) > 1 or volumes:
        # Beside the render, for a host set up without dk (see handover.py); dk doesn't read them.
        from catalpa_tooling.compose_render.handover import install_script, readme, secret_examples

        files["install.sh"] = install_script(manifest)
        files["README.md"] = readme(manifest, env_name=env_name)
        files.update(secret_examples(manifest))
    return Render(files=files, compose_file="")


def credential_markers(config: ProjectConfig, env_name: str) -> dict[str, str]:
    """A marker per credential key of the project and the env, read without decrypting (key
    names are plaintext in a SOPS file). Stands in for the values wherever none are needed."""
    from catalpa_tooling.fcos.quadlets import SECRET_MARK
    from catalpa_tooling.project_credentials import env_credentials_path, project_credentials_path

    keys = credential_keys(project_credentials_path(config)) | credential_keys(
        env_credentials_path(config, env_name)
    )
    return {k: SECRET_MARK.format(key=k.upper()) for k in keys}


def _compose_settings(config: ProjectConfig, env_name: str, info: dict) -> dict[str, str]:
    """What the env's compose settings resolve to (credentials as markers: no SOPS, no SSH)."""
    from catalpa_tooling.fcos.render import compose_env

    markers = credential_markers(config, env_name)
    _compose_file, env, _pulled = compose_env(config, env_name, info, markers)
    return env


def declared_secret_problems_for_env(config: ProjectConfig, env_name: str) -> list[str]:
    """``check``'s probe for compose ``secrets:`` (#149 slice 5), resolved with the same settings
    ``dk <env>`` gives compose, credentials as markers (no SOPS, no SSH): a source variable that
    names a credential counts as defined, one the credentials lack counts as unset."""
    from catalpa_tooling.fcos.render import _read_info, compose_env, declared_secret_problems

    info = _read_info(config, env_name)
    compose_file, env, _pulled = compose_env(config, env_name, info, credential_markers(config, env_name))
    if not Path(compose_file).is_file():
        return []  # nothing to check (a tree with no compose file)
    return declared_secret_problems(config, compose_file, env)


def optin_guard_problems_for_env(config: ProjectConfig, env_name: str) -> tuple[list[str], list[str]]:
    """``(errors, warnings)`` for a project that opted in to pgBackRest-secrets-as-files (#149):
    the old conf volume still mounted by ``db``, and an incomplete write configuration. Resolved with
    the settings ``dk <env>`` gives compose, credentials as markers (no SOPS, no SSH): a credential
    the env has counts as set, whatever its value. Nothing for a project that did not opt in."""
    from catalpa_tooling.fcos.render import _read_info, compose_env
    from catalpa_tooling.pgbackrest_env import optin_guard_problems

    info = _read_info(config, env_name)
    compose_file, env, _pulled = compose_env(config, env_name, info, credential_markers(config, env_name))
    if not Path(compose_file).is_file():
        return [], []
    return optin_guard_problems(config, compose_file, env, check_opt_in=True)
