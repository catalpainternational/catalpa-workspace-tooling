"""pgBackRest settings as ``PGBACKREST_*`` variables for compose (#149 slice 1; docs/PGBACKREST_ENV.md).

A project opts in by declaring the two S3 credentials as compose ``secrets:`` sourced from
``PGBR_S3_WRITE_KEY`` and ``PGBR_S3_WRITE_SECRET`` (the credentials' own names, which dk already
has in the environment it runs compose with). Without those secrets in the resolved compose
config nothing here runs, and the conf-volume path (``materialize_configs``) is the only one.

For an opted-in project dk adds to that environment:

* the non-secret settings (bucket, region, endpoint, path, stanza, tuning) as ``PGBACKREST_<OPTION>``,
  which the project's ``db`` service lists as bare pass-through names. A name with no value stays
  unset in the container, and pgBackRest rejects an empty one, so nothing is added for a setting
  that has no value;
* nothing for the two secrets: ``PGBR_S3_WRITE_KEY`` / ``_SECRET`` already are the secrets' source
  variables, so the values reach the container only as files under ``/run/secrets``, never as
  ``PGBACKREST_REPO1_S3_KEY`` or ``_KEY_SECRET`` variables. When the env has no write credentials
  they are defined as empty, so ``up`` doesn't refuse (an empty source mounts no secret) and a
  plain no-backup env keeps working.

``PGBACKREST_PG1_PATH`` is left to the project's compose (``environment:`` with the image's PGDATA):
an entrypoint can't export it, and the design puts it there. Read mode (``restore_from``) is
unchanged: ``db`` gets no read keys.
"""

from __future__ import annotations

import sys

from catalpa_tooling.fcos.backups import PGBR_OPTION, pgbackrest_env_var
from catalpa_tooling.pgbackrest_volume_config import (
    PREFIX_READ,
    PREFIX_WRITE,
    conflict_error_message,
    resolve_mode,
)

#: The credentials that are secrets: write-credential suffix → the compose secret's source variable.
SECRET_SUFFIXES = ("KEY", "SECRET")
SECRET_SOURCES = {f"{PREFIX_WRITE}{s}": s for s in SECRET_SUFFIXES}
_REQUIRED = ("BUCKET", "REGION", "KEY", "SECRET", "REPO_PATH", "STANZA")

#: Tuning that has a value even when ``info.yaml`` says nothing, the same defaults
#: ``render_pgbackrest_ini`` and the quadlet render write today (so moving a project over doesn't
#: change its repository settings): process env name → (option, default, boolean).
_TUNING = (
    ("PGBR_REPO1_BUNDLE", "repo1-bundle", "y", True),
    ("PGBR_REPO1_BLOCK", "repo1-block", "y", True),
    ("PGBR_PROCESS_MAX", "process-max", "2", False),
    ("PGBR_ARCHIVE_ASYNC", "archive-async", "y", True),
    ("PGBR_REPO1_RETENTION_FULL_TYPE", "repo1-retention-full-type", "time", False),
    ("PGBR_COMPRESS_LEVEL", "compress-level", "3", False),
)
_RETENTION = ("PGBR_REPO1_RETENTION_FULL", "repo1-retention-full", "30")


def _text(env: dict[str, str], key: str) -> str:
    return str(env.get(key) or "").strip()


def _yn(raw: str, default: str) -> str:
    low = raw.lower()
    if low in ("y", "yes", "1", "true", "on"):
        return "y"
    if low in ("n", "no", "0", "false", "off"):
        return "n"
    return default


def declared_pgbackrest_sources(compose_config: dict, *, fold: bool = False) -> dict[str, list[str]]:
    """Write-credential name → every compose secret declared from it (``PGBR_S3_WRITE_KEY`` →
    ``[name, …]``). ``fold``: match the variable name ignoring case, as the quadlet render's
    mounts do (a rendered host's credentials are case-insensitive); compose is exact."""
    secrets = compose_config.get("secrets") or {}
    out: dict[str, list[str]] = {}
    for name, spec in sorted(secrets.items()):
        source = spec.get("environment") if isinstance(spec, dict) else None
        if not isinstance(source, str):
            continue
        source = source.upper() if fold else source
        if source in SECRET_SOURCES:
            out.setdefault(source, []).append(name)
    return out


def declares_pgbackrest_secrets(compose_config: dict) -> bool:
    """True when the resolved compose config has a secret sourced from a write-credential name:
    the project's opt-in."""
    return bool(declared_pgbackrest_sources(compose_config))


