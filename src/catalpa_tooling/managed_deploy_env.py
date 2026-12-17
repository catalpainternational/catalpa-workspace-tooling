"""Load merged compose env from ``docker/envs/<env>/info.yaml`` + credentials (SOPS)."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from catalpa_tooling.backup_logging_env import apply_backup_logging_env
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.dk_stack import vite_build_metadata_env
from catalpa_tooling.env_yaml import _credentials_to_env, _yaml_mapping_to_env
from catalpa_tooling.images import (
    _default_image_tag,
    _image_registry_from_config,
    _load_images_config,
    deploy_platform_from_config,
)
from catalpa_tooling.run_cmd import run as run_cmd
from catalpa_tooling.site_origin import (
    domain_env_from_origins,
    parse_site_origins_from_info,
    primary_site_origin_for_env,
    primary_site_origin_from_info,
    resolve_site_origins_for_env,
    site_origin_from_info,
)
from catalpa_tooling.storage_config import StorageVolumeSpec, parse_storage_volumes_from_info

__all__ = ["site_origin_from_info"]


def _info_image_tag(info: dict) -> str | None:
    """Non-empty ``image_tag`` from ``docker/envs/<env>/info.yaml`` only."""
    if "image_tag" not in info:
        return None
    raw = info.get("image_tag")
    if raw is None or raw is False:
        return None
    s = str(raw).strip()
    return s or None


def _cli_image_tag_override(raw: str | None) -> str | None:
    """Non-empty ``--tag`` from ``dk <env>`` (whitespace stripped); empty or unset → no override."""
    if raw is None:
        return None
    s = str(raw).strip()
    return s or None


def _effective_deploy_image_tag(info: dict, tag_override: str | None) -> str | None:
    """Tag for stack images: CLI ``--tag`` wins over ``info.yaml`` ``image_tag``."""
    o = _cli_image_tag_override(tag_override)
    if o is not None:
        return o
    return _info_image_tag(info)


def _resolve_image_registry(info: dict, images_config: dict, config: ProjectConfig) -> str:
    if "image_registry" in info:
        raw = info["image_registry"]
        if raw is None or raw is False:
            return ""
        return str(raw).rstrip("/")
    return _image_registry_from_config(images_config, config)


def _resolve_compose_file_from_info(info: dict, config: ProjectConfig) -> str | None:
    """Return the absolute compose file path under ``config.repo_root``, or None if invalid.

    Absolute, not repo-relative: ``_compose`` never chdirs, so a relative ``-f`` resolves against
    the *process* cwd. Driving a worktree stack from the main checkout then picked up the main
    checkout's compose file — and with it the main checkout's relative bind mounts — while
    ``COMPOSE_PROJECT_NAME`` still said "worktree". Every identity signal looked right and only
    the mounts disagreed. See issue #62.
    """
    raw = info.get("compose_file")
    if raw is None or raw is False:
        return str((config.repo_root / config.compose_prod).resolve())
    rel = str(raw).strip()
    if not rel or ".." in Path(rel).parts:
        print(f"Invalid compose_file in info.yaml: {raw!r}", file=sys.stderr)
        return None
    repo_root = config.repo_root
    path = (repo_root / rel).resolve()
    try:
        path.relative_to(repo_root.resolve())
    except ValueError:
        print(f"compose_file must stay under the repository: {rel!r}", file=sys.stderr)
        return None
    if not path.is_file():
        print(f"compose_file not found: {path}", file=sys.stderr)
        return None
    return str(path)


def apply_worktree_overlay_for_env(
    info: dict, repo_root: Path, env_name: str
) -> tuple[bool, dict, object | None, bool]:
    """Remap ``info`` onto a worktree's own compose project and origins.

    Returns ``(ok, info, overlay, applied)``. Split out of ``load_managed_deploy_context`` so the
    ``--dry-run`` path can report the worktree's identity too: that early exit skips the full
    context load to avoid a SOPS decrypt, and used to print the *main* env's origin — which made
    the natural "which stack am I pointed at?" check answer with the wrong stack. See issue #62.
    """
    from catalpa_tooling.worktree_overlay import (
        WorktreeOverlayError,
        apply_worktree_overlay_to_info,
        load_worktree_overlay,
    )

    try:
        overlay = load_worktree_overlay(repo_root)
    except WorktreeOverlayError as exc:
        print(f"worktree overlay: {exc}", file=sys.stderr)
        return False, info, None, False
    if overlay is None:
        return True, info, None, False
    try:
        remapped = apply_worktree_overlay_to_info(info, overlay, env_name=env_name)
    except WorktreeOverlayError as exc:
        print(f"worktree overlay: {exc}", file=sys.stderr)
        return False, info, None, False
    if remapped is None:
        return True, info, overlay, False
    print(
        f"worktree overlay: slug={overlay.slug!r} "
        f"compose={overlay.compose_project_name!r} "
        f"site={overlay.site_origin}",
        file=sys.stderr,
    )
    return True, remapped, overlay, True


@dataclass(frozen=True)
class ManagedDeployContext:
    """Resolved deploy settings for ``dk <env>`` (compose file + env for docker compose)."""

    env_name: str
    compose_file: str
    env_add: dict[str, str]
    docker_host: str
    dc_backup_docker_host: str
    site_origin: str
    site_origins: tuple[str, ...]
    use_prepulled_registry: bool
    image_registry: str
    info_tag: str | None
    config: ProjectConfig
    storage_volumes: dict[str, StorageVolumeSpec]
    # Effective info.yaml (post worktree overlay remap). Used for proxy hostnames, etc.
    info: dict


def print_managed_deploy_summary(ctx: ManagedDeployContext) -> None:
    """Log DOCKER_HOST / SITE_ORIGIN (and registry) to stderr, matching ``dk <env>`` behavior."""
    dh, origin = ctx.docker_host, ctx.site_origin
    ir, it = ctx.image_registry, ctx.info_tag
    if ir:
        if it:
            print(
                f"DOCKER_HOST={dh} SITE_ORIGIN={origin} (registry: {ir}, tag: {it})",
                file=sys.stderr,
            )
        else:
            print(
                f"DOCKER_HOST={dh} SITE_ORIGIN={origin} (registry: {ir}; "
                "set image_tag in this info.yaml or pass --tag to pin a tag and use pre-built images / --pull always)",
                file=sys.stderr,
            )
    else:
        print(f"DOCKER_HOST={dh} SITE_ORIGIN={origin}", file=sys.stderr)


def print_managed_deploy_header(
    config: ProjectConfig,
    env_name: str,
    info: dict,
    compose_file: str,
    *,
    tag_override: str | None = None,
) -> None:
    """Print DOCKER_HOST / SITE_ORIGIN summary without loading credentials (dry-run peek)."""
    images_config = _load_images_config(config)
    image_registry = _resolve_image_registry(info, images_config, config)
    effective_tag = _effective_deploy_image_tag(info, tag_override)
    use_prepulled = bool(image_registry) and effective_tag is not None
    print_managed_deploy_summary(
        ManagedDeployContext(
            env_name=env_name,
            compose_file=compose_file,
            env_add={},
            docker_host=str(info.get("docker_host", "")),
            dc_backup_docker_host=str(info.get("dc_backup_docker_host", "") or ""),
            site_origin=primary_site_origin_for_env(info, config, env_name),
            site_origins=tuple(resolve_site_origins_for_env(info, config, env_name)),
            use_prepulled_registry=use_prepulled,
            image_registry=image_registry,
            info_tag=effective_tag,
            config=config,
            storage_volumes={},
            info=dict(info),
        )
    )


def remote_env_site_origin_error(info: dict, config: ProjectConfig, env_name: str) -> str | None:
    """Message when a remote env (non-local ``docker_host``) has no explicit ``site_origin``.

    Local envs derive ``{slug}-{env}.{dev.site_origin_base}`` when ``site_origin`` is empty. A
    remote env must not: that hostname is nobody's, and the app would send sign-in and invitation
    links to it. ``_template/info.yaml`` ships ``site_origin: ""``, so a copied env hits this.
    See issue #186.
    """
    from catalpa_tooling.local_proxy import docker_endpoint_is_local

    docker_host = str(info.get("docker_host") or "").strip()
    if docker_endpoint_is_local(docker_host):
        return None
    if parse_site_origins_from_info(info):
        return None
    info_path = config.deploy_envs_dir / env_name / "info.yaml"
    try:
        shown = info_path.relative_to(config.repo_root)
    except ValueError:
        shown = info_path
    return (
        f"{shown}: site_origin is empty; a remote env (docker_host={docker_host!r}) needs an "
        "explicit site_origin (e.g. `site_origin: app.example.org`). dk derives a "
        f"*.{config.dev.site_origin_base} hostname only for local envs."
    )


def stack_platform_for_env(
    images_config: dict, *, docker_host: str, use_prepulled_registry: bool
) -> str:
    """``STACK_PLATFORM`` for ``dk <env>`` when ``info.yaml`` ``env:`` does not set it.

    Local envs that build from source get ``""``, so a compose
    ``platform: ${STACK_PLATFORM-linux/amd64}`` builds and runs natively. Remote envs, and
    local envs that pull pinned registry images (published for the deploy platform only),
    get ``images.yaml`` ``deploy_platform``.
    """
    from catalpa_tooling.local_proxy import docker_endpoint_is_local

    if docker_endpoint_is_local(docker_host) and not use_prepulled_registry:
        return ""
    return deploy_platform_from_config(images_config)


def load_managed_deploy_context(
    config: ProjectConfig,
    env_name: str,
    *,
    info: dict | None = None,
    compose_file: str | None = None,
    tag_override: str | None = None,
    apply_worktree: bool = True,
    credentials: dict | None = None,
    register_host_key: bool = True,
    pgbackrest_env: bool = True,
) -> ManagedDeployContext | None:
    """Load ``info.yaml`` + ``credentials.yaml`` and build ``env_add`` for docker compose.

    If ``info`` is None, reads ``docker/envs/<env_name>/info.yaml``.
    If ``compose_file`` is None, resolves it from ``info``.
    When ``apply_worktree`` is true and ``.catalpa-worktree.yaml`` is present for
    ``base_env``, remaps compose project + localdev origins for isolation.
    Prints summary to stderr. Returns None on missing files / SOPS failure.

    ``credentials``, when given, is used in place of decrypting ``credentials.yaml`` (``dk <env>
    render`` passes a marker per key, so nothing is decrypted). ``register_host_key=False``
    skips adding ``docker_host`` to ``~/.ssh/known_hosts``, for callers that never connect.
    ``pgbackrest_env=False`` skips the opted-in project's ``PGBACKREST_*`` variables and secret
    sources (#149), for callers that build the context from markers and never run compose.
    """
    repo_root = config.repo_root
    deploy_dir = config.deploy_envs_dir / env_name
    info_path = deploy_dir / "info.yaml"
    creds_path = deploy_dir / "credentials.yaml"

    if info is None:
        if not info_path.is_file():
            print(f"Missing {info_path}", file=sys.stderr)
            return None
        with open(info_path, encoding="utf-8") as f:
            info = yaml.safe_load(f) or {}

    worktree_overlay = None
    worktree_applied = False
    if apply_worktree:
        ok, info, worktree_overlay, worktree_applied = apply_worktree_overlay_for_env(
            info, repo_root, env_name
        )
        if not ok:
            return None

    if compose_file is None:
        compose_file = _resolve_compose_file_from_info(info, config)
        if compose_file is None:
            return None

    origin_error = remote_env_site_origin_error(info, config, env_name)
    if origin_error:
        print(origin_error, file=sys.stderr)
        return None

    site_origins_list = resolve_site_origins_for_env(info, config, env_name)
    site_origin = site_origins_list[0] if site_origins_list else ""
    site_origins = tuple(site_origins_list)
    docker_host = info.get("docker_host", "")
    dc_backup_docker_host = str(info.get("dc_backup_docker_host", "") or "").strip()

    from catalpa_tooling.ssh_known_hosts import ensure_ssh_known_host_for_docker_host

    kh_rc = (
        ensure_ssh_known_host_for_docker_host(
            str(docker_host or ""),
            recovery_env_name=env_name,
        )
        if register_host_key
        else 0
    )
    if kh_rc != 0:
        print(
            f"Could not register SSH host key for {docker_host!r}. "
            "Remote `dk` commands need the deploy host in ~/.ssh/known_hosts.",
            file=sys.stderr,
        )
        return None
    if register_host_key:
        # Callers that never connect (render) pass register_host_key=False and skip this too.
        from catalpa_tooling.ssh_reuse import share_docker_ssh_connections

        share_docker_ssh_connections(str(docker_host or ""))

    images_config = _load_images_config(config)
    image_registry = _resolve_image_registry(info, images_config, config)
    effective_tag = _effective_deploy_image_tag(info, tag_override)
    use_prepulled_registry = bool(image_registry) and effective_tag is not None

    print_managed_deploy_header(
        config, env_name, info, compose_file, tag_override=tag_override
    )

    creds: dict = {}
    if credentials is not None:
        creds = dict(credentials)
    elif not creds_path.is_file():
        if config.credentials_optional_for_env(env_name):
            print(
                f"Note: {creds_path} not found; using env from info.yaml only "
                f"(credentials optional for this environment per tooling.yaml).",
                file=sys.stderr,
            )
        else:
            print(f"Missing {creds_path}", file=sys.stderr)
            return None
    else:
        decrypt_optional = bool(info.get("credentials_decrypt_optional", False))
        if not shutil.which("sops"):
            if decrypt_optional or config.credentials_optional_for_env(env_name):
                print(
                    f"Warning: sops not installed; skipping decrypt of {creds_path}. "
                    "Continuing with non-secret `env` from info.yaml only.",
                    file=sys.stderr,
                )
                creds = {}
            else:
                print(
                    f"sops is required to decrypt {creds_path} but was not found on PATH.",
                    file=sys.stderr,
                )
                return None
        else:
            result = run_cmd(
                ["sops", "-d", str(creds_path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                print_cmd=False,
            )
            if result.returncode != 0:
                if decrypt_optional:
                    print(
                        f"Warning: could not decrypt {creds_path} (sops). "
                        "Continuing with no credential keys from that file; only non-secret `env` "
                        "from info.yaml is applied. Backup/restore commands that need those secrets "
                        "will fail until decryption works (e.g. configure SOPS age key). "
                        f"sops: {result.stderr or result.stdout}",
                        file=sys.stderr,
                    )
                    creds = {}
                else:
                    print(
                        f"sops decrypt failed: {result.stderr or result.stdout}",
                        file=sys.stderr,
                    )
                    return None
            else:
                creds = yaml.safe_load(result.stdout) or {}

    info_env = info.get("env") or {}
    if not isinstance(info_env, dict):
        info_env = {}
    env_add = _yaml_mapping_to_env(info_env, skip_sops=False)
    env_add.update(_credentials_to_env(creds))
    env_add.update({"DOCKER_HOST": str(docker_host)})
    if "DJANGO_DEBUG" not in env_add:
        env_add["DJANGO_DEBUG"] = "0"

    if site_origin:
        env_add["SITE_ORIGIN"] = site_origin
        env_add.setdefault("BERO_ORIGIN", site_origin)
    domain_s = domain_env_from_origins(site_origins_list)
    if domain_s:
        env_add["DOMAIN"] = domain_s

    from catalpa_tooling.caddy_site_addresses import (
        apply_caddy_site_addresses,
        apply_django_caddy_site_hosts,
    )
    from catalpa_tooling.local_proxy import local_proxy_enabled

    apply_caddy_site_addresses(
        env_add,
        info=info,
        config=config,
        env_name=env_name,
        site_origin=site_origin,
        site_origins=site_origins_list,
        behind_local_proxy=local_proxy_enabled(info),
    )

    if worktree_applied and worktree_overlay is not None:
        from catalpa_tooling.worktree_overlay import force_worktree_origin_env

        force_worktree_origin_env(env_add, overlay=worktree_overlay, info=info)

    if effective_tag:
        env_add["STACK_IMAGE_TAG"] = effective_tag
    elif not use_prepulled_registry:
        cfg_tag = images_config.get("image_tag")
        if cfg_tag is not None and str(cfg_tag).strip():
            env_add["STACK_IMAGE_TAG"] = str(cfg_tag).strip()
        else:
            env_add["STACK_IMAGE_TAG"] = _default_image_tag(repo_root)

    reg_from_images_yaml = _image_registry_from_config(images_config, config).strip().rstrip("/")
    if image_registry:
        env_add["STACK_IMAGE_REGISTRY"] = image_registry
    elif reg_from_images_yaml:
        env_add["STACK_IMAGE_REGISTRY"] = reg_from_images_yaml

    env_add.setdefault(
        "STACK_PLATFORM",
        stack_platform_for_env(
            images_config,
            docker_host=str(docker_host or ""),
            use_prepulled_registry=use_prepulled_registry,
        ),
    )

    if image_registry and effective_tag:
        env_add["Django_IMAGE"] = f"{image_registry}/{config.image_component('web')}:{effective_tag}"
        env_add["Caddy_IMAGE"] = f"{image_registry}/{config.image_component('proxy')}:{effective_tag}"
        env_add["Postgres_IMAGE"] = f"{image_registry}/{config.image_component('db')}:{effective_tag}"

    yaml_tag = images_config.get("image_tag")
    yaml_tag_s = str(yaml_tag).strip() if yaml_tag not in (None, False) else ""
    release_for_bundle = env_add.get("STACK_IMAGE_TAG") or yaml_tag_s or _default_image_tag(repo_root)
    env_add.update(vite_build_metadata_env(config, str(release_for_bundle)))
    apply_backup_logging_env(env_add, config, info)

    from catalpa_tooling.dc_backup.hosts import apply_inferred_dc_backup_ca_file

    apply_inferred_dc_backup_ca_file(env_add, config, env_name)

    from catalpa_tooling.dev_lan_access import build_dev_lan_env, dev_lan_access_enabled, print_dev_lan_urls

    if dev_lan_access_enabled(info):
        lan_env = build_dev_lan_env(info, config=config, env_name=env_name)
        merge_keys = (
            "BERO_EXTRA_ALLOWED_HOSTS",
            "BERO_EXTRA_ORIGINS",
            "DJANGO_EXTRA_ORIGINS",
            "DOMAIN",
            "VITE_EXTRA_ALLOWED_HOSTS",
        )
        for key in merge_keys:
            if key not in lan_env:
                continue
            existing = (env_add.get(key) or "").strip()
            if existing:
                seen: set[str] = set()
                merged: list[str] = []
                for part in re.split(r"[, ]+", existing):
                    part = part.strip()
                    if part and part not in seen:
                        seen.add(part)
                        merged.append(part)
                for part in re.split(r"[, ]+", lan_env[key]):
                    part = part.strip()
                    if part and part not in seen:
                        seen.add(part)
                        merged.append(part)
                lan_env[key] = ", ".join(merged)
        env_add.update(lan_env)
        if lan_env:
            print_dev_lan_urls(info)

    # #335: opt-in ``*.localhost`` alias for the Claude desktop browser pane. Same shape as the
    # LAN merge: extra https origins appended to DOMAIN. The proxy does not rewrite Host for the
    # alias, so the stack's Caddy addresses get it too (below). SITE_ORIGIN stays canonical.
    from catalpa_tooling.dev_lan_access import (
        build_localhost_alias_env,
        print_localhost_alias_urls,
    )

    alias_env = build_localhost_alias_env(info, config=config, env_name=env_name)
    if alias_env:
        merged_domain: list[str] = []
        for part in re.split(r"[, ]+", f"{env_add.get('DOMAIN') or ''}, {alias_env['DOMAIN']}"):
            if part.strip() and part.strip() not in merged_domain:
                merged_domain.append(part.strip())
        env_add["DOMAIN"] = ", ".join(merged_domain)
        print_localhost_alias_urls(info, config=config, env_name=env_name)

    # LAN origins are merged after the initial Caddy-address pass.
    apply_django_caddy_site_hosts(env_add, force=True)
    from catalpa_tooling.dev_lan_access import apply_localhost_alias_caddy_addresses

    apply_localhost_alias_caddy_addresses(env_add, info, config=config)

    try:
        storage_volumes = parse_storage_volumes_from_info(info, config)
    except Exception as exc:
        from catalpa_tooling.storage_config import StorageConfigError

        if isinstance(exc, StorageConfigError):
            print(str(exc), file=sys.stderr)
            return None
        raise

    # The one place every compose path's env is built (#149): variables and secret sources for an
    # opted-in project, nothing for one that isn't. Not for a context built from credential
    # markers (`dk <env> render`, `fetch media` pass pgbackrest_env=False): those never run compose with these variables, and
    # a marker-derived value would land in the render's settings, where the render maps the
    # pgBackRest credentials itself.
    if pgbackrest_env:
        from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env_from_compose

        apply_pgbackrest_env_from_compose(config, compose_file, env_add)
        # Same reasoning: secrets the base marks `x-dk-optional: true` get an empty source here
        # when the env has no credential for them, so `up` doesn't refuse (#149 slice 9).
        from catalpa_tooling.optional_secrets import apply_optional_secret_sources

        apply_optional_secret_sources(config, compose_file, env_add)

    return ManagedDeployContext(
        env_name=env_name,
        compose_file=compose_file,
        env_add=dict(env_add),
        docker_host=str(docker_host),
        dc_backup_docker_host=dc_backup_docker_host,
        site_origin=site_origin,
        site_origins=site_origins,
        use_prepulled_registry=use_prepulled_registry,
        image_registry=image_registry,
        info_tag=effective_tag,
        config=config,
        storage_volumes=storage_volumes,
        info=dict(info),
    )


def resolve_compose_file_from_info(info: dict, config: ProjectConfig) -> str | None:
    """Public alias for compose file resolution (same rules as ``dk <env>``)."""
    return _resolve_compose_file_from_info(info, config)
