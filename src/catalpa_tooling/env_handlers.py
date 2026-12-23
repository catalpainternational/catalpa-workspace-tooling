"""Dispatch handlers for ``dk <env> …`` (parsed by ``env_parser``)."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import yaml

from catalpa_tooling.compose import _compose, manage_exec_args, run_docker_passthrough
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.deploy_do_link import cmd_env_host, cmd_env_host_create
from catalpa_tooling.managed_deploy_env import (
    apply_worktree_overlay_for_env,
    load_managed_deploy_context,
    print_managed_deploy_header,
    remote_env_site_origin_error,
    resolve_compose_file_from_info,
)
from catalpa_tooling.stack_volumes import (
    ensure_external_stack_volumes,
    remove_wipe_data_volumes,
    wipe_data_volume_names,
)
from catalpa_tooling.pgbackrest_volume_config import (
    materialize_configs,
    postgres_image_from_env,
    set_db_image_from_compose,
    should_materialize_for_compose,
)
from catalpa_tooling.remote_deploy import (
    _confirm_deploy_wipe,
    _dry_run_exits_before_compose_env,
    _ensure_local_stack_images_built,
    _insert_down_remove_orphans,
    _insert_up_build_if_no_registry,
    _insert_up_prepulled_pull_flags,
    _is_compose_down_with_volumes,
    _strip_dk_up_provision_flag,
    _zabbix_env_defaults,
    resolve_deploy_env_name,
)
from catalpa_tooling.stale_stack import (
    READ_ONLY_COMPOSE_VERBS,
    compose_args_after_stale_check,
    ensure_stack_matches_checkout,
    pre_up_build_is_redundant,
    should_ensure_stack_checkout,
    write_label_override,
)
from catalpa_tooling.restic_files import (
    resolve_env_with_compose_project,
)
from catalpa_tooling.cli.dk_argv import RUNNING_APP_VERBS, implicit_compose_refused_message
from catalpa_tooling.systemd_remote_install import (
    parse_docker_host_to_ssh_target,
)
from catalpa_tooling.host_storage import ensure_do_block_volumes_for_specs, ensure_host_storage
from catalpa_tooling.dc_backup.hosts import (
    dc_backup_tls_extra_compose_files,
    merge_extra_compose_files,
)
from catalpa_tooling.local_proxy import (
    LocalProxyConfigError,
    local_proxy_extra_compose_files,
    sync_local_proxy_for_compose_action,
)
from catalpa_tooling.trust_caddy_cert import trust_caddy_local_ca
from catalpa_tooling.zabbix_systemd import run_zabbix_deploy


#: What ``dk <env>`` may do for an env with ``runtime: quadlet``: everything else drives
#: docker compose, which has no stack there.
QUADLET_ENV_COMMANDS = frozenset(
    {"info", "secrets", "host", "docker", "fcos", "render", "check", "diff", "apply",
     "deploy", "rollback", "colours"}
)


def _cmd_env_info(info_path: Path, *, edit: bool, dry_run: bool) -> int:
    if edit:
        if dry_run:
            print(
                f"dry-run: would edit {info_path} ($EDITOR or vim).",
                file=sys.stderr,
            )
            return 0
        editor = (os.environ.get("EDITOR") or "").strip() or "vim"
        cmd = shlex.split(editor) + [str(info_path)]
        return subprocess.run(cmd).returncode
    with open(info_path, encoding="utf-8") as f:
        sys.stdout.write(f.read())
    return 0


def _backup_roles(config: ProjectConfig, env_name: str, info: dict, env_add: dict[str, str]):
    """The env's ``backups`` / ``restore_from``, checked against its credentials: credentials
    without their setting stop every command, so an env upgraded without ``backups:`` can't
    quietly stop backing up. None (after printing why) when they don't match."""
    from catalpa_tooling.backup_settings import (
        BackupSettingsError,
        backup_settings,
        credential_problems,
    )

    try:
        roles = backup_settings(config, env_name, info)
    except BackupSettingsError as exc:
        print(str(exc), file=sys.stderr)
        return None
    problems = credential_problems(roles, env_add)
    for p in problems:
        print(p, file=sys.stderr)
    return None if problems else roles