def pgbackrest_container_env(env: dict[str, str]) -> dict[str, str]:
    """The ``PGBACKREST_*`` variables for ``db`` from the env's write credentials and tuning.

    Empty unless the env is in write mode. Never holds a secret option, and never an empty value.
    """
    if resolve_mode(env) != "write":
        return {}
    return _container_options(env, PREFIX_WRITE, secrets=False)


def pgbackrest_read_env(env: dict[str, str]) -> dict[str, str]:
    """The ``PGBACKREST_*`` variables of a read-mode restore one-off (``restore_from``), from the
    ``PGBR_S3_READ_*`` credentials and the same tuning, **including the key and secret**.

    ``db`` never gets these. dk puts the values in the environment it runs ``docker compose`` with and
    names the variables with a bare ``-e NAME``, so no value is ever in argv. Empty unless the env is
    in read mode. The READ key and secret then sit in that transient container's environment (a
    read-only credential; the container is removed at exit), as the quadlet render's ``restore_spec``
    does for ``restore_from``.
    """
    if resolve_mode(env) != "read":
        return {}
    return _container_options(env, PREFIX_READ, secrets=True)


def _container_options(env: dict[str, str], prefix: str, *, secrets: bool) -> dict[str, str]:
    options: dict[str, str] = {"repo1-type": "s3"}
    for suffix, option in PGBR_OPTION.items():
        if suffix in SECRET_SUFFIXES and not secrets:
            continue
        options[option] = _text(env, f"{prefix}{suffix}")
    for name, option, default, boolean in _TUNING:
        raw = _text(env, name)
        options[option] = _yn(raw, default) if boolean and raw else (raw or default)
    # Only when asked for, as the volume config does (#250).
    if _yn(_text(env, "PGBR_START_FAST"), "n") == "y":
        options["start-fast"] = "y"
    name, option, default = _RETENTION
    options["repo1-retention-full"] = (
        _text(env, f"{prefix}RETENTION_FULL") or _text(env, name) or default
    )
    from catalpa_tooling.dc_backup.hosts import DC_BACKUP_CA_CONTAINER_PATH, dc_backup_ca_host_path

    if dc_backup_ca_host_path(env):
        options["repo1-storage-ca-file"] = DC_BACKUP_CA_CONTAINER_PATH
    return {pgbackrest_env_var(o): v for o, v in options.items() if v}


def problems(env: dict[str, str]) -> list[str]:
    """What stops the settings being complete (the conf-volume path reports the same)."""
    conflict = conflict_error_message(env)
    if conflict:
        return [conflict]
    if resolve_mode(env) != "write":
        return []
    missing = [f"{PREFIX_WRITE}{s}" for s in _REQUIRED if not _text(env, f"{PREFIX_WRITE}{s}")]
    return [f"pgBackRest: missing required env for write mode: {', '.join(missing)}"] if missing else []


def apply_pgbackrest_env(
    compose_config: dict, env_add: dict[str, str], *, db_service: str = "db"
) -> bool:
    """Add the opted-in project's ``PGBACKREST_*`` variables and secret sources to ``env_add``.

    Also marks the opt-in for dk's own one-offs (``pgbackrest_oneoff``): a flag, plus the file
    targets when the db service mounts the two secrets somewhere other than the helper's default.

    Returns whether the project opted in; when it didn't, ``env_add`` is untouched.
    """
    from catalpa_tooling import pgbackrest_oneoff as oneoff

    if not declares_pgbackrest_secrets(compose_config):
        # The marker is dk's to set: a value that came in from `info.yaml` `env:` or the shell
        # must not force the helper path on a project that did not opt in.
        for stale in (oneoff.OPT_IN_ENV, oneoff.KEY_FILE_ENV, oneoff.SECRET_FILE_ENV):
            env_add.pop(stale, None)
        return False

    env_add[oneoff.OPT_IN_ENV] = "1"
    key_file, secret_file = oneoff.compose_secret_targets(compose_config, db_service)
    for var, target, default in (
        (oneoff.KEY_FILE_ENV, key_file, oneoff.DEFAULT_KEY_FILE),
        (oneoff.SECRET_FILE_ENV, secret_file, oneoff.DEFAULT_SECRET_FILE),
    ):
        if target != default:
            env_add[var] = target
    if problems(env_add):
        # Incomplete write configuration: nothing of it reaches the container. The commands that
        # start or change the stack refuse (``refuse_incomplete_write_config``, `check` reports it);
        # this function runs for every command (`ps`, `logs`, `exec`…), so it must not raise.
        # Exporting the stanza and bucket without credentials would make the db image switch WAL
        # archiving on with credentials that do not exist, and pg_wal would grow until the disk is full.
        print(incomplete_write_config_message(env_add), file=sys.stderr)
    else:
        env_add.update(pgbackrest_container_env(env_add))
    for source in SECRET_SOURCES:
        env_add.setdefault(source, "")
    return True


