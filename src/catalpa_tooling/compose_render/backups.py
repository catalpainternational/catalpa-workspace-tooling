"""The backup files of a compose host: pgBackRest and restic units, timers, scripts and env files.

What ``install-systemd`` writes today, as committed files. No secret is in them: a unit reads a
second, root-only ``*.secret.env`` that ``dk <env> secrets push`` writes from the credentials
(pgBackRest's stanza, restic's repository and keys). The ``db`` container's own pgBackRest
settings stay inside it, as on any compose deploy."""

from __future__ import annotations

from dataclasses import dataclass, field

from catalpa_tooling.backup_settings import BackupSettings
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.render import RenderError
from catalpa_tooling.systemd_assets import systemd_source_dir
from catalpa_tooling.systemd_render import render_systemd_unit, validate_systemd_units

UNIT_DIR = "/etc/systemd/system"
SECRET_SUFFIX = ".secret.env"
HEADER = "# Managed by dk (docs/M7_COMPOSE_RENDER.md). Do not edit on the host: `dk <env> diff` shows it.\n"
SCRIPTS = {"pgbackrest": "pgbackrest-backup.sh", "restic": "restic-files-backup.sh"}
ENV_FILES = {"pgbackrest": "pgbackrest-backup.env", "restic": "restic-files-backup.env"}


@dataclass
class BackupFiles:
    files: dict[str, str] = field(default_factory=dict)
    install: list[dict] = field(default_factory=list)
    timers: list[str] = field(default_factory=list)
    secret_files: dict[str, dict] = field(default_factory=dict)
    """Host path → ``{"kind": "pgbackrest" | "restic", "mode": "0600"}``: pushed, never committed."""


def _clean(value: str | None) -> str:
    return (value or "").strip()


def pgbackrest_env_text(env: dict[str, str], db_container: str) -> str:
    lines = [HEADER.rstrip("\n"), f"PGBR_DB_CONTAINER={db_container}"]
    for key in ("PGBR_LOG_LEVEL_CONSOLE", "PGBR_LOG_LEVEL_STDERR"):
        if _clean(env.get(key)):
            lines.append(f"{key}={_clean(env.get(key))}")
    return "\n".join(lines) + "\n"


def restic_env_text(config: ProjectConfig, env: dict[str, str], project: str) -> str:
    from catalpa_tooling.dc_backup.hosts import DC_BACKUP_CA_FILE_ENV, DOCKER_ADD_HOST_ENV
    from catalpa_tooling.restic_files import (
        RESTIC_FILES_BACKUP_PATH_KEY,
        RESTIC_FILES_DATA_VOLUME_KEY,
        RESTIC_FILES_EXTRA_VOLUMES_KEY,
        restic_backup_mount_path,
        restic_data_volume_key,
    )

    volume = restic_data_volume_key(config)
    lines = [HEADER.rstrip("\n"), f"COMPOSE_PROJECT_NAME={project}", f"{RESTIC_FILES_DATA_VOLUME_KEY}={volume}"]
    path = restic_backup_mount_path(config=config)
    if path != f"/backup/{volume}":
        lines.append(f"{RESTIC_FILES_BACKUP_PATH_KEY}={path}")
    if config.ops.restic.extra_volumes:
        lines.append(f"{RESTIC_FILES_EXTRA_VOLUMES_KEY}={' '.join(config.ops.restic.extra_volumes)}")
    for key in ("RESTIC_IMAGE", DOCKER_ADD_HOST_ENV, DC_BACKUP_CA_FILE_ENV):
        if _clean(env.get(key)):
            lines.append(f"{key}={_clean(env.get(key))}")
    return "\n".join(lines) + "\n"


