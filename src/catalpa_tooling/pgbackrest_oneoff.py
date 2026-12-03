"""One-off containers get pgBackRest's S3 credentials through the image helper (#149 slice 2a).

A project that opted in to pgBackRest-secrets-as-files (``pgbackrest_env.py``) mounts the S3 key and
secret as files and has no pgBackRest conf volume. A one-off container dk starts with
``--entrypoint …`` skips the image's entrypoint, so it would have no credentials. The ``db`` image
therefore provides ``/usr/local/bin/pgbackrest-secret-conf`` (contract v1, docs/PGBACKREST_ENV.md,
"One-off containers: the pgbackrest-secret-conf helper"), and dk runs every such one-off as

    <runtime> run … --entrypoint /usr/local/bin/pgbackrest-secret-conf … IMAGE [--key-file …]
        [--secret-file …] --user postgres -- pgbackrest …

as root (the secret files may be root-only); the helper writes the 0600 conf file and drops to
``postgres``. No secret is ever in an argument or an environment variable here: only file paths.

This module is the one place that knows the helper's name, its flags and the opt-in marker; it
imports nothing from the conf-volume code, which imports it.
"""

from __future__ import annotations

HELPER_PATH = "/usr/local/bin/pgbackrest-secret-conf"
HELPER_VERSION = "1"
HELPER_DOC = "docs/PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1"

#: Where the helper looks without ``--key-file`` / ``--secret-file`` (the secret names of the
#: compose example in docs/PGBACKREST_ENV.md).
DEFAULT_KEY_FILE = "/run/secrets/pgbackrest_s3_key"
DEFAULT_SECRET_FILE = "/run/secrets/pgbackrest_s3_key_secret"

#: The opt-in as dk's process environment carries it, set once where a deploy context's env is
#: built (``pgbackrest_env.apply_pgbackrest_env``). Compose passes a variable to a container only
#: when the service lists it, so these never reach one. Values are paths, never secrets.
OPT_IN_ENV = "DK_PGBACKREST_SECRETS_AS_FILES"
KEY_FILE_ENV = "DK_PGBACKREST_KEY_FILE"
SECRET_FILE_ENV = "DK_PGBACKREST_SECRET_FILE"


def opted_in(env: dict[str, str]) -> bool:
    """True when the project declared the two S3 credentials as compose secrets."""
    return str(env.get(OPT_IN_ENV) or "") == "1"


def missing_helper_message(image: str) -> str:
    return (
        f"pgBackRest: the image {image!r} has no {HELPER_PATH} (contract v{HELPER_VERSION}). This "
        "project declares the pgBackRest S3 key and secret as compose secrets, so dk's one-off "
        "containers (which skip the image's entrypoint) get them through that helper, and the `db` "
        "image has to provide it (slice 6 of #149, the Bero base). The contract and a tested reference "
        f"script: {HELPER_DOC}. Until the image has it, remove the two secrets from the project's "
        "compose file to keep the conf-volume path."
    )


class PgbackrestHelperMissing(RuntimeError):
    """The ``db`` image has no (or an unsupported) ``pgbackrest-secret-conf``."""


def version_argv(prefix: list[str], image: str) -> list[str]:
    """``<docker|podman> run --rm --entrypoint HELPER IMAGE --version``; ``prefix`` is the runtime
    and its platform options (``["docker", "run", "--rm", …]``)."""
    return [*prefix, "--entrypoint", HELPER_PATH, image, "--version"]


def version_is_supported(returncode: int, stdout: str | bytes | None) -> bool:
    text = stdout.decode(errors="replace") if isinstance(stdout, bytes) else (stdout or "")
    return returncode == 0 and text.strip() == HELPER_VERSION


def file_flags(key_file: str | None, secret_file: str | None) -> list[str]:
    """``--key-file`` / ``--secret-file`` for the targets that aren't the helper's defaults."""
    flags: list[str] = []
    if key_file and key_file != DEFAULT_KEY_FILE:
        flags += ["--key-file", key_file]
    if secret_file and secret_file != DEFAULT_SECRET_FILE:
        flags += ["--secret-file", secret_file]
    return flags