# --- what dk refuses for an opted-in project (docs/PGBACKREST_ENV.md, "What dk checks") ---------

#: Where the old mechanism mounted its pgBackRest drop-in volume, and the Postgres one.
OLD_PGBACKREST_CONF_TARGET = "/etc/pgbackrest/conf.d"
OLD_POSTGRES_CONF_TARGET = "/etc/postgresql/conf.d"
#: The compose volume keys of the two conf volumes (``materialize_configs``' ``compose_volume_key``).
OLD_CONF_VOLUME_KEYS = ("postgres_conf", "pgbackrest_conf")


def incomplete_write_config(env: dict[str, str]) -> list[str]:
    """What stops an opted-in project's write configuration being complete; ``[]`` for a project that
    did not opt in, for read mode, mode ``none`` and a complete write configuration."""
    from catalpa_tooling import pgbackrest_oneoff as oneoff

    return problems(env) if oneoff.opted_in(env) else []


def incomplete_write_config_message(env: dict[str, str]) -> str:
    return "\n".join(
        [
            *problems(env),
            "pgBackRest: this project keeps the S3 key and secret as compose secrets, and they come from "
            "these settings, so without them no secret file is mounted. dk exports none of the "
            "PGBACKREST_* settings either: the db image would otherwise turn WAL archiving on with "
            "credentials that do not exist, and pg_wal would grow until the disk is full. Add the missing "
            "PGBR_S3_WRITE_* values (credentials.yaml, or the env's settings), or remove every "
            "PGBR_S3_WRITE_* value to run without backups.",
        ]
    )


def refuse_incomplete_write_config(env: dict[str, str], *, what: str = "") -> int:
    """0 to go ahead; 1 after printing why an opted-in project's incomplete write configuration stops
    ``what`` (the command, for the message). Nothing is printed for any other project."""
    if not incomplete_write_config(env):
        return 0
    # The explanation (`incomplete_write_config_message`) was printed where dk built this env.
    print("\n".join(problems(env)), file=sys.stderr)
    print(f"{what + ': ' if what else ''}refused, nothing was started or changed.", file=sys.stderr)
    return 1


_OLD_CONF_CAUSES = (
    "The old 50-managed.conf holds repo1-s3-key, and the entrypoint's new drop-in sets it too, so pgBackRest "
    "fails with `ERROR: [031]: option 'repo1-s3-key' cannot be set multiple times`: archive-push, backup and "
    "restore all fail while the container looks healthy and WAL piles up. Likely causes: the overlay that drops "
    "the conf volumes (`volumes: !override`) is listed BEFORE the base compose file (in `include:` or `-f` it "
    "must come after it; with `include:` put both under one `path:` list, the base first), or the Compose is too "
    "old to know `!override` (2.24 or newer). Fix the order or the Compose, check with `docker compose config "
    "--format json`, and run again."
)


def old_conf_mount_findings(
    compose_config: dict, db_service: str, *, volume_names: tuple[str, ...] = ()
) -> tuple[list[str], list[str]]:
    """``(errors, warnings)`` for the old pgBackRest conf mounts of an opted-in project's ``db``
    service in the resolved compose config (``docker compose config --format json``, which lists a
    service's volumes as objects with ``source`` / ``target`` / ``type``).

    Error: a mount at ``/etc/pgbackrest/conf.d``, or of one of the two conf volumes (by compose key,
    by the volume's ``name:`` or by ``volume_names``, the project's docker names). Warning: a mount at
    ``/etc/postgresql/conf.d`` that is not one of those: a project may keep its own Postgres settings
    there.
    """
    db = (compose_config.get("services") or {}).get(db_service) or {}
    declared = compose_config.get("volumes") or {}
    old_names = set(OLD_CONF_VOLUME_KEYS) | set(volume_names)
    errors: list[str] = []
    warnings: list[str] = []
    for mount in db.get("volumes") or []:
        if not isinstance(mount, dict):  # `config --format json` normalises, but never trust it
            continue
        source, target = str(mount.get("source") or ""), str(mount.get("target") or "").rstrip("/")
        spec = declared.get(source) if source else None
        source_name = str(spec.get("name") or "") if isinstance(spec, dict) else ""
        old_volume = bool(source) and (source in old_names or source_name in old_names)
        shown = f"{source or mount.get('type') or '?'} -> {target}"
        if target == OLD_PGBACKREST_CONF_TARGET or old_volume:
            errors.append(f"service `{db_service}` still mounts the old pgBackRest conf volume ({shown}).")
        elif target == OLD_POSTGRES_CONF_TARGET:
            warnings.append(
                f"service `{db_service}` mounts {shown}. That is where the old mechanism put the archive "
                "drop-in; an opted-in project no longer gets it. Ignore this if the mount is the project's "
                "own Postgres settings."
            )
    if errors:
        errors[-1] += "\n" + _OLD_CONF_CAUSES
    return errors, warnings


