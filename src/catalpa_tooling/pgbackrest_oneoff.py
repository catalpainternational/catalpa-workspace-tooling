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

This module is the one place that knows the helper's name, its flags, the opt-in marker and the
``db`` image's contract label (#391, docs/DB_IMAGE_CONTRACT.md); it
imports nothing from the conf-volume code, which imports it.
"""

from __future__ import annotations

import json
import sys

#: The db image's contract label, and the oldest contract this dk works with.
CONTRACT_LABEL = "io.catalpa.db.contract"
REQUIRED_CONTRACT = 1
CONTRACT_DOC = "docs/DB_IMAGE_CONTRACT.md#versioning-and-labels"

#: Contract label values already warned about in this process (``None``: no label).
_WARNED: set[str | None] = set()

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


def uses_helper(env: dict[str, str]) -> bool:
    """Whether dk's pgBackRest one-offs go through the helper: the project opted in AND the env is in
    write mode. Only then are the S3 key and secret mounted files. In read mode (``restore_from``,
    ``PGBR_S3_READ_*``) no secret is mounted and the read keys travel in the conf volume, and in mode
    ``none`` or on a credential conflict there is nothing to mount: those keep the conf-volume path,
    opted in or not. Use this, not ``opted_in``, for every behaviour decision."""
    if not opted_in(env):
        return False
    from catalpa_tooling.pgbackrest_volume_config import resolve_mode

    return resolve_mode(env) == "write"


def uses_read_variables(env: dict[str, str]) -> bool:
    """Whether dk's compose one-offs for this env get the pgBackRest settings as ``PGBACKREST_*``
    variables of the one-off container: the project opted in (its compose mounts no conf volume) AND
    the env is in read mode (``restore_from``, ``PGBR_S3_READ_*``; ``db`` itself never has the read
    keys). A project that did not opt in keeps the conf volume its compose mounts; mode ``none`` and a
    credential conflict keep their refusals. Use this, not ad hoc checks."""
    if not opted_in(env):
        return False
    from catalpa_tooling.pgbackrest_volume_config import resolve_mode

    return resolve_mode(env) == "read"


def conf_volume_unused(env: dict[str, str]) -> bool:
    """No conf volume is materialized, synced or described for this env: the helper path (write) or
    the variables path (read) of an opted-in project."""
    return uses_helper(env) or uses_read_variables(env)


def missing_helper_message(where: str) -> str:
    """``where``: what was checked, e.g. ``the image 'x'`` or ``the image of the `db` service``."""
    return (
        f"pgBackRest: {where} has no {HELPER_PATH} (contract v{HELPER_VERSION}). This "
        "project declares the pgBackRest S3 key and secret as compose secrets, so dk's one-off "
        "containers (which skip the image's entrypoint) get them through that helper, and the `db` "
        "image has to provide it (slice 6 of #149, the Bero base). The contract and a tested reference "
        f"script: {HELPER_DOC}. Until the image has it, remove the two secrets from the project's "
        "compose file to keep the conf-volume path."
    )


class PgbackrestHelperMissing(RuntimeError):
    """The ``db`` image has no (or an unsupported) ``pgbackrest-secret-conf``."""


class DbImageContractTooOld(RuntimeError):
    """The ``db`` image's contract label is older than this dk requires."""


def label_inspect_argv(runtime: str, image: str) -> list[str]:
    """``<docker|podman> image inspect IMAGE`` for the image's labels; starts no container."""
    return [runtime, "image", "inspect", image, "--format", "{{json .Config.Labels}}"]


def check_contract_label(where: str, returncode: int, stdout: str | bytes | None) -> None:
    """Judge the output of ``label_inspect_argv``.

    An image that could not be inspected says nothing. No label, or a value this dk does not know
    (newer, or not an integer), warns once per process. ``DbImageContractTooOld``: older than
    ``REQUIRED_CONTRACT``.
    """
    if returncode != 0:
        return
    try:
        labels = json.loads(stdout or "")
    except ValueError:
        return
    if labels is None:
        labels = {}
    if not isinstance(labels, dict):
        return
    value = labels.get(CONTRACT_LABEL)
    number = int(value) if isinstance(value, str) and value.isdecimal() else None
    if number == REQUIRED_CONTRACT:
        return
    if number is not None and number < REQUIRED_CONTRACT:
        raise DbImageContractTooOld(
            f"pgBackRest: {where} has {CONTRACT_LABEL}={value}, and this dk needs "
            f"{REQUIRED_CONTRACT} or newer. Update the `db` image: {CONTRACT_DOC}."
        )
    if value in _WARNED:
        return
    _WARNED.add(value)
    if value is None:
        found = f"has no {CONTRACT_LABEL} label"
    else:
        found = f"has {CONTRACT_LABEL}={value!r}, which this dk does not know (try a newer dk)"
    print(
        f"dk: warning: {where} {found}; only {HELPER_PATH} --version was checked. See {CONTRACT_DOC}.",
        file=sys.stderr,
    )


def version_argv(prefix: list[str], image: str) -> list[str]:
    """``<docker|podman> run --rm --entrypoint HELPER IMAGE --version``; ``prefix`` is the runtime
    and its platform options (``["docker", "run", "--rm", …]``)."""
    return [*prefix, "--entrypoint", HELPER_PATH, image, "--version"]


def version_is_supported(returncode: int, stdout: str | bytes | None) -> bool:
    text = stdout.decode(errors="replace") if isinstance(stdout, bytes) else (stdout or "")
    return returncode == 0 and text.strip() == HELPER_VERSION