def _cmd_env_secrets(creds_path: Path, repo_root: Path, *, dry_run: bool) -> int:
    try:
        creds_rel = str(creds_path.resolve().relative_to(repo_root.resolve()))
    except ValueError:
        creds_rel = str(creds_path)
    if dry_run:
        print(
            f"dry-run: would run sops {creds_rel} (cwd {repo_root})",
            file=sys.stderr,
        )
        return 0
    return subprocess.run(
        ["sops", creds_rel],
        cwd=repo_root,
        check=False,
    ).returncode


def _zabbix_argv_from_ns(ns: argparse.Namespace) -> list[str]:
    cmd = ns.zabbix_command
    if cmd == "install":
        argv = ["install"]
        if ns.image:
            argv.extend(["--image", ns.image])
        if ns.server:
            argv.extend(["--server", ns.server])
        if ns.hostname:
            argv.extend(["--hostname", ns.hostname])
        if ns.active_allow is not None:
            argv.append("--active-allow" if ns.active_allow else "--no-active-allow")
        if ns.docker_group_gid is not None:
            argv.extend(["--docker-group-gid", str(ns.docker_group_gid)])
        if getattr(ns, "dry_run", False):
            argv.append("--dry-run")
        if getattr(ns, "force", False):
            argv.append("--force")
        return argv
    if cmd in ("enable", "disable", "restart"):
        argv = [cmd]
        if getattr(ns, "dry_run", False):
            argv.append("--dry-run")
        return argv
    if cmd == "logs":
        argv = ["logs", "-n", str(ns.lines)]
        if ns.follow:
            argv.append("-f")
        return argv
    return [cmd]


def _ensure_stack_volumes(
    config: ProjectConfig,
    env_name: str,
    info: dict,
    env_add: dict[str, str],
    storage_volumes: dict,
    *,
    dry_run: bool = False,
) -> int:
    if storage_volumes:
        rc = ensure_host_storage(
            config,
            env_name,
            info,
            storage_volumes,
            env_add=env_add,
            dry_run=dry_run,
        )
        if rc != 0 and info.get("render") is True:
            print(
                f"dk {env_name}: `render: true`: `dk {env_name} apply` creates the storage "
                "directories (run it first on a new host).",
                file=sys.stderr,
            )
        return rc
    return ensure_external_stack_volumes(env_add, dry_run=dry_run, config=config)


def _storage_ensure_rendered(
    config: ProjectConfig, env_name: str, info: dict, storage_volumes: dict, *, dry_run: bool
) -> int:
    """``storage ensure`` on a ``render: true`` env: the render owns the directories (``apply``
    makes them), so what is left is attaching and mounting a DigitalOcean volume, which a new host
    gets from ``host create``."""
    do_specs = {k: v for k, v in storage_volumes.items() if v.digitalocean is not None}
    print(
        f"dk {env_name}: this env has `render: true`: `apply` makes its directories and "
        "`ensure_volumes` the Docker volumes. `storage ensure` only attaches and mounts "
        "DigitalOcean volumes here.",
        file=sys.stderr,
    )
    return ensure_do_block_volumes_for_specs(config, env_name, info, do_specs, dry_run=dry_run)


def _compose_renders_only(env_command: str | None, compose_args: list[str]) -> bool:
    """True for ``dk <env> compose config``: compose prints the merged file and never connects.

    Such a command must not open a connection to the env's server either. Registering its host key
    probes port 22 and retries for a while, which reached a real staging server and hung for an
    agent that only wanted to read the config (vk-2633).
    """
    return env_command in (None, "compose") and bool(compose_args) and compose_args[0] == "config"


def _compose_args_may_build(compose_args: list[str]) -> bool:
    """True when this compose invocation can build images (and so should stamp labels)."""
    if not compose_args:
        return True  # defaults to `up -d`
    verb = compose_args[0]
    if verb == "build":
        return True
    if verb != "up":
        return False
    return "--no-build" not in compose_args