def _declared_compose_config(config, compose_file: str, env: dict[str, str], *, quiet: bool = False) -> dict:
    """The compose file as declared (``config --no-interpolate``): the opt-in needs only the
    secrets' literal source names, so a variable that isn't resolved yet can't hide it."""
    import json
    import os

    from catalpa_tooling.run_cmd import run as run_cmd

    proc = run_cmd(
        ["docker", "compose", "-f", compose_file, "config", "--no-interpolate", "--format", "json"],
        cwd=config.repo_root,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
        print_cmd=False,
    )
    if proc.returncode == 0:
        try:
            return json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            pass
    if quiet:
        return {}
    print(
        f"pgBackRest: could not read {compose_file} (`docker compose config --no-interpolate` failed), "
        "so dk cannot tell whether this project keeps the S3 key and secret as compose secrets. It is "
        "treated as NOT opted in (the conf-volume path, which writes the S3 key into a volume). "
        "Fix the compose file and run again if the project is opted in.",
        file=sys.stderr,
    )
    return {}


def apply_pgbackrest_env_from_compose(config, compose_file: str, env_add: dict[str, str]) -> bool:
    """``apply_pgbackrest_env`` for the compose file dk is about to run.

    Called once, where a deploy context's env is built (``load_managed_deploy_context``), so every
    path that runs compose from a context (``dk <env>``, db restore, transfer, smoke, worktrees)
    sees the same variables and secret sources. A compose file that doesn't resolve opts out.
    """
    if not compose_file:
        return False
    return apply_pgbackrest_env(
        _declared_compose_config(config, compose_file, env_add), env_add, db_service=_db_service_name(config)
    )


def _db_service_name(config) -> str:
    try:
        return config.stack_service("db") if config.has_stack else "db"
    except Exception:  # a project with no stack.services.db: the compose default
        return "db"


def optin_guard_problems(
    config, compose_file: str, env: dict[str, str], *, check_opt_in: bool = False, explain: bool = True
) -> tuple[list[str], list[str]]:
    """``(errors, warnings)`` for an opted-in project about to start or change its stack: an
    incomplete write configuration, and the old conf volume still mounted by ``db``.

    ``check_opt_in``: decide the opt-in from the compose file (for callers whose ``env`` was not built
    by ``apply_pgbackrest_env``, e.g. credential markers); otherwise the marker ``apply_pgbackrest_env``
    set. ``explain=False``: only the missing values for an incomplete write configuration (the caller's
    env was built by ``apply_pgbackrest_env``, which already printed the explanation). Costs one ``docker compose config`` for an opted-in project, nothing for any other.
    """
    from catalpa_tooling import pgbackrest_oneoff as oneoff

    if not compose_file or not (check_opt_in or oneoff.opted_in(env)):
        return [], []
    declared = _declared_compose_config(config, compose_file, env, quiet=True)
    if not declares_pgbackrest_secrets(declared):
        return [], []
    errors = problems(env)
    if errors and explain:
        errors = [incomplete_write_config_message(env)]
    try:
        from catalpa_tooling.stack_volumes import volume_names

        names = volume_names(env, config=config)
    except Exception:  # no project name to derive them from: the compose keys still match
        names = ()
    mount_errors, warnings = old_conf_mount_findings(declared, _db_service_name(config), volume_names=names)
    return [*errors, *mount_errors], warnings


def optin_preflight(config, compose_file: str, env: dict[str, str], *, what: str = "up") -> int:
    """0 to go ahead, 1 after printing why an opted-in project may not ``what`` (before anything is
    started). Warnings are printed and do not stop it. A project that did not opt in is unaffected."""
    errors, warnings = optin_guard_problems(config, compose_file, env, explain=False)
    for w in warnings:
        print(f"Warning: {w}", file=sys.stderr)
    if not errors:
        return 0
    for e in errors:
        print(e, file=sys.stderr)
    print(f"{what}: refused, nothing was started or changed.", file=sys.stderr)
    return 1