def _exec_of_helper_failed(stderr: str | bytes | None) -> bool:
    """The container runtime's own message when it cannot start the helper as the entrypoint:
    ``exec: "/usr/local/bin/pgbackrest-secret-conf": stat …: no such file or directory`` (also
    ``permission denied`` / ``not found``). ``docker compose run`` reports that as exit 1 where
    ``docker run`` gives 127, so the message is what tells it from an unreachable daemon."""
    text = stderr.decode(errors="replace") if isinstance(stderr, bytes) else (stderr or "")
    low = text.lower()
    return f'exec: "{HELPER_PATH}"'.lower() in low and any(
        w in low for w in ("no such file", "not found", "permission denied", "not a directory")
    )


def classify_version_check(
    returncode: int, stdout: str | bytes | None, stderr: str | bytes | None = None
) -> str:
    """What a ``--version`` run says: ``"ok"``, ``"missing"`` (the image has no usable helper) or
    ``"error"`` (the check could not run, which says nothing about the image).

    Verified exit codes: 127 no such entrypoint, 126 not executable, 125 image missing or not
    pullable (``docker``/``podman`` itself failed), 1 unreachable daemon or ssh host (255 for ssh).
    Only 126/127, or exit 0 with something other than the supported version, mean unsupported.
    ``docker compose run`` exits 1 (not 127) when the entrypoint does not exist, so the runtime's
    ``exec: "<helper>": … no such file`` message also counts, and only that message.
    """
    if version_is_supported(returncode, stdout):
        return "ok"
    if returncode in (126, 127) or returncode == 0 or _exec_of_helper_failed(stderr):
        return "missing"
    return "error"


def check_failed_message(where: str, returncode: int, stderr: str | bytes | None) -> str:
    detail = stderr.decode(errors="replace") if isinstance(stderr, bytes) else (stderr or "")
    detail = detail.strip()[-300:]
    return (
        f"pgBackRest: could not check {where} for {HELPER_PATH} (exit {returncode}): "
        f"{detail or 'no error output'}. This says nothing about whether the helper is there: "
        "check the image, the container runtime and the connection to the Docker/Podman host."
    )


#: What the helper's own exit codes mean (contract v1).
HELPER_EXIT_MESSAGES = {
    64: "wrong arguments (usage)",
    65: "a secret file is missing, empty or unreadable, or a secret value contains a line break",
    66: "the conf file could not be written",
}


def describe_helper_exit(returncode: int) -> str | None:
    cause = HELPER_EXIT_MESSAGES.get(returncode)
    return f"{HELPER_PATH} exited {returncode}: {cause}" if cause else None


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


def compose_version_argv(compose_f_args: list[str], service: str) -> list[str]:
    """``docker compose run … --entrypoint HELPER SERVICE --version``: the same container the
    one-off uses (service, image and ``-f`` files), so it checks the image that will run."""
    return [
        "docker", "compose", *compose_f_args, "run", "--rm", "--no-deps", "-T",
        "--user", "root", "--entrypoint", HELPER_PATH, service, "--version",
    ]  # fmt: skip


def compose_read_run_argv(
    compose_f_args: list[str],
    service: str,
    variables: list[str],
    command: list[str],
    *,
    entrypoint: str = "pgbackrest",
) -> list[str]:
    """``docker compose run`` of the db service for a read-mode restore: ``-u postgres``, every
    variable as a **bare** ``-e NAME`` (compose reads the value from the client environment, so no
    value is in argv), ``--entrypoint pgbackrest`` (``sh`` for the WAL replay)."""
    out = [
        "docker", "compose", *compose_f_args, "run", "-T", "--rm", "--no-deps", "-u", "postgres",
    ]  # fmt: skip
    for name in variables:
        out += ["-e", name]
    return [*out, "--entrypoint", entrypoint, service, *command]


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


def replay_wal_script(source: str) -> str:
    """Shell for a read-mode restore one-off (compose and quadlet share it): after ``pgbackrest restore``,
    start a temporary PostgreSQL on the restored ``$PGBACKREST_PG1_PATH``, let it replay the source's WAL
    through the ``restore_command`` pgBackRest wrote (``archive-get``, which has the read settings because the
    one-off has them), wait until recovery is over (the recovery target action must be ``promote``), stop it
    cleanly and exit non-zero, with the temporary server stopped, if anything fails. ``db``'s own pgBackRest
    can't reach the source's repository, so ``db`` must start on a cluster that is already out of recovery.
    The server is not reachable (no listener) and does not archive. It stays alive only while this container
    does; a server that died during recovery fails the replay at once instead of waiting out the hour."""
    data = '"$PGBACKREST_PG1_PATH"'
    src = source.replace("'", "")
    return (
        f"echo 'Database: starting a temporary Postgres to replay {src}'\\''s WAL up to its latest "
        "transaction (read key; no connections, no archiving)…' >&2 && "
        f"pg_ctl -s -D {data} -o \"-c listen_addresses='' -c archive_mode=off\" -w -t 3600 start && "
        "{ n=0; until [ \"$(psql -X -At -U postgres -d postgres -c 'select pg_is_in_recovery()' 2>/dev/null)\" = f ]; do "
        f"pg_ctl -s -D {data} status >/dev/null || {{ echo 'The temporary Postgres exited during recovery.' >&2; exit 1; }}; "
        "n=$((n+1)); if [ $n -gt 720 ]; then echo 'Still in recovery after an hour: stopping.' >&2; "
        f"pg_ctl -D {data} -m fast -w stop; exit 1; fi; sleep 5; done; }} && "
        f"pg_ctl -s -D {data} -m fast -w stop && "
        f"echo 'Database: restored to {src}'\\''s latest transaction and opened for writes; the temporary Postgres is stopped.' >&2"
    )
