"""Generic named-volume and docker helpers for the compose stack (names, ensure, remove).

Split out of ``pgbackrest_volume_config`` (issue #149, slice 2-pre) so the pgBackRest
conf-volume code there can be removed later without touching these.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from collections.abc import Sequence

from catalpa_tooling.config import ProjectConfig, ops_or_default
from catalpa_tooling.run_cmd import format_shell_command, run as run_cmd
from catalpa_tooling.storage_config import CADDY_DATA_VOLUME_KEY
from catalpa_tooling.systemd_remote_install import parse_docker_host_to_ssh_target


def _compose_project_name(env: dict[str, str], config: ProjectConfig | None) -> str:
    project = (env.get("COMPOSE_PROJECT_NAME") or "").strip()
    if project:
        return project
    if config is None:
        from catalpa_tooling.config import ProjectConfigError

        raise ProjectConfigError(
            "COMPOSE_PROJECT_NAME is unset; pass ProjectConfig or set COMPOSE_PROJECT_NAME in env"
        )
    return config.stack.compose_project_default


def volume_names(env: dict[str, str], *, config: ProjectConfig | None = None) -> tuple[str, str]:
    """Docker volume names for postgres_conf and pgbackrest_conf (same as compose.yml ``name:``)."""
    project = _compose_project_name(env, config)
    return (f"{project}_postgres_conf", f"{project}_pgbackrest_conf")


def _postgres_data_volume_key(config: ProjectConfig | None) -> str:
    if config is not None:
        return ops_or_default(config).pgbackrest.data_volume
    return "postgres_data"


def postgres_data_volume_name(env: dict[str, str], *, config: ProjectConfig | None = None) -> str:
    """Docker volume name for the compose PGDATA volume (``{project}_{data_volume}``)."""
    project = _compose_project_name(env, config)
    return f"{project}_{_postgres_data_volume_key(config)}"


def django_media_volume_name(env: dict[str, str], *, config: ProjectConfig | None = None) -> str:
    """Docker volume name for the restic backup target (``{project}_{ops.restic.data_volume}``)."""
    from catalpa_tooling.restic_files import restic_data_volume_key

    project = _compose_project_name(env, config)
    vol_key = restic_data_volume_key(config)
    return f"{project}_{vol_key}"


def caddy_data_volume_name(env: dict[str, str], *, config: ProjectConfig | None = None) -> str:
    """Docker volume name for ``caddy_data`` (same as compose.yml ``name:``)."""
    project = _compose_project_name(env, config)
    return f"{project}_caddy_data"


def stack_volume_docker_name(
    env: dict[str, str],
    volume_key: str,
    *,
    config: ProjectConfig | None = None,
) -> str:
    """Docker volume name for a bindable compose volume key."""
    if config is not None:
        if volume_key == ops_or_default(config).pgbackrest.data_volume:
            return postgres_data_volume_name(env, config=config)
        if volume_key == ops_or_default(config).restic.data_volume:
            return django_media_volume_name(env, config=config)
    if volume_key == CADDY_DATA_VOLUME_KEY:
        return caddy_data_volume_name(env, config=config)
    if volume_key == "postgres_data":
        return postgres_data_volume_name(env, config=config)
    if volume_key == "django_media":
        return django_media_volume_name(env, config=config)
    project = _compose_project_name(env, config)
    return f"{project}_{volume_key}"


_COMPOSE_PROJECT_LABEL = "com.docker.compose.project"


_COMPOSE_VOLUME_LABEL = "com.docker.compose.volume"


def _compose_volume_create_label_args(
    compose_project: str,
    compose_volume_key: str,
) -> list[str]:
    """Docker CLI args so Compose recognizes a pre-created named volume as its own."""
    project = compose_project.strip()
    key = compose_volume_key.strip()
    if not project or not key:
        return []
    return [
        "--label",
        f"{_COMPOSE_PROJECT_LABEL}={project}",
        "--label",
        f"{_COMPOSE_VOLUME_LABEL}={key}",
    ]


def _extra_data_volume_keys(config: ProjectConfig | None) -> tuple[str, ...]:
    """``ops.restic.data_volumes`` after the primary media volume (issue #185)."""
    if config is None or config.ops_optional is None:
        return ()
    primary = ops_or_default(config).restic.data_volume
    return tuple(k for k in config.ops.restic.extra_volumes if k != primary)


def _extra_data_volumes_with_compose_keys(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[tuple[str, str], ...]:
    """``(docker_volume_name, compose_volume_key)`` for each non-primary ``data_volumes`` entry."""
    project = _compose_project_name(env, config)
    return tuple((f"{project}_{key}", key) for key in _extra_data_volume_keys(config))


def _seed_volume_names(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[str, ...]:
    """Docker names of the ``worktree.seed_volumes`` (issue #185)."""
    if config is None:
        return ()
    project = _compose_project_name(env, config)
    return tuple(f"{project}_{key}" for key in config.worktree.seed_volumes)


def _stack_volumes_with_compose_keys(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[tuple[str, str], ...]:
    """``(docker_volume_name, compose_volume_key)`` pairs for stack volume ensure.

    Every ``ops.restic.data_volumes`` entry is listed, not only the primary media volume
    (issue #185): a project may mark each of them ``external: true``.
    """
    pg_conf, pgb_conf = volume_names(env, config=config)
    pg_data_key = _postgres_data_volume_key(config)
    media_key = ops_or_default(config).restic.data_volume if config else "django_media"
    return (
        (postgres_data_volume_name(env, config=config), pg_data_key),
        (django_media_volume_name(env, config=config), media_key),
        *_extra_data_volumes_with_compose_keys(env, config=config),
        (caddy_data_volume_name(env, config=config), CADDY_DATA_VOLUME_KEY),
        (pg_conf, "postgres_conf"),
        (pgb_conf, "pgbackrest_conf"),
    )


def _db_volumes_with_compose_keys(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[tuple[str, str], ...]:
    """``(docker_volume_name, compose_volume_key)`` for volumes mounted by ``db``."""
    pg_conf, pgb_conf = volume_names(env, config=config)
    pg_data_key = _postgres_data_volume_key(config)
    return (
        (postgres_data_volume_name(env, config=config), pg_data_key),
        (pg_conf, "postgres_conf"),
        (pgb_conf, "pgbackrest_conf"),
    )


def _volume_bind_host_path(inspect_entry: dict) -> str | None:
    """Host path when the volume uses local driver bind opts; else ``None``."""
    opts = inspect_entry.get("Options")
    if not isinstance(opts, dict):
        return None
    if str(opts.get("o") or "").strip().lower() != "bind":
        return None
    device = str(opts.get("device") or "").strip()
    if not device:
        return None
    return device.rstrip("/")


def _ssh_target_from_docker_env(docker_env: dict[str, str]) -> str | None:
    host = str(docker_env.get("DOCKER_HOST") or "").strip()
    if not host:
        return None
    try:
        return parse_docker_host_to_ssh_target(host)
    except ValueError:
        return None


def _verify_host_path_on_deploy_host(
    path: str,
    docker_env: dict[str, str],
    *,
    create: bool = False,
    label: str = "storage",
) -> None:
    """Ensure ``path`` exists (and is writable) on the machine running the Docker daemon."""
    norm = path.rstrip("/") or "/"
    q = shlex.quote(norm)
    if create:
        script = f"mkdir -p {q}"
        ssh_target = _ssh_target_from_docker_env(docker_env)
        if ssh_target:
            cmd = ["ssh", ssh_target, script]
        else:
            cmd = ["/bin/sh", "-c", script]
        print(f"$ {format_shell_command(cmd)}", file=sys.stderr)
        run_cmd(cmd, check=True, print_cmd=False)
    check_script = f"test -d {q} && test -w {q}"
    ssh_target = _ssh_target_from_docker_env(docker_env)
    if ssh_target:
        cmd = ["ssh", ssh_target, check_script]
    else:
        cmd = ["/bin/sh", "-c", check_script]
    print(f"$ {format_shell_command(cmd)}", file=sys.stderr)
    r = run_cmd(cmd, check=False, print_cmd=False)
    if r.returncode != 0:
        if create:
            hint = f"Host path {norm!r} is not a writable directory after mkdir."
        else:
            hint = (
                f"Host path {norm!r} is missing or not writable on the deploy host. "
                "Mount storage externally or run `dk <env> storage ensure` with a "
                "`digitalocean` block to provision and mount a block volume."
            )
        print(f"{label}: {hint}", file=sys.stderr)
        raise subprocess.CalledProcessError(r.returncode, cmd)


def _ensure_volume(
    name: str,
    docker_env: dict[str, str],
    *,
    host_path: str | None = None,
    create_host_path: bool = False,
    label: str = "ensure_volumes",
    compose_project: str | None = None,
    compose_volume_key: str | None = None,
    extra_create_args: Sequence[str] = (),
) -> None:
    """Create ``name`` if missing. ``extra_create_args`` (``--driver``, ``--opt``, ``--label``)
    go on a plain create only; a host-bind create sets its own driver options."""
    norm_host = (host_path or "").strip().rstrip("/") if host_path else None
    compose_labels = _compose_volume_create_label_args(
        compose_project or "",
        compose_volume_key or "",
    )
    if norm_host:
        _verify_host_path_on_deploy_host(
            norm_host,
            docker_env,
            create=create_host_path,
            label=label,
        )

    r = run_cmd(
        ["docker", "volume", "inspect", name],
        env=docker_env,
        capture_output=True,
        text=True,
        check=False,
        print_cmd=False,
    )
    if r.returncode == 0:
        if norm_host:
            try:
                payload = json.loads(r.stdout or "[]")
            except json.JSONDecodeError:
                payload = []
            if isinstance(payload, list) and payload and isinstance(payload[0], dict):
                existing = _volume_bind_host_path(payload[0])
                if existing is None:
                    print(
                        f"{label}: Docker volume {name!r} exists without a host bind mount. "
                        "Stop the stack, back up data, `docker volume rm` the volume, "
                        "ensure the host mount path exists, then re-run `ensure_volumes`.",
                        file=sys.stderr,
                    )
                    raise subprocess.CalledProcessError(1, ["docker", "volume", "inspect", name])
                if existing != norm_host:
                    print(
                        f"{label}: Docker volume {name!r} is bound to {existing!r}, "
                        f"but info.yaml requests {norm_host!r}. "
                        "Migrate data manually or align info.yaml with the existing bind target.",
                        file=sys.stderr,
                    )
                    raise subprocess.CalledProcessError(1, ["docker", "volume", "inspect", name])
        return

    if norm_host:
        run_cmd(
            [
                "docker",
                "volume",
                "create",
                "--driver",
                "local",
                "--opt",
                "type=none",
                "--opt",
                f"device={norm_host}",
                "--opt",
                "o=bind",
                *compose_labels,
                name,
            ],
            env=docker_env,
            check=True,
        )
    else:
        run_cmd(
            ["docker", "volume", "create", *extra_create_args, *compose_labels, name],
            env=docker_env,
            check=True,
        )


def external_stack_volume_names(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[str, ...]:
    """Named volumes of the stack's namespace, for removing the whole of it.

    The five stack volumes, then every other ``ops.restic.data_volumes`` entry and every
    ``worktree.seed_volumes`` entry (issue #185), without duplicates. Absent volumes are
    harmless to the callers (removal skips them).
    """
    pg, pgb = volume_names(env, config=config)
    return tuple(
        dict.fromkeys(
            (
                postgres_data_volume_name(env, config=config),
                django_media_volume_name(env, config=config),
                caddy_data_volume_name(env, config=config),
                pg,
                pgb,
                *(n for n, _k in _extra_data_volumes_with_compose_keys(env, config=config)),
                *_seed_volume_names(env, config=config),
            )
        )
    )


def wipe_data_volume_names(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[str, ...]:
    """Volumes ``dk <env> wipe`` removes: PGDATA and every ``ops.restic.data_volumes`` entry."""
    return (
        postgres_data_volume_name(env, config=config),
        django_media_volume_name(env, config=config),
        *(n for n, _k in _extra_data_volumes_with_compose_keys(env, config=config)),
    )


def ensure_external_stack_volumes(
    env: dict[str, str],
    *,
    dry_run: bool = False,
    config: ProjectConfig | None = None,
    volume_hosts: dict[str, str] | None = None,
    create_host_paths: dict[str, bool] | None = None,
) -> int:
    """Create stack external volumes if missing (``docker volume create``). Idempotent.

    Uses the same ``DOCKER_HOST`` (if any) as ``docker compose`` for this deploy.
    ``volume_hosts`` maps compose volume keys (e.g. ``django_media``) to host mount paths
    for local-driver bind named volumes.
    """
    volume_hosts = volume_hosts or {}
    create_host_paths = create_host_paths or {}
    volumes = _stack_volumes_with_compose_keys(env, config=config)
    names = tuple(name for name, _ in volumes)
    name_to_host: dict[str, str] = {}
    name_to_create: dict[str, bool] = {}
    name_to_key = dict(volumes)
    for key, host_path in volume_hosts.items():
        vol_name = stack_volume_docker_name(env, key, config=config)
        name_to_host[vol_name] = host_path
        name_to_create[vol_name] = bool(create_host_paths.get(key))

    if dry_run:
        parts = list(names)
        if name_to_host:
            bind_desc = ", ".join(
                f"{n}→{name_to_host[n]!r}" for n in names if n in name_to_host
            )
            print(
                "ensure_volumes (dry-run): would create missing volumes: "
                + ", ".join(parts)
                + (f"; host binds: {bind_desc}" if bind_desc else ""),
                file=sys.stderr,
            )
        else:
            print(
                "ensure_volumes (dry-run): would create missing volumes: " + ", ".join(parts),
                file=sys.stderr,
            )
        return 0
    docker_env = _docker_env_for_remote(env)
    compose_project = _compose_project_name(env, config)
    for n in names:
        try:
            _ensure_volume(
                n,
                docker_env,
                host_path=name_to_host.get(n),
                create_host_path=name_to_create.get(n, False),
                label="ensure_volumes",
                compose_project=compose_project,
                compose_volume_key=name_to_key[n],
            )
        except subprocess.CalledProcessError as e:
            print(f"ensure_volumes: docker volume failed for {n!r}: {e}", file=sys.stderr)
            return 1
    print("ensure_volumes: ok " + ", ".join(names), file=sys.stderr)
    return 0


def db_compose_volume_names(
    env: dict[str, str], *, config: ProjectConfig | None = None
) -> tuple[str, ...]:
    """External volumes mounted by the compose ``db`` service (PGDATA + pgBackRest conf)."""
    pg_conf, pgb_conf = volume_names(env, config=config)
    return (
        postgres_data_volume_name(env, config=config),
        pg_conf,
        pgb_conf,
    )


def ensure_db_compose_volumes(
    env: dict[str, str],
    *,
    config: ProjectConfig | None = None,
    volume_hosts: dict[str, str] | None = None,
    create_host_paths: dict[str, bool] | None = None,
) -> int:
    """Create external volumes the ``db`` service mounts if missing (``docker volume create``).

    Idempotent. Used before ``docker compose up -d db`` when external volumes are declared in
    compose.yml (same ``DOCKER_HOST`` as other deploy volume ops).
    """
    volume_hosts = volume_hosts or {}
    create_host_paths = create_host_paths or {}
    docker_env = _docker_env_for_remote(env)
    pg_data_key = ops_or_default(config).pgbackrest.data_volume if config else "postgres_data"
    compose_project = _compose_project_name(env, config)
    for name, volume_key in _db_volumes_with_compose_keys(env, config=config):
        host_path = None
        create_host = False
        if volume_key == pg_data_key:
            host_path = volume_hosts.get(pg_data_key)
            create_host = bool(create_host_paths.get(pg_data_key))
        try:
            _ensure_volume(
                name,
                docker_env,
                host_path=host_path,
                create_host_path=create_host,
                label="ensure_db_volumes",
                compose_project=compose_project,
                compose_volume_key=volume_key,
            )
        except subprocess.CalledProcessError as e:
            print(
                f"ensure_db_volumes: docker volume failed for {name!r}: {e}",
                file=sys.stderr,
            )
            return 1
    return 0


def ensure_postgres_data_volume(
    env: dict[str, str],
    *,
    config: ProjectConfig | None = None,
    volume_hosts: dict[str, str] | None = None,
    create_host_paths: dict[str, bool] | None = None,
) -> int:
    """Create the stack PGDATA named volume if missing (``docker volume create``). Idempotent.

    Used by ``db restore`` so ``docker compose run db`` has a mount target for PGDATA.
    Uses the same ``DOCKER_HOST`` as ``ensure_volumes`` and other deploy volume ops.
    """
    volume_hosts = volume_hosts or {}
    create_host_paths = create_host_paths or {}
    docker_env = _docker_env_for_remote(env)
    name = postgres_data_volume_name(env, config=config)
    pg_data_key = ops_or_default(config).pgbackrest.data_volume if config else "postgres_data"
    try:
        _ensure_volume(
            name,
            docker_env,
            host_path=volume_hosts.get(pg_data_key),
            create_host_path=bool(create_host_paths.get(pg_data_key)),
            label="pgBackRest restore",
            compose_project=_compose_project_name(env, config),
            compose_volume_key=pg_data_key,
        )
    except subprocess.CalledProcessError as e:
        print(
            f"pgBackRest restore: docker volume failed for {name!r}: {e}",
            file=sys.stderr,
        )
        return 1
    return 0


def _remove_volumes(
    names: Sequence[str], env: dict[str, str], *, dry_run: bool = False
) -> int:
    """``docker volume rm`` each name; already-absent volumes count as success.

    Every volume is attempted even when one fails, so the caller reports the full picture rather
    than the first problem. One volume still in use would otherwise hide whether the rest were
    removed — and the whole point of the wipe is to leave nothing orphaned unnoticed.
    """
    docker_env = _docker_env_for_remote(env)
    failed: list[str] = []
    for name in names:
        if dry_run:
            print(f"dry-run: docker volume rm {name}", file=sys.stderr)
            continue
        r = run_cmd(
            ["docker", "volume", "rm", name],
            env=docker_env,
            capture_output=True,
            text=True,
            check=False,
            print_cmd=True,
        )
        if r.returncode == 0:
            print(f"wipe: removed volume {name}", file=sys.stderr)
            continue
        combined = ((r.stderr or "") + (r.stdout or "")).lower()
        if "no such volume" in combined:
            print(f"wipe: volume {name} already absent (skipped)", file=sys.stderr)
            continue
        print(
            f"wipe: docker volume rm failed for {name!r}: "
            f"{(r.stderr or r.stdout or '').strip()}",
            file=sys.stderr,
        )
        failed.append(name)
    if failed:
        print(
            f"wipe: {len(failed)} volume(s) could not be removed: {', '.join(failed)}",
            file=sys.stderr,
        )
        return 1
    return 0


def remove_wipe_data_volumes(env: dict[str, str], *, config: ProjectConfig | None = None) -> int:
    """Remove external PGDATA and every ``ops.restic.data_volumes`` volume after ``compose down -v``.

    Compose does not delete ``external:`` volumes; this finishes a destructive wipe of database
    PGDATA and Django/Wagtail uploads (the primary media volume and the other data volumes,
    issue #185). Uses the same ``DOCKER_HOST`` as other deploy volume ops.

    The conf volumes are deliberately kept: the env is reusable, and ``db configure`` rewrites
    them on the next ``up``. To destroy the whole namespace instead (an env that will never be
    brought up again, e.g. a removed worktree), use :func:`remove_all_external_stack_volumes`.

    Missing volumes (e.g. already removed) are treated as success.
    """
    return _remove_volumes(wipe_data_volume_names(env, config=config), env)


def remove_all_external_stack_volumes(
    env: dict[str, str], *, config: ProjectConfig | None = None, dry_run: bool = False
) -> int:
    """Remove every ``external: true`` volume for this compose project after ``compose down -v``.

    For a stack whose ``COMPOSE_PROJECT_NAME`` is being retired, the conf volumes
    ``remove_wipe_data_volumes`` keeps are orphans too — nothing will ever mount them again.
    ``worktree.seed_volumes`` go too (issue #185).

    Missing volumes (e.g. already removed) are treated as success.
    """
    return remove_volumes(
        external_stack_volume_names(env, config=config), env, dry_run=dry_run
    )


def remove_volumes(names: Sequence[str], env: dict[str, str], *, dry_run: bool = False) -> int:
    """``docker volume rm`` each of ``names``; absent ones are skipped. See :func:`_remove_volumes`."""
    return _remove_volumes(names, env, dry_run=dry_run)


def project_labelled_volume_names(env: dict[str, str], project: str) -> tuple[str, ...]:
    """Volumes Docker labels as belonging to compose project ``project``.

    Catches what the current compose file no longer declares (a volume key renamed or dropped
    since the stack was created), which ``down -v`` leaves behind. Empty when Docker cannot be
    asked — the caller still has the declared volumes.
    """
    r = run_cmd(
        [
            "docker",
            "volume",
            "ls",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={project}",
        ],
        env=_docker_env_for_remote(env),
        capture_output=True,
        text=True,
        check=False,
        print_cmd=False,
    )
    if r.returncode != 0:
        return ()
    return tuple(line.strip() for line in (r.stdout or "").splitlines() if line.strip())


def remove_images(names: Sequence[str], env: dict[str, str], *, dry_run: bool = False) -> int:
    """``docker image rm`` each of ``names``; absent ones are skipped, every one is attempted.

    Returns non-zero when any could not be removed (typically still used by a container).
    """
    docker_env = _docker_env_for_remote(env)
    failed: list[str] = []
    for name in names:
        if dry_run:
            print(f"dry-run: docker image rm {name}", file=sys.stderr)
            continue
        r = run_cmd(
            ["docker", "image", "rm", name],
            env=docker_env,
            capture_output=True,
            text=True,
            check=False,
            print_cmd=True,
        )
        if r.returncode == 0:
            print(f"wipe: removed image {name}", file=sys.stderr)
            continue
        combined = ((r.stderr or "") + (r.stdout or "")).lower()
        if "no such image" in combined:
            print(f"wipe: image {name} already absent (skipped)", file=sys.stderr)
            continue
        print(
            f"wipe: docker image rm failed for {name!r}: {(r.stderr or r.stdout or '').strip()}",
            file=sys.stderr,
        )
        failed.append(name)
    if failed:
        print(
            f"wipe: {len(failed)} image(s) could not be removed: {', '.join(failed)}",
            file=sys.stderr,
        )
        return 1
    return 0


def _docker_env_for_remote(env: dict[str, str]) -> dict[str, str]:
    out = os.environ.copy()
    if env.get("DOCKER_HOST"):
        out["DOCKER_HOST"] = env["DOCKER_HOST"]
    return out