def _run_compose_path(
    ns: argparse.Namespace,
    config: ProjectConfig,
    *,
    info: dict,
    compose_file: str,
    env_add: dict[str, str],
    env_name: str,
    compose_args: list[str],
    use_prepulled_registry: bool,
    site_origin: str,
    docker_host: str,
    storage_volumes: dict,
    stack_images_already_built: bool = False,
) -> int:
    repo_root = config.repo_root
    dry_run = bool(getattr(ns, "dry_run", False))

    if compose_args == ["wipe"]:
        compose_args = ["down", "-v"]

    if should_materialize_for_compose(compose_args):
        rc = _ensure_stack_volumes(
            config,
            env_name,
            info,
            env_add,
            storage_volumes,
            dry_run=False,
        )
        if rc != 0:
            return rc
        # The central stale-stack hook makes this build redundant whichever way it answered:
        # either the images already matched the checkout, or it rebuilt them (every service, for
        # the `up` below) with `_ensure_local_stack_images_built` a moment ago. Only
        # `materialize_configs` below depends on the result, and the caller has confirmed the db
        # image is here. See #75. When the images matched, compose's own `--build` on the `up` still runs, so a
        # changed Dockerfile at an unchanged SHA is still rebuilt; when the hook rebuilt, the `up`
        # runs with `--no-build` (vk-2626).
        if not stack_images_already_built:
            rc = _ensure_local_stack_images_built(
                config,
                env_add,
                use_prepulled_registry=use_prepulled_registry,
                compose_file=compose_file,
            )
            if rc != 0:
                return rc
        rc = materialize_configs(
            env_add,
            dry_run=False,
            postgres_image=postgres_image_from_env(env_add, config=config),
            config=config,
        )
        if rc != 0:
            return rc

    if _is_compose_down_with_volumes(compose_args):
        if not ns.yes and not dry_run:
            if not sys.stdin.isatty():
                print(
                    "Refusing to wipe a managed deploy without a TTY. "
                    "Pass --yes if you intend to run non-interactive.",
                    file=sys.stderr,
                )
                return 1
            if not _confirm_deploy_wipe(
                env_name,
                site_origin,
                docker_host,
                wipe_data_volume_names(env_add, config=config),
            ):
                print("Wipe cancelled.", file=sys.stderr)
                return 1

    compose_args = _strip_dk_up_provision_flag(compose_args)
    compose_args = _insert_down_remove_orphans(compose_args)

    if dry_run and compose_args and compose_args[0] == "down":
        # `down` (and `wipe`, which is `down -v`) removes containers and volumes for real, so a
        # dry run says what it would do and stops (#233: it used to run them).
        print(f"dry-run: would run: docker compose -f {compose_file} {' '.join(compose_args)}", file=sys.stderr)
        if _is_compose_down_with_volumes(compose_args):
            print("dry-run: would then remove this env's wipe data volumes", file=sys.stderr)
        try:
            return sync_local_proxy_for_compose_action(
                info, config, env_name, compose_args, env_add, dry_run=True
            )
        except LocalProxyConfigError as e:
            print(str(e), file=sys.stderr)
            return 1

    try:
        if compose_args and compose_args[0] == "up":
            rc = sync_local_proxy_for_compose_action(
                info,
                config,
                env_name,
                compose_args,
                env_add,
                dry_run=dry_run,
            )
            if rc != 0:
                return rc
    except LocalProxyConfigError as e:
        print(str(e), file=sys.stderr)
        return 1

    if use_prepulled_registry:
        compose_args = _insert_up_prepulled_pull_flags(
            compose_args,
            use_prepulled_registry=use_prepulled_registry,
        )
    else:
        compose_args = _insert_up_build_if_no_registry(
            compose_args,
            use_prepulled_registry=use_prepulled_registry,
        )
    try:
        proxy_files = local_proxy_extra_compose_files(
            info,
            config,
            env_name,
            env_add,
            compose_args,
        )
    except LocalProxyConfigError as e:
        print(str(e), file=sys.stderr)
        return 1
    try:
        tls_files = dc_backup_tls_extra_compose_files(
            info,
            config,
            env_name,
            env_add,
            compose_args,
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    extra_compose_files = merge_extra_compose_files(proxy_files, tls_files)
    # Stamp catalpa.* build labels whenever this compose run may build, so `stale_stack` can tell
    # which branch and commit the resulting images came from.
    label_override = (
        write_label_override(config, compose_file, env_add)
        if _compose_args_may_build(compose_args)
        else None
    )
    if label_override:
        extra_compose_files = merge_extra_compose_files(
            extra_compose_files, [label_override]
        )
    try:
        proc = _compose(
            compose_file,
            *compose_args,
            env_add=env_add,
            extra_compose_files=extra_compose_files,
            check=False,
        )
    finally:
        if label_override:
            with suppress(OSError):
                os.unlink(label_override)
    if proc.returncode != 0:
        return proc.returncode
    if compose_args and compose_args[0] == "down":
        try:
            rc = sync_local_proxy_for_compose_action(
                info,
                config,
                env_name,
                compose_args,
                env_add,
                dry_run=dry_run,
            )
            if rc != 0:
                return rc
        except LocalProxyConfigError as e:
            print(str(e), file=sys.stderr)
            return 1
    if _is_compose_down_with_volumes(compose_args):
        return remove_wipe_data_volumes(env_add, config=config)
    return 0


# Env commands that run the local stack and no host op: a project without `ops:` gets its
# defaults for them (#327). `None` is a bare `dk <env>` and its implicit compose verbs. An
# allow-list, so a new host op never silently inherits the defaults; backup, restore, transfer,
# systemd and zabbix commands keep raising on a missing `ops:`. Left out: `storage` (attaches and
# mounts DigitalOcean volumes, a host op), `pull_media`, `wipe`, and `docker`, which no traced
# local-stack path needs (it also reaches the logging reader on env-context load).
_LOCAL_STACK_ENV_COMMANDS = frozenset(
    {None, "compose", "manage", "ensure_volumes", "trust-caddy-cert"}
)


def handle_env_command(ns: argparse.Namespace, config: ProjectConfig) -> int:
    """Run docker compose (or backups) for docker/envs/<env>/info.yaml and credentials."""
    if getattr(ns, "env_command", None) in _LOCAL_STACK_ENV_COMMANDS:
        from catalpa_tooling.config import local_ops_defaults

        with local_ops_defaults():
            return _handle_env_command(ns, config)
    return _handle_env_command(ns, config)


# Under `--worktree`, an env other than the overlay's base env is not isolated (#105). These
# only read the main checkout's stack and stay allowed; everything else that acts on a stack or
# its data is refused. A `compose` subcommand not listed here is refused too. The set is the
# stale-stack hook's own skip set, so a verb allowed here can never trigger a rebuild or `up -d`.
_WORKTREE_READ_ONLY_COMPOSE = READ_ONLY_COMPOSE_VERBS
_WORKTREE_READ_ONLY_IMPLICIT = frozenset({"ps", "logs"})
_WORKTREE_ACTING_ENV_COMMANDS = frozenset(
    {
        "compose",
        "wipe",
        "manage",
        "restore",
        "db",
        "bkp_db",
        "files",
        "bkp_files",
        "pull_media",
        "ensure_volumes",
        "storage",
        "docker",
        "trust-caddy-cert",
    }
)


def _worktree_stack_action(ns: argparse.Namespace) -> tuple[str, bool] | None:
    """``(description, read_only)`` for a command that touches the env's compose stack, else None.

    None means the command is not about the stack (info, host, zabbix, render, ...) and is left alone.
    """
    env_command = getattr(ns, "env_command", None)
    env = ns.env_name
    if env_command is None:
        args = list(getattr(ns, "implicit_compose_argv", None) or [])
        if not args:
            return f"`dk {env}` (up -d)", False
        return f"`dk {env} {' '.join(args)}`", args[0] in _WORKTREE_READ_ONLY_IMPLICIT
    if env_command == "compose":
        args = list(getattr(ns, "compose_argv", None) or [])
        typed = " ".join(args) or "up -d"
        return f"`dk {env} compose {typed}`", bool(args) and args[0] in _WORKTREE_READ_ONLY_COMPOSE
    if env_command in _WORKTREE_ACTING_ENV_COMMANDS:
        return f"`dk {env} {env_command}`", False
    return None


def _refuse_worktree_other_env(
    ns: argparse.Namespace, config: ProjectConfig, env_name: str, info: dict
) -> int | None:
    """Exit code 2 when ``--worktree`` points a stack command at an env the overlay doesn't isolate."""
    from catalpa_tooling.worktree_overlay import (
        WorktreeOverlayError,
        load_worktree_overlay,
        worktree_env_mismatch,
        worktree_env_mismatch_message,
    )

    try:
        overlay = load_worktree_overlay(config.repo_root)
    except WorktreeOverlayError:
        return None  # reported by the deploy-context load that follows
    if overlay is None or not worktree_env_mismatch(overlay, env_name, info):
        return None
    action = _worktree_stack_action(ns)
    if action is None:
        return None
    what, read_only = action
    if read_only:
        print(
            f"worktree {overlay.slug!r}: {what} runs against the main checkout's {env_name!r} "
            f"stack; this worktree isolates only {overlay.base_env!r}.",
            file=sys.stderr,
        )
        return None
    print(f"dk: {worktree_env_mismatch_message(overlay, env_name, what=what)}", file=sys.stderr)
    return 2


def _handle_env_command(ns: argparse.Namespace, config: ProjectConfig) -> int:
    env_name = resolve_deploy_env_name(config, ns.env_name)
    repo_root = config.repo_root
    deploy_dir = config.deploy_envs_dir / env_name
    info_path = deploy_dir / "info.yaml"
    creds_path = deploy_dir / "credentials.yaml"

    if not info_path.is_file():
        print(f"Missing {info_path}", file=sys.stderr)
        return 1

    with open(info_path, encoding="utf-8") as f:
        info = yaml.safe_load(f) or {}

    refused = _refuse_worktree_other_env(ns, config, env_name, info)
    if refused is not None:
        return refused

    env_command = getattr(ns, "env_command", None)
    dry_run = bool(getattr(ns, "dry_run", False))
    tag_override = getattr(ns, "tag", None)

    from catalpa_tooling.fcos.settings import FcosConfigError, runtime_of

    try:
        runtime = runtime_of(info)
    except FcosConfigError as exc:
        print(f"{info_path}: {exc}", file=sys.stderr)
        return 1
    from catalpa_tooling.compose_render.settings import RenderSettingError, render_enabled

    try:
        compose_rendered = render_enabled(info)
    except RenderSettingError as exc:
        print(f"{info_path}: {exc}", file=sys.stderr)
        return 1
    if compose_rendered:
        from catalpa_tooling.compose_render.cli import handle as handle_compose_render
        from catalpa_tooling.compose_render.cli import is_compose_render_command

        if is_compose_render_command(ns):
            return handle_compose_render(ns, config, env_name)
    if compose_rendered and env_command == "zabbix" and getattr(ns, "zabbix_command", None) == "install":
        print(
            f"dk {env_name}: `zabbix install` is refused: this env has `render: true`, so the "
            f"agent's unit, userparameters and env file are committed files. Set `monitoring: "
            f"zabbix`, run `dk {env_name} render`, commit, then `dk {env_name} apply` and "
            f"`dk {env_name} secrets push`.",
            file=sys.stderr,
        )
        return 2
    from catalpa_tooling.fcos.cli import route as route_rendered_host

    rc = route_rendered_host(ns, config, env_name, runtime)
    if rc is not None:
        return rc
    if runtime == "quadlet" and env_command not in QUADLET_ENV_COMMANDS:
        # Not compose: logs/ps/exec/manage/restart… go to the units over SSH; the rest is refused.
        from catalpa_tooling.fcos.backend import handle as handle_quadlet

        return handle_quadlet(ns, config, env_name, info)

    if env_command is None:
        compose_args = list(getattr(ns, "implicit_compose_argv", None) or [])
        if compose_args and compose_args[0] not in RUNNING_APP_VERBS:
            print(implicit_compose_refused_message(env_name, compose_args), file=sys.stderr)
            return 2
        if not compose_args:
            compose_args = ["up", "-d"]
    elif env_command == "compose":
        compose_args = list(getattr(ns, "compose_argv", None) or [])
        if not compose_args:
            compose_args = ["up", "-d"]
    else:
        compose_args = []

    if env_command == "info":
        return _cmd_env_info(info_path, edit=bool(getattr(ns, "edit", False)), dry_run=dry_run)

    if env_command == "secrets" and getattr(ns, "secrets_command", None) == "read-key":
        from catalpa_tooling.restore_from import cmd_read_key

        return cmd_read_key(config, env_name, dry_run=dry_run, yes=bool(getattr(ns, "yes", False)))
    if env_command == "secrets":
        return _cmd_env_secrets(creds_path, repo_root, dry_run=dry_run)

    if env_command == "dc-backup":
        from catalpa_tooling.dc_backup.cli import handle_dc_backup_command

        return handle_dc_backup_command(ns, config, env_name, dry_run=dry_run)

    if env_command == "host":
        if getattr(ns, "host_command", None) == "create":
            from catalpa_tooling.host_create_args import host_create_argv

            tail = host_create_argv(ns)
            return cmd_env_host_create(
                config,
                env_name,
                tail,
                global_dry_run=dry_run,
            )
        if getattr(ns, "host_command", None) == "destroy":
            from catalpa_tooling.host_destroy import cmd_env_host_destroy

            return cmd_env_host_destroy(
                config,
                env_name,
                list(getattr(ns, "host_destroy_args", None) or []),
                global_dry_run=dry_run,
                global_yes=bool(getattr(ns, "yes", False)),
            )
        if getattr(ns, "host_command", None) == "logging":
            from catalpa_tooling.docker_logging import cmd_host_logging

            return cmd_host_logging(
                config,
                env_name,
                target=ns.target,
                apply=bool(ns.apply),
                dry_run=dry_run,
                yes=bool(ns.yes),
            )
        if ns.write and ns.sync_dns:
            print("cannot use --write and --sync-dns together", file=sys.stderr)
            return 2
        rc = cmd_env_host(
            config,
            env_name,
            write=bool(ns.write),
            sync_dns=bool(ns.sync_dns),
            dry_run=dry_run,
            check_remote=bool(getattr(ns, "check_remote", False)),
        )
        if ns.write or ns.sync_dns or dry_run or getattr(ns, "cloud_only", False):
            return rc
        # The machine itself, whatever the cloud checks said: a DNS mismatch doesn't hide it.
        from catalpa_tooling.deploy_do_link import load_env_info
        from catalpa_tooling.host_state import show_machine_state

        loaded = load_env_info(config, env_name)
        machine_rc = show_machine_state(config, env_name, loaded[1]) if loaded else 0
        return rc or machine_rc

    compose_file = resolve_compose_file_from_info(info, config)
    if compose_file is None and env_command not in (None, "compose"):
        return 1

    peek = compose_args if env_command in (None, "compose") else [env_command or ""]
    if env_command == "wipe":
        peek = ["down", "-v"]

    if dry_run and _dry_run_exits_before_compose_env(peek) and env_command in (None, "compose"):
        if compose_file is None:
            return 1
        # This exit skips the context load to avoid a SOPS decrypt, and the worktree overlay is
        # applied in there — so the header used to describe the *main* env while the real run
        # used the worktree's. `--dry-run` is the natural "which stack am I pointed at?" check,
        # so answering with the wrong stack actively obstructed diagnosing #62.
        ok, dry_run_info, _overlay, _applied = apply_worktree_overlay_for_env(
            info, config.repo_root, env_name
        )
        if not ok:
            return 1
        origin_error = remote_env_site_origin_error(dry_run_info, config, env_name)
        if origin_error:
            print(origin_error, file=sys.stderr)
            return 1
        print_managed_deploy_header(
            config, env_name, dry_run_info, compose_file, tag_override=tag_override
        )
        return 0

    if env_command in (None, "compose") and compose_file is None:
        return 1

    ctx = load_managed_deploy_context(
        config,
        env_name,
        info=info,
        compose_file=compose_file or "",
        tag_override=tag_override,
        register_host_key=not _compose_renders_only(env_command, compose_args),
    )
    if ctx is None:
        return 1
    # Use post-overlay info for proxy hostnames, LAN URLs, and compose helpers.
    info = ctx.info
    env_add = ctx.env_add
    roles = _backup_roles(config, env_name, info, env_add)
    if roles is None:
        return 1
    docker_host = ctx.docker_host
    site_origin = ctx.site_origin
    use_prepulled_registry = ctx.use_prepulled_registry

    env_add = resolve_env_with_compose_project(
        compose_file, env_add, config=config, dk_env_name=env_name
    )
    # Name the db image the way compose does, once, so every later step runs the same image.
    if compose_file:
        set_db_image_from_compose(config, compose_file, env_add)
        # Before anything below can start a container: an unset secret source makes `up` exit 1
        # with the container created and not started (#149). Only `up`: it is the verb that
        # creates containers for a stack (bare `dk <env>`, `dk dev` and `up -d` all land here).
        if env_command in (None, "compose") and compose_args and compose_args[0] == "up":
            from catalpa_tooling.compose_secrets import compose_secret_preflight

            if compose_secret_preflight(config, compose_file, env_add) != 0:
                return 1
            # An opted-in project's old conf volume, or an incomplete write configuration (#149):
            # both leave a healthy-looking database with broken or runaway backups.
            from catalpa_tooling.pgbackrest_env import optin_preflight

            if optin_preflight(config, compose_file, env_add, what=f"dk {env_name} up") != 0:
                return 1

    # False unless the central hook below both ran and left the stack images in a known-good
    # state. Defaulting to False means every path that does not reach the hook — a pinned
    # pre-pulled env, DK_SKIP_STALE_STACK=1, a dry run — keeps building exactly as before.
    stack_images_already_built = False

    # One central check, before any branching on env_command, so `db restore`, `files restore`
    # and `manage` are all covered without enumerating subcommands. Opt-out, not an allowlist.
    if compose_file and should_ensure_stack_checkout(
        env_command, compose_args, use_prepulled_registry=use_prepulled_registry
    ):
        # The compose path runs its own `up` moments later, so let it do the recreate rather
        # than recreating every container twice.
        caller_runs_up = env_command in (None, "compose") and (
            not compose_args or compose_args[0] == "up"
        )
        try:
            recreate_files = (
                []
                if caller_runs_up
                else local_proxy_extra_compose_files(info, config, env_name, env_add, ["up"])
            )
        except LocalProxyConfigError as e:
            print(str(e), file=sys.stderr)
            return 1
        rc, stale_reason = ensure_stack_matches_checkout(
            config,
            compose_file,
            env_add,
            use_prepulled_registry=use_prepulled_registry,
            dry_run=dry_run,
            recreate=not caller_runs_up,
            extra_compose_files=recreate_files,
        )
        if rc != 0:
            return rc
        compose_args = compose_args_after_stale_check(
            compose_args, stale_reason, caller_runs_up=caller_runs_up, dry_run=dry_run
        )
        stack_images_already_built = pre_up_build_is_redundant(
            config, compose_file, env_add, dry_run=dry_run
        )

    if env_command == "docker":
        return run_docker_passthrough(
            list(getattr(ns, "docker_argv", None) or []),
            env_add=env_add,
            dry_run=dry_run,
        )

    if env_command == "zabbix":
        env_defaults = _zabbix_env_defaults(info, env_add)
        zabbix_target = getattr(ns, "target", "app") or "app"
        ssh_target: str | None
        if zabbix_target == "backup":
            from catalpa_tooling.dc_backup.paths import INFO_DC_BACKUP_DOCKER_HOST

            backup_host = str(info.get(INFO_DC_BACKUP_DOCKER_HOST, "") or "").strip()
            if not backup_host:
                print(
                    f"zabbix --target backup requires {INFO_DC_BACKUP_DOCKER_HOST} "
                    f"in docker/envs/{env_name}/info.yaml.",
                    file=sys.stderr,
                )
                return 1
            try:
                ssh_target = parse_docker_host_to_ssh_target(backup_host)
            except ValueError as e:
                print(f"zabbix --target backup: {e}", file=sys.stderr)
                return 1
        else:
            try:
                ssh_target = parse_docker_host_to_ssh_target(str(docker_host))
            except ValueError:
                ssh_target = None
                print(
                    "zabbix: docker_host is not SSH-formatted; running against this local machine.",
                    file=sys.stderr,
                )
        return run_zabbix_deploy(
            _zabbix_argv_from_ns(ns),
            config=config,
            prog=f"dk {env_name} zabbix",
            ssh_target=ssh_target,
            dry_run=dry_run,
            env_defaults=env_defaults,
            site_origin=str(site_origin) if site_origin else None,
            target=zabbix_target,
        )

    if env_command == "ensure_volumes":
        return _ensure_stack_volumes(
            config,
            env_name,
            info,
            env_add,
            ctx.storage_volumes,
            dry_run=dry_run,
        )

    if env_command == "storage":
        if getattr(ns, "storage_command", None) != "ensure":
            print("usage: dk <env> storage ensure", file=sys.stderr)
            return 1
        if compose_rendered:
            return _storage_ensure_rendered(
                config, env_name, info, ctx.storage_volumes, dry_run=dry_run
            )
        return _ensure_stack_volumes(
            config,
            env_name,
            info,
            env_add,
            ctx.storage_volumes,
            dry_run=dry_run,
        )

    if env_command == "trust-caddy-cert":
        return trust_caddy_local_ca(
            compose_file,
            env_add,
            config,
            dry_run=dry_run,
            info=info,
        )

    if env_command == "manage":
        manage_args = [a for a in getattr(ns, "manage_args", []) if a]
        if not manage_args:
            print("usage: dk <env> manage <manage.py arguments>", file=sys.stderr)
            return 1
        return _compose(
            compose_file,
            *manage_exec_args(config, manage_args, tty=sys.stdin.isatty() and sys.stdout.isatty(), user=getattr(ns, "user", None)),
            env_add=env_add,
        ).returncode

    if env_command == "pull_media":
        from catalpa_tooling.fetch_media import pull_media_target
        from catalpa_tooling.stack_backend import ComposeBackend

        target = pull_media_target(config, env_name, getattr(ns, "target", None))
        return ComposeBackend(ctx).pull_media(target, dry_run=dry_run, alpine_image=str(ns.image))

    if env_command in ("restore", "db", "bkp_db", "files", "bkp_files"):
        from catalpa_tooling import stack_commands
        from catalpa_tooling.stack_backend import ComposeBackend

        return stack_commands.run(ComposeBackend.with_env(ctx, env_add), env_command, ns, dry_run=dry_run)

    if env_command == "wipe":
        compose_args = ["down", "-v"]

    rc = _run_compose_path(
        ns,
        config,
        info=info,
        compose_file=compose_file,
        env_add=env_add,
        env_name=env_name,
        compose_args=compose_args,
        use_prepulled_registry=use_prepulled_registry,
        site_origin=site_origin,
        docker_host=docker_host,
        storage_volumes=ctx.storage_volumes,
        stack_images_already_built=stack_images_already_built,
    )
    if rc == 0 and compose_rendered and not dry_run and _brings_up_db(compose_args, config):
        from catalpa_tooling.compose_backups import stanza_after_up
        from catalpa_tooling.stack_backend import ComposeBackend

        stanza_after_up(ComposeBackend.with_env(ctx, env_add))
    return rc


#: `docker compose up` flags that take a separate value argument.
_UP_FLAGS_WITH_VALUE = frozenset(
    {"-t", "--timeout", "--scale", "--wait-timeout", "--pull", "--attach", "--no-attach", "--exit-code-from",
     "--abort-on-container-exit-code", "--progress", "--parallel", "--profile", "--env-file", "-f", "--file",
     "-p", "--project-name"}
)


def _brings_up_db(compose_args: list[str], config: ProjectConfig) -> bool:
    """True for ``up`` with no service named (all) or with the db service among them."""
    if not compose_args or compose_args[0] != "up":
        return False
    names: list[str] = []
    args = iter(compose_args[1:])
    for a in args:
        if a.startswith("-"):
            if "=" not in a and a in _UP_FLAGS_WITH_VALUE:
                next(args, None)  # `--timeout 30`: the value is not a service
            continue
        names.append(a)
    return not names or config.stack_service("db") in names