def env_file_flags(env: dict[str, str]) -> list[str]:
    return file_flags(env.get(KEY_FILE_ENV), env.get(SECRET_FILE_ENV))


def helper_command(flags: list[str], command: list[str]) -> list[str]:
    """What follows the image: the helper's flags, then ``--user postgres -- COMMAND…``."""
    return [*flags, "--user", "postgres", "--", *command]


def _target(entry: dict | str) -> str:
    if isinstance(entry, str):
        return f"/run/secrets/{entry}"
    target = str(entry.get("target") or "") or f"/run/secrets/{entry.get('source')}"
    # Compose reads a relative target as a name under /run/secrets.
    return target if target.startswith("/") else f"/run/secrets/{target}"


def compose_secret_targets(resolved: dict, db_service: str) -> tuple[str, str]:
    """Where the db service mounts the two S3 credentials: ``(key file, secret file)``.

    ``resolved`` is the compose config as JSON. A secret is the S3 key or secret when it is
    sourced from ``PGBR_S3_WRITE_KEY`` or ``PGBR_S3_WRITE_SECRET``; a secret the service doesn't
    list has no target, and the helper's default then applies (the render of a quadlet host and
    ``check`` refuse that case; compose runs a service with none of them).
    """
    from catalpa_tooling.pgbackrest_env import SECRET_SOURCES, declared_pgbackrest_sources

    declared = declared_pgbackrest_sources(resolved)
    listed = ((resolved.get("services") or {}).get(db_service) or {}).get("secrets") or []
    out = {"KEY": DEFAULT_KEY_FILE, "SECRET": DEFAULT_SECRET_FILE}
    for source, suffix in SECRET_SOURCES.items():
        names = declared.get(source) or []
        for entry in listed:
            name = entry if isinstance(entry, str) else entry.get("source")
            if name in names:
                out[suffix] = _target(entry)
                break
    return out["KEY"], out["SECRET"]


def quadlet_secret_targets(quadlet: str) -> tuple[str, str]:
    """The same from a rendered ``db.container``: its ``Secret=pgbr_s3_write_key|secret,type=mount``
    lines (Podman names the secret after the credential, lower case)."""
    out = {"pgbr_s3_write_key": DEFAULT_KEY_FILE, "pgbr_s3_write_secret": DEFAULT_SECRET_FILE}
    for line in quadlet.splitlines():
        line = line.strip()
        if not line.startswith("Secret="):
            continue
        name, *options = line.removeprefix("Secret=").split(",")
        if name not in out:
            continue
        settings = dict(o.split("=", 1) for o in options if "=" in o)
        if settings.get("type") == "mount":
            out[name] = settings.get("target") or f"/run/secrets/{name}"
    return out["pgbr_s3_write_key"], out["pgbr_s3_write_secret"]


def compose_run_argv(
    compose_f_args: list[str],
    service: str,
    flags: list[str],
    command: list[str],
    *,
    stdin: bool = False,
) -> list[str]:
    """``docker compose run`` of the db service, through the helper, as root.

    The container is the db service's own: its secrets, ``PGBACKREST_*`` environment, volumes and
    network, with no conf volume added. ``--user root`` because the service may set a user that
    can't read root-only secret files; the helper then drops to ``postgres`` for ``command``.
    """
    return [
        "docker", "compose", *compose_f_args, "run", "--rm", "--no-deps",
        *([] if stdin else ["-T"]),
        "--user", "root", "--entrypoint", HELPER_PATH, service,
        *helper_command(flags, command),
    ]  # fmt: skip


def podman_run_argv(run_args: list[str], flags: list[str], command: list[str]) -> list[str]:
    """``podman run`` of a one-off like the db unit (``podman_run_args`` output, which ends with
    the image), through the helper as root. ``--user root`` goes after the unit's own options so a
    ``User=`` line can't keep the helper from reading root-only secret files."""
    *options, image = run_args
    return [
        "podman", "run", "--rm", *options, "--user", "root", "--entrypoint", HELPER_PATH, image,
        *helper_command(flags, command),
    ]  # fmt: skip
