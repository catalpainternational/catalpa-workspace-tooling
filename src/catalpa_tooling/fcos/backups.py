"""Backups on an FCOS host: pgBackRest inside db, restic as a one-shot quadlet, timers.

The same keys as compose deploys: ``pgbr_s3_write_*`` and ``restic_write_*`` in the env's
``credentials.yaml``, ``ops.pgbackrest`` / ``ops.restic`` for what to back up, and
``ops.systemd_units`` for which timers run. The schedules are the bundled timer templates', so
both runtimes back up at the same times.

Compose deploys write the repository settings (bucket, path, stanza, …) into pgBackRest's
config. A render never decrypts credentials, so here every ``pgbr_s3_write_*`` and
``restic_write_*`` key reaches its container as a Podman secret, in the environment variable the
tool reads (pgBackRest takes any option as ``PGBACKREST_<OPTION>``; restic takes ``RESTIC_*`` and
``AWS_*``). The files keep only tuning, which is not secret: no credential is in a file, a
volume, or ``podman inspect``.

What is rendered follows ``info.yaml``, not which credentials exist (``backup_settings``):
``backups: [db, files]`` renders the backup units, ``restore_from`` the restore containers. The
credentials must match: required ones are rendered as secrets whether or not they're set yet,
and credentials without their setting stop the render.

Read mode (``restore_from``, #204) gives no units: the read keys become Podman secrets for the one-off containers of ``db restore`` and
``files restore``, described in the manifest's ``restore``. ``db`` never sees them, and with no
write keys there is no WAL archiving and no timer, so a restored copy can't write into a
repository. Read and write in one env aren't rendered yet: the restored cluster's system ID
wouldn't match the env's own stanza.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.quadlets import qualify_image, secret_name
from catalpa_tooling.fcos.settings import FcosSettings

PGBR_PREFIX = "PGBR_S3_WRITE_"
RESTIC_PREFIX = "RESTIC_WRITE_"
PGBR_READ_PREFIX = "PGBR_S3_READ_"
RESTIC_READ_PREFIX = "RESTIC_READ_"

#: PGBR_S3_WRITE_<suffix> → the pgBackRest option it sets (same table as compose deploys; shared with
#: ``pgbackrest_env``, which maps it to ``PGBACKREST_*`` for compose).
PGBR_OPTION = {
    "BUCKET": "repo1-s3-bucket",
    "REGION": "repo1-s3-region",
    "ENDPOINT": "repo1-s3-endpoint",
    "KEY": "repo1-s3-key",
    "SECRET": "repo1-s3-key-secret",
    "REPO_PATH": "repo1-path",
    "URI_STYLE": "repo1-s3-uri-style",
    "VERIFY_TLS": "repo1-storage-verify-tls",
    "STANZA": "stanza",
    "RETENTION_FULL": "repo1-retention-full",
}
_PGBR_REQUIRED = ("BUCKET", "REGION", "KEY", "SECRET", "REPO_PATH", "STANZA")

#: RESTIC_WRITE_<suffix> → the variable restic (or its S3 backend) reads.
_RESTIC_VAR = {
    "REPOSITORY": "RESTIC_REPOSITORY",
    "PASSWORD": "RESTIC_PASSWORD",
    "S3_ACCESS_KEY_ID": "AWS_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY": "AWS_SECRET_ACCESS_KEY",
    "S3_DEFAULT_REGION": "AWS_DEFAULT_REGION",
    "S3_SESSION_TOKEN": "AWS_SESSION_TOKEN",
}
_RESTIC_REQUIRED = ("REPOSITORY", "PASSWORD")

#: Where restic's secrets are mounted in its container, and the variable that names each file
#: (restic reads ``RESTIC_PASSWORD_FILE`` and ``RESTIC_REPOSITORY_FILE``; the S3 backend reads the
#: AWS shared-credentials file ``AWS_SHARED_CREDENTIALS_FILE`` names). A file is not in
#: ``/proc/<pid>/environ``, which is what a ``type=env`` secret is (#149).
RESTIC_SECRETS_DIR = "/run/secrets"
_RESTIC_FILE = {
    "REPOSITORY": ("RESTIC_REPOSITORY_FILE", "restic_repository"),
    "PASSWORD": ("RESTIC_PASSWORD_FILE", "restic_password"),
}
#: The S3 key pair: composed into ONE secret, an AWS credentials file (see ``aws_credentials_file``).
_RESTIC_AWS_KEYS = {"S3_ACCESS_KEY_ID": "aws_access_key_id", "S3_SECRET_ACCESS_KEY": "aws_secret_access_key"}
_RESTIC_AWS_OPTIONAL = {"S3_SESSION_TOKEN": "aws_session_token"}
_AWS_TARGET = "aws_credentials"
AWS_CREDENTIALS_FORMAT = "aws-credentials"


def aws_credentials_file(values: dict[str, str]) -> str:
    """The AWS shared-credentials file for ``values`` (``aws_access_key_id`` …), the ``default``
    profile that restic's S3 backend reads. A value with a line break is refused: it would add
    a line to the file."""
    for k, v in values.items():
        if any(c in v for c in "\r\n"):
            raise ValueError(f"{k}: a line break in the value")
        if v != v.strip() or (len(v) > 1 and v[0] == v[-1] and v[0] in "\"'"):
            raise ValueError(
                f"{k}: the value has leading or trailing whitespace, or is wrapped in quotes; an "
                "INI parser would change it"
            )
    return "[default]\n" + "".join(f"{k} = {values[k]}\n" for k in sorted(values))


def pgbackrest_env_var(option: str) -> str:
    return "PGBACKREST_" + option.upper().replace("-", "_")


@dataclass
class BackupPlan:
    """What backups add before the quadlets are made (db's lines, restic's volumes) and what
    they need after (the ID ranges)."""

    pgbackrest: dict[str, str] = field(default_factory=dict)
    """Credential key → the variable it sets in db (a ``type=env`` secret)."""
    pgbackrest_files: tuple[str, ...] = ()
    """The S3 key and secret credentials of a project that declared them as compose secrets (#149
    Q5): not ``type=env`` in db, mounted as files by the compose-secrets render (Q1) instead."""
    restic: dict[str, str] = field(default_factory=dict)
    """Credential key → the variable it sets in the restic unit, for a secret that stays
    ``type=env`` (the region, which is not secret). The rest are files: ``restic_lines``."""
    restic_lines: tuple[str, ...] = ()
    """The write unit's ``Secret=`` (mounts) and ``Environment=`` lines for restic's secret files."""
    restic_on: bool = False
    restic_volumes: tuple[str, ...] = ()
    db_lines: tuple[str, ...] = ()
    pgbackrest_read: dict[str, str] = field(default_factory=dict)
    """Read credential key → the variable it sets in the one-off restore container."""
    restic_read: dict[str, str] = field(default_factory=dict)
    restic_read_lines: tuple[str, ...] = ()
    restic_file_keys: tuple[str, ...] = ()
    """Credential keys that are mounted as a file on their own (restic's password, repository)."""
    composed: dict[str, dict] = field(default_factory=dict)
    """Podman secret → how ``secrets push`` composes it from credentials: a derived secret
    (restic's AWS credentials file). ``{"format": …, "from": {field: credential key}}``."""
    problems: list[str] = field(default_factory=list)

    @property
    def secrets(self) -> dict[str, str]:
        """Podman secret → credential key (the composed ones are ``composed``)."""
        keys = (*self.pgbackrest, *self.pgbackrest_files, *self.restic, *self.pgbackrest_read, *self.restic_read, *self.restic_file_keys)
        return {secret_name(k): k for k in keys}


def _role_keys(prefix: str, required: tuple[str, ...], keys: set[str]) -> list[str]:
    """The credential keys a role uses: the required ones whether or not credentials.yaml has
    them yet (the render follows the settings, not the credentials), and any optional ones it
    has."""
    return sorted({f"{prefix}{s}" for s in required} | {k for k in keys if k.startswith(prefix)})


def plan_backups(
    config: ProjectConfig,
    settings: FcosSettings,
    credential_keys: set[str],
    *,
    project: str,
    declared_volumes: set[str],
    roles=None,
    s3_as_files: bool = False,
) -> BackupPlan:
    """``roles``: the env's ``BackupSettings`` (``backups`` / ``restore_from``), which decide
    what is rendered; the credentials only have to match them.

    ``s3_as_files``: the project declared ``PGBR_S3_WRITE_KEY`` / ``_SECRET`` as compose secrets
    (``pgbackrest_env``'s opt-in). Then those two are not ``type=env`` in db: the compose-secrets
    mounts give db the files, and its entrypoint reads them. Everything else stays as it is."""
    from catalpa_tooling.backup_settings import BackupSettings, credential_problems

    plan = BackupPlan()
    roles = roles or BackupSettings(env="?", backups=frozenset())
    keys = {k.upper() for k in credential_keys}
    plan.problems.extend(credential_problems(roles, keys))
    for kind in sorted(roles.backups & roles.restores):
        plan.problems.append(
            f"{kind}: backed up here and restored from {roles.restore_from}. A rendered host "
            "restores another env's backups or backs itself up, not both yet (#204)"
        )
    if (roles.backups or roles.restores) and not config.has_ops:
        plan.problems.append("backups: / restore_from: are set but tooling.yaml has no `ops:`")
    if plan.problems:
        return plan
    pg_keys = _role_keys(PGBR_PREFIX, _PGBR_REQUIRED, keys) if roles.writes("db") else []
    restic_keys = _role_keys(RESTIC_PREFIX, _RESTIC_REQUIRED, keys) if roles.writes("files") else []
    pg_read = _role_keys(PGBR_READ_PREFIX, _PGBR_REQUIRED, keys) if roles.reads("db") else []
    restic_read = _role_keys(RESTIC_READ_PREFIX, _RESTIC_REQUIRED, keys) if roles.reads("files") else []
    _plan_read(plan, keys, pg_read, restic_read)

    if pg_keys:
        for key in pg_keys:
            suffix = key[len(PGBR_PREFIX) :]
            if suffix not in PGBR_OPTION:
                plan.problems.append(f"{key}: no pgBackRest option for `{suffix}`")
                continue
            if s3_as_files and suffix in ("KEY", "SECRET"):
                plan.pgbackrest_files += (key,)
                continue
            plan.pgbackrest[key] = pgbackrest_env_var(PGBR_OPTION[suffix])
        pg = config.ops.pgbackrest
        conf_dir = f"{settings.home}/.config/{project}"
        plan.db_lines = (
            *(
                f"Secret={secret_name(k)},type=env,target={var}"
                for k, var in sorted(plan.pgbackrest.items())
            ),
            # pg1-path is a stanza option; set here, since the config has no stanza section.
            f"Environment={pgbackrest_env_var('pg1-path')}={pg.pg1_path}",
            # Files deploy owns, so rootless Podman can relabel them (:Z). No secrets in them.
            f"Volume={conf_dir}/{pg.pgbackrest_conf}:/etc/pgbackrest/conf.d/{pg.pgbackrest_conf}:ro,Z",
            f"Volume={conf_dir}/{pg.postgres_conf}:/etc/postgresql/conf.d/{pg.postgres_conf}:ro,Z",
            # An init as PID 1. Async archive-push leaves a process behind; with postgres as
            # PID 1 it inherits it, and when that exits non-zero (the repository unreachable)
            # postgres takes it for a crashed backend and restarts in recovery mode.
            "RunInit=true",
        )
        if not _timer_kinds(config.ops.systemd_units.pgbackrest, "pgbackrest-backup-"):
            plan.problems.append(
                "backups: [db] but ops.systemd_units.pgbackrest lists no "
                "pgbackrest-backup-{full,incr,diff}.timer"
            )

    if restic_keys:
        lines, env, files, composed = _restic_secrets(RESTIC_PREFIX, restic_keys, plan.problems)
        plan.restic, plan.restic_lines, plan.composed = env, lines, {**plan.composed, **composed}
        plan.restic_file_keys += files
        plan.restic_on = True
        if not any(u.endswith("restic-files-backup.timer") for u in config.ops.systemd_units.restic):
            plan.problems.append(
                "backups: [files] but ops.systemd_units.restic lists no restic-files-backup.timer"
            )
    if plan.restic_on or plan.restic_read_lines:
        volumes = config.ops.restic.data_volumes
        unknown = [v for v in volumes if v not in declared_volumes]
        plan.problems.extend(
            f"ops.restic.data_volumes: `{v}` is not a volume of the compose file" for v in unknown
        )
        plan.restic_volumes = tuple(v for v in volumes if v in declared_volumes)
    return plan


def _plan_read(plan: BackupPlan, keys: set[str], pg_read: list[str], restic_read: list[str]) -> None:
    for key in pg_read:
        suffix = key[len(PGBR_READ_PREFIX) :]
        if suffix not in PGBR_OPTION:
            plan.problems.append(f"{key}: no pgBackRest option for `{suffix}`")
            continue
        plan.pgbackrest_read[key] = pgbackrest_env_var(PGBR_OPTION[suffix])
    if restic_read:
        lines, env, files, composed = _restic_secrets(RESTIC_READ_PREFIX, restic_read, plan.problems)
        plan.restic_read, plan.restic_read_lines = env, lines
        plan.composed.update(composed)
        plan.restic_file_keys += files


def _restic_secrets(
    prefix: str, keys: list[str], problems: list[str]
) -> tuple[tuple[str, ...], dict[str, str], tuple[str, ...], dict[str, dict]]:
    """(unit lines, credential key → variable for the ``type=env`` ones, credential keys mounted
    as their own file, composed secrets) for the restic credentials ``keys`` of one role.

    The password and the repository are one file each, named by ``RESTIC_PASSWORD_FILE`` and
    ``RESTIC_REPOSITORY_FILE``. The S3 keys are ONE composed secret, an AWS credentials file named
    by ``AWS_SHARED_CREDENTIALS_FILE`` (``secrets push`` builds it; restic's S3 backend reads
    it). The region is not secret and stays an environment variable. Each mount is
    ``mode=0400``: restic runs as root in its container (the image's user, UIDMap 0), the only
    reader there is."""
    suffixes = {k[len(prefix) :]: k for k in keys}
    lines: list[str] = []
    env: dict[str, str] = {}
    files: list[str] = []
    composed: dict[str, dict] = {}

    def mount(secret: str, name: str, var: str) -> None:
        target = f"{RESTIC_SECRETS_DIR}/{name}"
        lines.append(f"Secret={secret},type=mount,target={target},mode=0400")
        lines.append(f"Environment={var}={target}")

    for suffix, key in sorted(suffixes.items()):
        if suffix in _RESTIC_FILE:
            var, name = _RESTIC_FILE[suffix]
            mount(secret_name(key), name, var)
            files.append(key)
        elif suffix in _RESTIC_AWS_KEYS or suffix in _RESTIC_AWS_OPTIONAL:
            continue
        elif suffix in _RESTIC_VAR:
            env[key] = _RESTIC_VAR[suffix]
        else:
            problems.append(f"{key}: no restic variable for `{suffix}`")
    aws = {**_RESTIC_AWS_KEYS, **_RESTIC_AWS_OPTIONAL}
    given = {sfx: key for sfx, key in suffixes.items() if sfx in aws}
    if given:
        missing = [f"{prefix}{sfx}".lower() for sfx in _RESTIC_AWS_KEYS if sfx not in given]
        if missing:
            problems.append(
                f"restic: {', '.join(missing)} is missing, but {', '.join(sorted(k.lower() for k in given.values()))} "
                "is set: the S3 keys are one credentials file and need both"
            )
        else:
            name = f"{prefix.lower()}aws_credentials"
            composed[name] = {
                "format": AWS_CREDENTIALS_FORMAT,
                "from": {aws[sfx]: key for sfx, key in sorted(given.items())},
            }
            mount(name, _AWS_TARGET, "AWS_SHARED_CREDENTIALS_FILE")
    return tuple(lines), env, tuple(files), composed


def _restic_unit_secret_lines(env: dict[str, str], lines: tuple[str, ...]) -> list[str]:
    """The ``Secret=``/``Environment=`` lines of a restic container: the secret files, then the
    secrets that stay ``type=env``."""
    return [*lines, *(f"Secret={secret_name(k)},type=env,target={var}" for k, var in sorted(env.items()))]


def _timer_kinds(units: tuple[str, ...], stem: str) -> list[str]:
    return [kind for kind, _ in _pgbackrest_timers(units, stem)]


def _pgbackrest_timers(units: tuple[str, ...], stem: str = "pgbackrest-backup-") -> list[tuple[str, str]]:
    """(kind, timer name) for each pgBackRest timer ops.systemd_units lists, by its own name."""
    out = []
    for unit in units:
        m = re.search(rf"{re.escape(stem)}(full|incr|diff)\.timer$", unit)
        if m:
            out.append((m.group(1), unit))
    return out


def restic_unit_name(config: ProjectConfig) -> str | None:
    """The restic quadlet's name: the listed restic-files-backup timer's, so the timer starts it
    by name as on compose hosts."""
    for unit in config.ops.systemd_units.restic:
        if unit.endswith("restic-files-backup.timer"):
            return unit[: -len(".timer")]
    return None


def _template_schedule(template: str) -> str:
    from catalpa_tooling.systemd_render import systemd_templates_dir

    text = (systemd_templates_dir() / template).read_text(encoding="utf-8")
    m = re.search(r"^OnCalendar=(.+)$", text, re.MULTILINE)
    if not m:
        raise ValueError(f"no OnCalendar in the {template} template")
    return m.group(1).strip()


@dataclass
class BackupFiles:
    files: dict[str, str] = field(default_factory=dict)
    install: list[dict] = field(default_factory=list)
    timers: list[str] = field(default_factory=list)
    """User timers to enable."""


def _yn(env: dict[str, str], key: str, default: bool) -> str:
    raw = (env.get(key) or "").strip().lower()
    if not raw:
        return "y" if default else "n"
    return "y" if raw in ("1", "true", "yes", "y", "on") else "n"


def backup_files(
    plan: BackupPlan,
    config: ProjectConfig,
    settings: FcosSettings,
    *,
    header: str,
    project: str,
    compose_project: str,
    hostname: str,
    db_service: str,
    bind_volumes: tuple[str, ...],
    service_ranges: dict[str, int],
    writers: dict[str, list[str]],
    monitor_dir: str | None,
    env: dict[str, str],
) -> BackupFiles:
    """The backup files, now that every service's ID range is known."""
    from catalpa_tooling.fcos.settings import ID_RANGE_SIZE

    out = BackupFiles()
    if not (plan.pgbackrest or plan.restic_on):
        return out
    ops = config.ops
    prefix = ops.systemd_unit_prefix
    conf_dir = f"{settings.home}/.config/{project}"
    status_unit = f"{prefix}backup-status.service" if monitor_dir else None
    status_post = (
        f"# Refresh the status Zabbix reads. --no-block: don't wait for it.\n"
        f"ExecStartPost=/usr/bin/systemctl --user start --no-block {status_unit}\n"
        if status_unit
        else ""
    )

    def add(path: str, text: str, dest: str, owner: str, mode: str = "0644") -> None:
        out.files[path] = text
        out.install.append({"file": path, "dest": dest, "owner": owner, "mode": mode})

    if plan.pgbackrest:
        pg = ops.pgbackrest
        # Only when asked for, so a render that doesn't set it is unchanged (#250).
        start_fast = "start-fast=y\n" if _yn(env, "PGBR_START_FAST", False) == "y" else ""
        add(
            "backup/pgbackrest.conf",
            header
            + "# Mounted into db as /etc/pgbackrest/conf.d/"
            + pg.pgbackrest_conf
            + ". Tuning only: the repository\n"
            "# (bucket, path, stanza, key) comes from db's Podman secrets as PGBACKREST_* variables.\n"
            "[global]\n"
            "repo1-type=s3\n"
            f"repo1-bundle={_yn(env, 'PGBR_REPO1_BUNDLE', True)}\n"
            f"repo1-block={_yn(env, 'PGBR_REPO1_BLOCK', True)}\n"
            f"process-max={env.get('PGBR_PROCESS_MAX') or '2'}\n"
            f"{start_fast}"
            f"archive-async={_yn(env, 'PGBR_ARCHIVE_ASYNC', True)}\n"
            f"repo1-retention-full-type={env.get('PGBR_REPO1_RETENTION_FULL_TYPE') or 'time'}\n"
            f"repo1-retention-full={env.get('PGBR_REPO1_RETENTION_FULL') or '30'}\n"
            "\n"
            "[global:archive-push]\n"
            f"compress-level={env.get('PGBR_COMPRESS_LEVEL') or '3'}\n",
            f"{conf_dir}/{pg.pgbackrest_conf}",
            settings.user,
        )
        add(
            "backup/postgres-archive.conf",
            header
            + f"# Mounted into db as /etc/postgresql/conf.d/{pg.postgres_conf}. archive_command runs\n"
            "# as postgres and inherits db's environment, so the stanza and repository come from\n"
            "# the PGBACKREST_* secrets.\n"
            "wal_level = replica\n"
            "archive_mode = on\n"
            "archive_command = 'pgbackrest archive-push %p'\n",
            f"{conf_dir}/{pg.postgres_conf}",
            settings.user,
        )
        timers = _pgbackrest_timers(ops.systemd_units.pgbackrest)
        # The listed names, as on compose hosts: <stem>-full.timer starts <stem>@full.service.
        stem = timers[0][1][: -len(f"-{timers[0][0]}.timer")]
        service = f"{stem}@.service"
        add(
            f"systemd/{service}",
            header
            + f"# pgBackRest backup of type %i (full, incr or diff) inside {db_service}. By hand:\n"
            f"#   systemctl --user start {stem}@full.service\n"
            "[Unit]\n"
            "Description=pgBackRest %i backup\n"
            f"Requires={db_service}.service\n"
            f"After={db_service}.service\n"
            "\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart=/usr/bin/podman exec -u postgres {db_service} pgbackrest "
            "--log-level-console=info backup --type=%i\n" + status_post,
            f"{settings.user_unit_dir}/{service}",
            settings.user,
        )
        for kind, timer in timers:
            add(
                f"systemd/{timer}",
                header
                + f"# Schedule from dk's pgbackrest-backup-{kind}.timer template (the host's time zone).\n"
                "[Unit]\n"
                f"Description=pgBackRest {kind} backup\n"
                "\n"
                "[Timer]\n"
                f"OnCalendar={_template_schedule(f'pgbackrest-backup-{kind}.timer')}\n"
                "Persistent=true\n"
                f"Unit={stem}@{kind}.service\n"
                "\n"
                "[Install]\n"
                "WantedBy=timers.target\n",
                f"{settings.user_unit_dir}/{timer}",
                settings.user,
            )
            if timer in ops.systemd_units.timers_enable_pgbackrest:
                out.timers.append(timer)

    if plan.restic_on:
        volumes = plan.restic_volumes
        start = _restic_range(volumes, service_ranges, writers)
        name = restic_unit_name(config) or f"{prefix}restic-files-backup"
        mounts, paths, on_data = _restic_mounts(volumes, config, settings, bind_volumes)
        secret_lines = _restic_unit_secret_lines(plan.restic, plan.restic_lines)
        from catalpa_tooling.restic_files import RESTIC_IMAGE

        image = qualify_image(RESTIC_IMAGE)
        unit = [
            "[Unit]",
            f"Description=restic backup of {', '.join(volumes)}",
            "Wants=network-online.target",
            "After=network-online.target",
        ]
        if on_data:
            unit.append(f"RequiresMountsFor={settings.data_mount}")
        container = [
            "",
            "[Container]",
            f"ContainerName={name}",
            f"Image={image}",
        ]
        if start is not None:
            # The range of the services that write these files: root inside owns them, and the
            # read-only mounts keep restic from changing them.
            container += [f"UIDMap=0:{start}:{ID_RANGE_SIZE}", f"GIDMap=0:{start}:{ID_RANGE_SIZE}"]
        container += secret_lines + mounts
        container += [
            "# restic's cache, so each run doesn't download the repository index again.",
            f"Volume={compose_project}_restic_cache:/root/.cache/restic",
            "# A fixed --host: the container's own hostname changes every run, so restic would",
            "# find no parent snapshot and `forget` couldn't group snapshots.",
            f"Exec=backup --host {hostname} {' '.join(paths)}",
            "# Output once, as the unit's (journalctl -u), through podman's attached stdout: a",
            "# one-shot needs no `podman logs`. Podman's journald driver logged every line twice,",
            "# and passthrough logs as the container's ID-range uid, which the account can't read.",
            "LogDriver=none",
        ]
        service = ["", "[Service]", "Type=oneshot", "TimeoutStartSec=3600"]
        text = header + "\n".join(unit + container + service) + "\n" + status_post
        add(
            f"quadlets/{name}.container",
            text,
            f"{settings.quadlet_dir}/{name}.container",
            "root",
        )
        for unit_name in ops.systemd_units.restic:
            if not unit_name.endswith("restic-files-backup.timer"):
                continue
            add(
                f"systemd/{unit_name}",
                header
                + "# Schedule from dk's restic-files-backup.timer template (the host's time zone).\n"
                "[Unit]\n"
                f"Description=restic backup of {', '.join(volumes)}\n"
                "\n"
                "[Timer]\n"
                f"OnCalendar={_template_schedule('restic-files-backup.timer')}\n"
                "Persistent=true\n"
                f"Unit={name}.service\n"
                "\n"
                "[Install]\n"
                "WantedBy=timers.target\n",
                f"{settings.user_unit_dir}/{unit_name}",
                settings.user,
            )
            if unit_name in ops.systemd_units.timers_enable_restic:
                out.timers.append(unit_name)

    if monitor_dir:
        _status_files(out, plan, settings, header, prefix, conf_dir, db_service, monitor_dir)
    return out


def _restic_range(volumes, service_ranges: dict[str, int], writers: dict[str, list[str]]) -> int | None:
    """The ID range of the services that write the backed-up volumes: restic runs in it."""
    ranges = set()
    for v in volumes:
        users = writers.get(v) or []
        ranges |= {service_ranges[u] for u in users if u in service_ranges}
    if len(ranges) > 1:
        raise ValueError(
            "ops.restic.data_volumes are written by services in different ID ranges "
            f"({', '.join(map(str, sorted(ranges)))}); restic can read only one range's files"
        )
    return min(ranges) if ranges else None


def _restic_mounts(volumes, config: ProjectConfig, settings: FcosSettings, bind_volumes) -> tuple[list[str], list[str], bool]:
    """(Volume= lines, read-only, the paths inside, whether any is on the data volume)."""
    ops = config.ops
    mounts, paths, on_data = [], [], False
    for i, v in enumerate(volumes):
        target = ops.restic.backup_path if i == 0 and ops.restic.backup_path else f"/backup/{v}"
        paths.append(target)
        if v in bind_volumes:
            mounts.append(f"Volume={settings.data_mount}/{v}:{target}:ro,z")
            on_data = True
        else:
            mounts.append(f"Volume={v}.volume:{target}:ro,z")
    return mounts, paths, on_data


def restore_spec(
    plan: BackupPlan,
    config: ProjectConfig,
    settings: FcosSettings,
    *,
    source: str | None,
    bind_volumes: tuple[str, ...],
    service_ranges: dict[str, int],
    writers: dict[str, list[str]],
) -> dict | None:
    """The manifest's ``restore``: the one-off containers that restore from read credentials,
    as ``[Container]`` lines (``podman_run_args`` reads them). None without read credentials."""
    from catalpa_tooling.fcos.settings import ID_RANGE_SIZE
    from catalpa_tooling.restic_files import RESTIC_IMAGE

    if not (plan.pgbackrest_read or plan.restic_read_lines):
        return None
    out: dict = {"from": source}
    if plan.pgbackrest_read:
        pg = config.ops.pgbackrest
        out["pgbackrest"] = [
            *(f"Secret={secret_name(k)},type=env,target={var}" for k, var in sorted(plan.pgbackrest_read.items())),
            # In write mode these come from the mounted pgBackRest drop-in and db's own lines.
            f"Environment={pgbackrest_env_var('repo1-type')}=s3",
            f"Environment={pgbackrest_env_var('pg1-path')}={pg.pg1_path}",
        ]
    if plan.restic_read_lines:
        volumes = plan.restic_volumes
        start = _restic_range(volumes, service_ranges, writers)
        mounts, _paths, _on_data = _restic_mounts(volumes, config, settings, bind_volumes)
        lines = [f"Image={qualify_image(RESTIC_IMAGE)}"]
        if start is not None:
            lines += [f"UIDMap=0:{start}:{ID_RANGE_SIZE}", f"GIDMap=0:{start}:{ID_RANGE_SIZE}"]
        lines += _restic_unit_secret_lines(plan.restic_read, plan.restic_read_lines)
        out["restic"] = lines + mounts
    return out


def _status_files(out, plan, settings, header, prefix, conf_dir, db_service, monitor_dir) -> None:
    from catalpa_tooling.restic_files import RESTIC_IMAGE

    parts = [
        "#!/bin/sh",
        header.rstrip("\n"),
        "# Backup status as JSON for the Zabbix agent, which only reads these files: it holds no",
        "# credentials and execs nothing. Each file is replaced only on success, so Zabbix should",
        "# also alert on the files' age.",
        "set -u",
        f"D={monitor_dir}",
        "rc=0",
    ]
    if plan.pgbackrest:
        parts += [
            "",
            f"if podman exec -u postgres {db_service} pgbackrest --output=json info > \"$D/.pgbackrest-info.json\"; then",
            '  mv "$D/.pgbackrest-info.json" "$D/pgbackrest-info.json"',
            "else",
            '  echo "backup-status: pgbackrest info failed" >&2',
            "  rc=1",
            "fi",
        ]
    if plan.restic_on:
        secrets = " ".join(
            "--secret " + line[len("Secret=") :] if line.startswith("Secret=") else "-e " + line[len("Environment=") :]
            for line in _restic_unit_secret_lines(plan.restic, plan.restic_lines)
        )
        parts += [
            "",
            "# --no-cache: listing snapshots is cheap, and the cache volume is restic's own range.",
            f"if podman run --rm {secrets} \\",
            f"    {qualify_image(RESTIC_IMAGE)} --no-cache --json snapshots > \"$D/.restic-snapshots.json\"; then",
            '  mv "$D/.restic-snapshots.json" "$D/restic-snapshots.json"',
            "else",
            '  echo "backup-status: restic snapshots failed" >&2',
            "  rc=1",
            "fi",
        ]
    parts += ["", "exit $rc"]
    script = f"{conf_dir}/backup-status.sh"
    out.files["backup/backup-status.sh"] = "\n".join(parts) + "\n"
    out.install.append(
        {"file": "backup/backup-status.sh", "dest": script, "owner": settings.user, "mode": "0755"}
    )
    service = f"{prefix}backup-status.service"
    timer = f"{prefix}backup-status.timer"
    for path, text in (
        (
            service,
            "[Unit]\nDescription=Write backup status for Zabbix\n"
            f"After={db_service}.service\n\n[Service]\nType=oneshot\nExecStart={script}\n",
        ),
        (
            timer,
            "# Hourly, so Zabbix sees WAL archiving between backups, and the files' age shows\n"
            "# whether this job runs.\n"
            "[Unit]\nDescription=Hourly backup status for Zabbix\n\n"
            "[Timer]\nOnCalendar=hourly\nRandomizedDelaySec=120\nPersistent=true\n\n"
            "[Install]\nWantedBy=timers.target\n",
        ),
    ):
        out.files[f"systemd/{path}"] = header + text
        out.install.append(
            {
                "file": f"systemd/{path}",
                "dest": f"{settings.user_unit_dir}/{path}",
                "owner": settings.user,
                "mode": "0644",
            }
        )
    out.timers.append(timer)