def secret_env_text(kind: str, credentials: dict, keys: list[str] | None = None) -> tuple[str, list[str]]:
    """(the ``*.secret.env`` text, problems) from the decrypted credentials. Never printed."""
    by_key = {str(k).upper(): str(v) for k, v in credentials.items() if k != "sops" and not isinstance(v, dict | list)}
    lines = [HEADER.rstrip("\n")]
    if kind == "zabbix":
        missing = [k for k in keys or [] if not _clean(by_key.get(k))]
        if missing:
            return "", [f"credentials.yaml has no {', '.join(m.lower() for m in missing)}"]
        lines += [f"{k}={_clean(by_key.get(k))}" for k in sorted(keys or [])]
    elif kind == "pgbackrest":
        stanza = _clean(by_key.get("PGBR_S3_WRITE_STANZA") or by_key.get("PGBR_STANZA"))
        if not stanza:
            return "", ["credentials.yaml has no pgbr_s3_write_stanza (`db configure stanza-create` makes it)"]
        lines.append(f"PGBR_STANZA={stanza}")
    else:
        from catalpa_tooling.restic_files import aws_env_vars_for_s3_restic_env_file, normalize_restic_credentials

        n = normalize_restic_credentials(by_key)
        missing = [k for k in ("RESTIC_REPOSITORY", "RESTIC_PASSWORD") if not _clean(n.get(k))]
        if missing:
            return "", [f"credentials.yaml has no {', '.join(m.lower() for m in missing)} (`files init` makes them)"]
        for key in ("RESTIC_REPOSITORY", "RESTIC_PASSWORD"):
            lines.append(f"{key}={_clean(n.get(key))}")
        for key in sorted(k for k in n if k.startswith("RESTIC_S3_")):
            if _clean(n.get(key)):
                lines.append(f"{key}={_clean(n.get(key))}")
        for key, value in sorted(aws_env_vars_for_s3_restic_env_file(n).items()):
            lines.append(f"{key}={value}")
    if any("\n" in ln.partition("=")[2] or "\r" in ln for ln in lines):
        return "", ["a credential value contains a line break: it can't go in an env file"]
    return "\n".join(lines) + "\n", []


def _with_secret_env(unit_text: str, config_dir: str, env_file: str) -> str:
    """Add the pushed secret file after the committed env file in a service unit."""
    line = f"EnvironmentFile=-{config_dir}/{env_file}"
    if line not in unit_text:
        return unit_text
    return unit_text.replace(line, f"{line}\nEnvironmentFile=-{config_dir}/{env_file[: -len('.env')]}{SECRET_SUFFIX}", 1)


def compose_db_container(env: dict[str, str], project: str, db_service: str) -> str:
    return _clean(env.get("PGBR_DB_CONTAINER")) or f"{project}-{db_service}-1"


def backup_files(
    config: ProjectConfig, roles: BackupSettings, env: dict[str, str], *, config_dir: str
) -> BackupFiles:
    out = BackupFiles()
    kinds = [k for k, flag in (("pgbackrest", roles.writes("db")), ("restic", roles.writes("files"))) if flag]
    if not kinds:
        return out
    if not config.has_ops:
        raise RenderError("backups: is set but tooling.yaml has no `ops:`")
    units = config.ops.systemd_units
    prefix_errors = validate_systemd_units(units, config.ops.systemd_unit_prefix)
    if prefix_errors:
        raise RenderError("; ".join(prefix_errors))
    install_prefix = config.ops.install_prefix
    project = _clean(env.get("COMPOSE_PROJECT_NAME"))
    src = systemd_source_dir()

    def add(file: str, dest: str, text: str, mode: str) -> None:
        out.files[file] = text
        out.install.append({"file": file, "dest": dest, "owner": "root", "mode": mode})

    for kind in kinds:
        names = units.pgbackrest if kind == "pgbackrest" else units.restic
        timers = units.timers_enable_pgbackrest if kind == "pgbackrest" else units.timers_enable_restic
        if not names or not any(n.endswith(".timer") for n in names):
            what = "ops.systemd_units." + kind
            raise RenderError(f"backups: {what} lists no timer (see README_SYSTEMD.md)")
        script = SCRIPTS[kind]
        add(f"scripts/{script}", f"{install_prefix}/{script}", (src / script).read_text(encoding="utf-8"), "0755")
        env_file = ENV_FILES[kind]
        text = (
            pgbackrest_env_text(env, compose_db_container(env, project, config.stack.services.db))
            if kind == "pgbackrest"
            else restic_env_text(config, env, project)
        )
        add(f"env/{env_file}", f"{config_dir}/{env_file}", text, "0644")
        out.secret_files[f"{config_dir}/{env_file[: -len('.env')]}{SECRET_SUFFIX}"] = {"kind": kind, "mode": "0600"}
        for name in names:
            body = render_systemd_unit(name, install_prefix=install_prefix, config_dir=config_dir)
            if name.endswith(".service"):
                body = _with_secret_env(body, config_dir, env_file)
            add(f"systemd/{name}", f"{UNIT_DIR}/{name}", body, "0644")
        out.timers += [t for t in timers if t in names]
    out.timers = sorted(set(out.timers))
    return out
