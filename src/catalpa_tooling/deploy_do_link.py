"""Link ``dk`` deploy environments to DigitalOcean droplets via ``info.yaml``."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from catalpa_tooling.config import ProjectConfig

DEFAULT_SSH_USER = "root"
#: ``patch_info_docker_host``'s result when it left the file alone (a value it can't edit in place).
DOCKER_HOST_PATCH_REFUSED = 3
_INFO_DO_EXAMPLE = """\
digitalocean:
  droplet_name: my-hostname   # optional; default is {project.name}-{env}
  ssh_user: root              # optional
  disabled: false             # true: manual docker_host only (no droplet / DO DNS API)
  size: s-2vcpu-4gb           # optional; for `dk <env> host create`
  region: sgp1                # optional; for `dk <env> host create`
  image: ubuntu-24-04-x64     # optional; for `dk <env> host create`
  dns_ttl: 3600               # optional; DO A record TTL in seconds (default 300)
  allow_destroy: false        # true: `dk <env> host destroy` may delete this host (disposable envs)
  shared_domains: [example.org]  # optional; zones deliberately in no DO project (no "not assigned" warning)
  firewall: false             # optional; default: cloud firewall dk-<droplet> (SSH/web/ping in, deploy traffic out)
"""


@dataclass(frozen=True)
class EnvDoLink:
    droplet_name: str
    ssh_user: str = DEFAULT_SSH_USER
    explicit_droplet_name: bool = False
    size: str | None = None
    region: str | None = None
    image: str | None = None


@dataclass(frozen=True)
class EnvDoBlock:
    """The ``digitalocean`` block of an env's ``info.yaml``, before droplet-name resolution."""

    droplet_name: str | None = None
    ssh_user: str = DEFAULT_SSH_USER
    size: str | None = None
    region: str | None = None
    image: str | None = None


def normalize_droplet_hostname(name: str) -> str:
    """Return a DigitalOcean-valid droplet hostname (``_`` → ``-``)."""
    return name.replace("_", "-")


def default_droplet_name(config: ProjectConfig, env_name: str) -> str:
    """Default DigitalOcean droplet hostname: ``{project.name}-{env}`` (underscores → hyphens)."""
    return normalize_droplet_hostname(f"{config.meta.name}-{env_name}")


def _env_do_str(raw: dict[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _truthy(value: object) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, int):
        return value != 0
    return False


def is_digitalocean_host_disabled(info: dict[str, Any]) -> bool:
    """True when env ``info.yaml`` opts out of droplet lookup and DO DNS API."""
    raw = info.get("digitalocean")
    if not isinstance(raw, dict):
        return False
    return _truthy(raw.get("disabled"))


def _parse_env_do_block(raw: Any) -> EnvDoBlock:
    """Return the ``digitalocean`` block fields from an env's ``info.yaml``."""
    if not isinstance(raw, dict):
        return EnvDoBlock()
    return EnvDoBlock(
        droplet_name=_env_do_str(raw, "droplet_name"),
        ssh_user=_env_do_str(raw, "ssh_user") or DEFAULT_SSH_USER,
        size=_env_do_str(raw, "size"),
        region=_env_do_str(raw, "region"),
        image=_env_do_str(raw, "image"),
    )


def _link_from_block(block: EnvDoBlock, droplet_name: str, *, explicit: bool) -> EnvDoLink:
    return EnvDoLink(
        droplet_name=droplet_name,
        ssh_user=block.ssh_user,
        size=block.size,
        region=block.region,
        image=block.image,
        explicit_droplet_name=explicit,
    )


def read_env_do_link(info: dict[str, Any]) -> EnvDoLink | None:
    """Parse ``digitalocean`` block when ``droplet_name`` is set explicitly in info.yaml."""
    block = _parse_env_do_block(info.get("digitalocean"))
    if not block.droplet_name:
        return None
    return _link_from_block(block, normalize_droplet_hostname(block.droplet_name), explicit=True)


def resolve_env_do_link(
    config: ProjectConfig,
    env_name: str,
    info: dict[str, Any],
) -> EnvDoLink:
    """Resolve droplet link: explicit ``digitalocean.droplet_name`` or ``{project}-{env}``."""
    link = read_env_do_link(info)
    if link is not None:
        return link
    block = _parse_env_do_block(info.get("digitalocean"))
    return _link_from_block(block, default_droplet_name(config, env_name), explicit=False)


def public_ipv4(droplet: dict[str, Any]) -> str:
    networks = droplet.get("networks") if isinstance(droplet.get("networks"), dict) else {}
    v4 = networks.get("v4") or []
    if not isinstance(v4, list):
        return ""
    for entry in v4:
        if isinstance(entry, dict) and entry.get("type") == "public":
            return str(entry.get("ip_address") or "")
    return ""


def private_ipv4(droplet: dict[str, Any]) -> str:
    networks = droplet.get("networks") if isinstance(droplet.get("networks"), dict) else {}
    v4 = networks.get("v4") or []
    if not isinstance(v4, list):
        return ""
    for entry in v4:
        if isinstance(entry, dict) and entry.get("type") == "private":
            return str(entry.get("ip_address") or "")
    return ""


def droplet_region_slug(droplet: dict[str, Any]) -> str:
    region = droplet.get("region")
    if isinstance(region, dict):
        return str(region.get("slug") or region.get("name") or "")
    return str(region or "")


def format_docker_host(ssh_user: str, ip: str) -> str:
    user = (ssh_user or DEFAULT_SSH_USER).strip() or DEFAULT_SSH_USER
    host = ip.strip()
    if not host:
        return ""
    return f"ssh://{user}@{host}"


def find_droplet_by_name(name: str, *, context: str | None) -> dict[str, Any] | None:
    """Return the first droplet dict whose name matches ``name`` (case-insensitive)."""
    from catalpa_tooling.doctl_binary import run_doctl_json

    target = name.strip().lower()
    if not target:
        return None
    data = run_doctl_json(["compute", "droplet", "list"], context=context)
    if not isinstance(data, list):
        return None
    for item in data:
        if not isinstance(item, dict):
            continue
        existing = str(item.get("name", "")).strip().lower()
        if existing == target:
            return item
    return None


def find_droplet_for_link(
    config: ProjectConfig,
    link: EnvDoLink,
    *,
    context: str | None,
) -> dict[str, Any] | None:
    """Look up droplet by name, scoped to tooling ``digitalocean.project_*`` when set."""
    do_config = config.digitalocean
    if do_config and (do_config.project_id or do_config.project_name):
        from catalpa_tooling.doctl_projects import (
            find_project_droplet_by_name,
            resolve_project_id,
        )

        project_id = resolve_project_id(None, do_config=do_config, context=context)
        return find_project_droplet_by_name(
            project_id,
            link.droplet_name,
            context=context,
        )
    return find_droplet_by_name(link.droplet_name, context=context)


def _orphan_droplet_message(
    config: ProjectConfig,
    link: EnvDoLink,
    *,
    context: str | None,
    env_name: str,
) -> str | None:
    """Return a hint when the droplet exists account-wide but not in the configured project."""
    do_config = config.digitalocean
    if not do_config or not (do_config.project_id or do_config.project_name):
        return None

    global_droplet = find_droplet_by_name(link.droplet_name, context=context)
    if global_droplet is None:
        return None

    from catalpa_tooling.doctl_projects import droplet_urn, resolve_project_id

    droplet_id = int(global_droplet.get("id", 0) or 0)
    if droplet_id <= 0:
        return None

    project_id = resolve_project_id(None, do_config=do_config, context=context)
    project_label = do_config.project_name or project_id
    return (
        f"Droplet {link.droplet_name!r} exists on this account (id {droplet_id}) but is "
        f"not in project {project_label!r}.\n"
        f"Assign it, e.g.:\n"
        f"  doctl projects resources assign {project_id} "
        f"--resource={droplet_urn(droplet_id)!r}\n"
        f"Or resume provisioning: dk {env_name} host create"
    )


def droplet_name_to_env_map(config: ProjectConfig) -> dict[str, str]:
    """Map resolved droplet name (lower) → deploy env directory name."""
    out: dict[str, str] = {}
    for env_name in _list_env_names(config):
        info_path = config.deploy_envs_dir / env_name / "info.yaml"
        if not info_path.is_file():
            continue
        with open(info_path, encoding="utf-8") as f:
            info = yaml.safe_load(f) or {}
        if not isinstance(info, dict):
            info = {}
        link = resolve_env_do_link(config, env_name, info)
        out[link.droplet_name.lower()] = env_name
    return out


def env_for_droplet_name(droplet_name: str, config: ProjectConfig) -> str:
    return droplet_name_to_env_map(config).get(droplet_name.strip().lower(), "")


def _list_env_names(config: ProjectConfig) -> list[str]:
    from catalpa_tooling.remote_deploy import list_deploy_env_names

    return list_deploy_env_names(config.deploy_envs_dir)


def load_env_info(config: ProjectConfig, env_name: str) -> tuple[Path, dict[str, Any]] | None:
    info_path = config.deploy_envs_dir / env_name / "info.yaml"
    if not info_path.is_file():
        print(f"Missing {info_path}", file=sys.stderr)
        return None
    with open(info_path, encoding="utf-8") as f:
        info = yaml.safe_load(f) or {}
    if not isinstance(info, dict):
        info = {}
    return info_path, info


def patch_info_docker_host(
    info_path: Path,
    docker_host: str,
    *,
    dry_run: bool = False,
) -> int:
    """Set ``docker_host`` in ``info.yaml``, changing nothing else in the file (#323): the
    key's own line is replaced (or the key appended), so comments, quoting and layout stay."""
    from catalpa_tooling.yaml_text_edit import UnsupportedEdit, set_top_level_scalar

    if dry_run:
        print(f"dry-run: would set docker_host in {info_path}:", file=sys.stderr)
        print(f"  docker_host: {docker_host}", file=sys.stderr)
        return 0
    with open(info_path, encoding="utf-8", newline="") as f:  # keep CRLF as it is
        text = f.read()
    try:
        new = set_top_level_scalar(text, "docker_host", docker_host)
    except UnsupportedEdit as exc:
        print(
            f"{info_path}: not changed: {exc}. Set docker_host to {docker_host} by hand "
            "(dk won't rewrite the whole file and lose its comments).",
            file=sys.stderr,
        )
        return DOCKER_HOST_PATCH_REFUSED
    if new != text:
        import os
        import shutil
        import tempfile

        fd, tmp = tempfile.mkstemp(dir=info_path.parent, prefix=f".{info_path.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(new)
            shutil.copymode(info_path, tmp)
            os.replace(tmp, info_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    print(f"Updated {info_path}", file=sys.stderr)
    return 0


def _docker_host_ssh_target(docker_host: str) -> str:
    """Return ``user@host`` for comparison, or ``""`` if unparseable."""
    raw = (docker_host or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme and parsed.scheme != "ssh":
            return ""
        host = parsed.hostname or ""
        user = parsed.username or DEFAULT_SSH_USER
        return f"{user}@{host}" if host else ""
    if "@" in raw:
        return raw
    return f"{DEFAULT_SSH_USER}@{raw}" if raw else ""


def _hostname_resolves_to(host: str, ip: str) -> bool:
    """Does ``host`` (a name or an address) resolve to ``ip``? A failed lookup is a no."""
    import socket

    try:
        return ip in {info[4][0] for info in socket.getaddrinfo(host, None, family=socket.AF_INET)}
    except OSError:
        return False


def _compare_docker_host(
    configured: str, resolved: str, *, writing: bool = False, rendered: bool = False
) -> None:
    """Note a ``docker_host`` that points somewhere other than the droplet.

    Same user and a name that resolves to the droplet's address is the same place, not a
    difference. A rendered host's ``docker_host`` is the account's podman socket by design, so
    nothing is compared there (the DNS checks cover that the name reaches the droplet).
    """
    if rendered:
        return
    configured_target = _docker_host_ssh_target(configured)
    resolved_target = _docker_host_ssh_target(resolved)
    if not configured_target or not resolved_target:
        return
    if configured_target != resolved_target:
        user, _, host = configured_target.partition("@")
        resolved_user, _, resolved_ip = resolved_target.partition("@")
        if user == resolved_user and _hostname_resolves_to(host, resolved_ip):
            return
        if writing:
            print(
                f"Note: info.yaml docker_host ({configured!r}) differs from droplet "
                f"({resolved!r}); updating.",
                file=sys.stderr,
            )
        else:
            print(
                f"Note: info.yaml docker_host ({configured!r}) differs from droplet "
                f"({resolved!r}). Run with --write to update, or fix the droplet name.",
                file=sys.stderr,
            )


def _print_configured_docker_host(docker_host: str) -> int:
    value = (docker_host or "").strip()
    if not value:
        return 1
    print(f"docker_host: {value}")
    return 0


def _print_droplet_name_source(
    *,
    config: ProjectConfig,
    env_name: str,
    link: EnvDoLink,
) -> None:
    if link.explicit_droplet_name:
        print(f"Using droplet {link.droplet_name!r} from info.yaml.", file=sys.stderr)
    else:
        print(
            f"Using default droplet name {link.droplet_name!r} "
            f"({config.meta.name!r} + {env_name!r}; override with digitalocean.droplet_name).",
            file=sys.stderr,
        )


def print_host_resolution(
    *,
    link: EnvDoLink,
    droplet: dict[str, Any],
    docker_host: str,
) -> None:
    status = str(droplet.get("status", ""))
    droplet_id = droplet.get("id", "")
    region = droplet_region_slug(droplet)
    pub = public_ipv4(droplet)
    print(f"docker_host: {docker_host}")
    print(
        f"Droplet {link.droplet_name!r} (id {droplet_id}, {region}, {status}, public {pub})",
        file=sys.stderr,
    )


def _verify_droplet(link: EnvDoLink, droplet: dict[str, Any]) -> int:
    status = str(droplet.get("status", ""))
    if status != "active":
        print(
            f"Droplet {link.droplet_name!r} status is {status!r} (expected 'active').",
            file=sys.stderr,
        )
        return 1
    if not public_ipv4(droplet):
        print(
            f"Droplet {link.droplet_name!r} has no public IPv4 yet (status: {status!r}).",
            file=sys.stderr,
        )
        return 1
    return 0


def suggest_host_write_command(env_name: str) -> str:
    return f"dk {env_name} host --write"


def _print_host_provisioning_recovery(
    env_name: str,
    *,
    known_hosts_failed: bool = False,
    dns_sync_failed: bool = False,
    dns_verify_failed: bool = False,
    docker_host_refused: bool = False,
) -> None:
    if docker_host_refused:
        print(
            "The droplet exists, but docker_host is not set in info.yaml: set it by hand as printed "
            "above (`host --write` would refuse again). Then:",
            file=sys.stderr,
        )
    else:
        print("Droplet and docker_host are ready. To finish:", file=sys.stderr)
    if known_hosts_failed:
        print(f"  dk {env_name} host --write", file=sys.stderr)
    if dns_sync_failed:
        print(f"  dk {env_name} host --sync-dns", file=sys.stderr)
    if dns_verify_failed:
        print(f"  dk {env_name} host", file=sys.stderr)


def _finish_host_provisioning(
    config: ProjectConfig,
    env_name: str,
    *,
    context: str | None,
    dry_run: bool = False,
    new_droplet: bool = True,
) -> int:
    """Patch docker_host, register SSH known_hosts, sync DO DNS, verify DNS."""
    failures: list[tuple[str, int]] = []

    host_rc = cmd_env_host(
        config,
        env_name,
        write=True,
        dry_run=dry_run,
        verify_dns=False,
        recovery_env_name=env_name,
    )
    if host_rc == DOCKER_HOST_PATCH_REFUSED:
        failures.append(("docker_host", host_rc))
    elif host_rc != 0:
        failures.append(("known_hosts", host_rc))

    loaded = load_env_info(config, env_name)
    if loaded is None:
        return 1
    _, info = loaded
    link = resolve_env_do_link(config, env_name, info)

    try:
        droplet = find_droplet_for_link(config, link, context=context)
    except SystemExit:
        return 1
    if droplet is None:
        orphan_hint = _orphan_droplet_message(
            config,
            link,
            context=context,
            env_name=env_name,
        )
        if orphan_hint:
            print(orphan_hint, file=sys.stderr)
        else:
            print(
                f"No DigitalOcean droplet named {link.droplet_name!r}.",
                file=sys.stderr,
            )
        return 1

    ip = public_ipv4(droplet)
    if not ip:
        print(
            f"Droplet {link.droplet_name!r} has no public IPv4 yet.",
            file=sys.stderr,
        )
        return 1

    from catalpa_tooling.doctl_firewall import ensure_droplet_firewall, env_firewall_settings

    fw_settings = env_firewall_settings(info)
    if fw_settings is None:
        print("No cloud firewall (digitalocean.firewall: false).", file=sys.stderr)
    elif not new_droplet:
        # An outbound allowlist on a server that is already running could cut off
        # something it relies on, so only a droplet this run made gets one.
        print(
            f"Droplet {link.droplet_name!r} already existed: its cloud firewall is left as it is.",
            file=sys.stderr,
        )
    else:
        fw_rc = ensure_droplet_firewall(
            link.droplet_name, droplet["id"], fw_settings, context=context, dry_run=dry_run
        )
        if fw_rc != 0:
            failures.append(("firewall", fw_rc))

    from catalpa_tooling.host_storage import ensure_do_block_volumes_for_specs
    from catalpa_tooling.storage_config import parse_storage_volumes_from_info

    try:
        storage_specs = parse_storage_volumes_from_info(info, config)
    except Exception as exc:
        from catalpa_tooling.storage_config import StorageConfigError

        if isinstance(exc, StorageConfigError):
            print(str(exc), file=sys.stderr)
            return 1
        raise
    if storage_specs:
        do_rc = ensure_do_block_volumes_for_specs(
            config,
            env_name,
            info,
            storage_specs,
            context=context,
            dry_run=dry_run,
        )
        if do_rc != 0:
            failures.append(("storage", do_rc))

    from catalpa_tooling.doctl_domains import sync_host_dns

    sync_rc = sync_host_dns(
        config,
        info,
        droplet_ip=ip,
        context=context,
        dry_run=dry_run,
    )
    if sync_rc != 0:
        failures.append(("dns_sync", sync_rc))

    dns_rc = _run_host_dns_checks(
        config,
        info,
        expected_ip=ip,
        context=context,
        include_do_api=True,
        env_name=env_name,
    )
    if dns_rc != 0:
        failures.append(("dns_verify", dns_rc))

    if not failures:
        return 0

    _print_host_provisioning_recovery(
        env_name,
        known_hosts_failed=any(name == "known_hosts" for name, _ in failures),
        docker_host_refused=any(name == "docker_host" for name, _ in failures),
        dns_sync_failed=any(name == "dns_sync" for name, _ in failures),
        dns_verify_failed=any(name == "dns_verify" for name, _ in failures),
    )
    return max(rc for _, rc in failures)


#: Stands in for the IP of a droplet a dry run does not create.
DRY_RUN_DROPLET_IP = "<droplet-ip>"


def _dry_run_finish_provisioning(
    config: ProjectConfig,
    env_name: str,
    *,
    context: str | None,
    droplet_ip: str | None = None,
) -> int:
    """What ``_finish_host_provisioning`` does after the droplet exists, printed and not done:
    the ``docker_host`` patch, ``known_hosts``, the cloud firewall, DigitalOcean block volumes and
    DNS (#326). The droplet isn't made, so its IP is a placeholder and nothing here asks
    DigitalOcean about it; DNS, which has to list the account's domains, falls back to naming the
    hostnames when ``doctl`` can't."""
    loaded = load_env_info(config, env_name)
    if loaded is None:
        return 1
    info_path, info = loaded
    link = resolve_env_do_link(config, env_name, info)
    ip = droplet_ip or DRY_RUN_DROPLET_IP  # a droplet that exists has a real IP (#355)
    docker_host = format_docker_host(link.ssh_user, ip)
    print("dry-run: then, once the droplet is active:", file=sys.stderr)

    rc = patch_info_docker_host(info_path, docker_host, dry_run=True)
    print(
        f"dry-run: would register {ip}'s SSH host key in known_hosts (waits for sshd to answer)",
        file=sys.stderr,
    )
    print(
        f"dry-run: for a droplet made by this run (not a reused one), would record docker_group_gid in {info_path}",
        file=sys.stderr,
    )

    from catalpa_tooling.doctl_firewall import ensure_droplet_firewall, env_firewall_settings

    fw_settings = env_firewall_settings(info)
    if fw_settings is None:
        print("dry-run: no cloud firewall (digitalocean.firewall: false).", file=sys.stderr)
    else:
        print("dry-run: for a droplet made by this run (a reused droplet keeps its firewall):", file=sys.stderr)
        ensure_droplet_firewall(link.droplet_name, "<droplet-id>", fw_settings, context=context, dry_run=True)

    from catalpa_tooling.host_storage import resolve_do_volume_names
    from catalpa_tooling.storage_config import StorageConfigError, parse_storage_volumes_from_info

    try:
        storage_specs = parse_storage_volumes_from_info(info, config)
    except StorageConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for key, vol_name in resolve_do_volume_names(info, storage_specs, droplet_name=link.droplet_name).items():
        spec = storage_specs[key].digitalocean
        print(
            f"dry-run: would create (or reuse) DigitalOcean volume {vol_name} ({spec.size_gib} GiB), "
            f"attach it to the droplet and mount it at {storage_specs[key].path}",
            file=sys.stderr,
        )

    from catalpa_tooling.doctl_binary import DoctlCommandError, DoctlNotFoundError
    from catalpa_tooling.doctl_domains import DnsConfigError, _do_hostnames, sync_host_dns

    try:
        dns_rc = sync_host_dns(config, info, droplet_ip=ip, context=context, dry_run=True)
    except (DoctlCommandError, DoctlNotFoundError) as exc:
        # Which names are in DigitalOcean's domains needs a login; the plan can still say which
        # names it would try.
        try:
            names = _do_hostnames(info, action="sync", quiet=True)
        except DnsConfigError as e:
            print(str(e), file=sys.stderr)
            return 1
        print(
            f"dry-run: DNS: could not ask DigitalOcean which domains it manages ({exc}); would point "
            f"{', '.join(names) if names else 'no hostnames'} at the new IP where DigitalOcean manages the zone",
            file=sys.stderr,
        )
        dns_rc = 0
    print(
        f"dry-run: then check public DNS for those names against {ip} (`dk {env_name} host` repeats the check)",
        file=sys.stderr,
    )
    return rc or dns_rc


def _print_no_doctl_hints(
    *,
    env_name: str,
    link: EnvDoLink,
    info_path: Path,
) -> None:
    print(
        f"No docker_host in {info_path} and doctl is not available.",
        file=sys.stderr,
    )
    print(
        f"Expected droplet: {link.droplet_name!r}. "
        f"Install doctl and re-run `dk {env_name} host`, or set docker_host manually.",
        file=sys.stderr,
    )
    print(f"Optional override in info.yaml:\n{_INFO_DO_EXAMPLE}", file=sys.stderr)


def _run_host_dns_checks(
    config: ProjectConfig,
    info: dict[str, Any],
    *,
    expected_ip: str,
    context: str | None,
    include_do_api: bool,
    env_name: str | None = None,
) -> int:
    """Run DO API and/or public DNS verification; aggregate failures."""
    failures: list[int] = []

    if include_do_api:
        from catalpa_tooling.doctl_domains import verify_host_dns

        rc = verify_host_dns(config, info, droplet_ip=expected_ip, context=context)
        if rc != 0:
            failures.append(rc)

    from catalpa_tooling.dns_resolve import verify_public_dns_from_info

    rc = verify_public_dns_from_info(
        info,
        expected_ip,
        recovery_env_name=env_name,
    )
    if rc != 0:
        failures.append(rc)

    return 1 if failures else 0


def _cmd_env_host_manual(
    config: ProjectConfig,
    env_name: str,
    info: dict[str, Any],
    *,
    configured_host: str,
    write: bool = False,
    verify_dns: bool = True,
    check_remote: bool = False,
    do_lookup_missed: bool = False,
) -> int:
    """Verify manual ``docker_host`` and optional public DNS (no droplet / doctl DNS API)."""
    from catalpa_tooling.dc_backup.paths import INFO_DC_BACKUP_DOCKER_HOST

    if write:
        if is_digitalocean_host_disabled(info):
            print(
                f"dk {env_name} host --write is not available when digitalocean.disabled is set; "
                "edit docker_host in info.yaml manually.",
                file=sys.stderr,
            )
        else:
            print(
                f"dk {env_name} host --write requires a DigitalOcean droplet; "
                "edit docker_host in info.yaml manually, or create a droplet with "
                f"`dk {env_name} host create`.",
                file=sys.stderr,
            )
        return 1

    if is_digitalocean_host_disabled(info):
        print(
            "DigitalOcean host integration disabled for this environment "
            "(digitalocean.disabled).",
            file=sys.stderr,
        )
    elif do_lookup_missed:
        print(
            "No matching DigitalOcean droplet; using configured docker_host from info.yaml. "
            "Set digitalocean.disabled: true to skip doctl permanently.",
            file=sys.stderr,
        )

    value = configured_host.strip()
    if not value:
        print(
            f"docker_host is not set; configure it in docker/envs/{env_name}/info.yaml.",
            file=sys.stderr,
        )
        return 1

    try:
        from catalpa_tooling.dns_resolve import docker_host_expected_ipv4

        expected_ip = docker_host_expected_ipv4(value)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1

    print(f"docker_host: {value}")
    backup_host = str(info.get(INFO_DC_BACKUP_DOCKER_HOST, "") or "").strip()
    if backup_host:
        print(f"{INFO_DC_BACKUP_DOCKER_HOST}: {backup_host}")
    site_origin = info.get("site_origin")
    if site_origin is not None and site_origin != "" and site_origin != []:
        print(f"site_origin: {site_origin}")

    dns_rc = 0
    if verify_dns:
        dns_rc = _run_host_dns_checks(
            config,
            info,
            expected_ip=expected_ip,
            context=None,
            include_do_api=False,
            env_name=env_name,
        )

    remote_rc = 0
    if check_remote:
        remote_rc = _probe_manual_hosts_remote(
            docker_host=value,
            dc_backup_docker_host=backup_host or None,
            env_name=env_name,
        )

    if dns_rc != 0:
        return dns_rc
    return remote_rc


@dataclass(frozen=True)
class TimedatectlInfo:
    timezone: str | None
    ntp_synchronized: bool | None
    system_clock_synchronized: bool | None


def parse_timedatectl_show(text: str) -> TimedatectlInfo:
    """Parse ``timedatectl show -p Timezone -p NTPSynchronized -p SystemClockSynchronized``."""
    tz: str | None = None
    ntp: bool | None = None
    sys_clock: bool | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if key == "Timezone":
            tz = val or None
        elif key == "NTPSynchronized":
            ntp = val.lower() in ("yes", "true", "1")
        elif key == "SystemClockSynchronized":
            sys_clock = val.lower() in ("yes", "true", "1")
    return TimedatectlInfo(timezone=tz, ntp_synchronized=ntp, system_clock_synchronized=sys_clock)


def parse_timedatectl_status(text: str) -> TimedatectlInfo:
    """Fallback parse of ``timedatectl status`` human output."""
    tz: str | None = None
    ntp: bool | None = None
    sys_clock: bool | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        lower = line.lower()
        if "time zone:" in lower or "timezone:" in lower:
            # e.g. "Time zone: Asia/Dili (…)"
            _, _, rest = line.partition(":")
            tz = rest.strip().split()[0] if rest.strip() else None
        elif "system clock synchronized:" in lower:
            sys_clock = "yes" in lower.split(":", 1)[-1].lower()
        elif lower.startswith("ntp service:") or "ntp enabled:" in lower:
            pass
        elif "ntp synchronized:" in lower or "synchronized to ntp" in lower:
            ntp = "yes" in lower.split(":", 1)[-1].lower()
    return TimedatectlInfo(timezone=tz, ntp_synchronized=ntp, system_clock_synchronized=sys_clock)


def _probe_one_host_remote(
    label: str, docker_host_url: str, *, env_name: str
) -> TimedatectlInfo | None:
    """SSH reachability, timedatectl and Docker log rotation; clock info or None if unreachable."""
    from catalpa_tooling.dc_backup.ssh_install import remote_run_capture
    from catalpa_tooling.ssh_known_hosts import ensure_ssh_known_host_for_docker_host
    from catalpa_tooling.systemd_remote_install import parse_docker_host_to_ssh_target

    try:
        ssh = parse_docker_host_to_ssh_target(docker_host_url)
    except ValueError as e:
        print(f"remote {label}: invalid host ({e})", file=sys.stderr)
        return None

    kh = ensure_ssh_known_host_for_docker_host(
        docker_host_url if "://" in docker_host_url else f"ssh://{docker_host_url}"
    )
    if kh != 0:
        print(f"remote {label}: could not register SSH host key", file=sys.stderr)
        return None

    ping = remote_run_capture(ssh, "true", dry_run=False)
    if ping.returncode != 0:
        print(f"remote {label}: unreachable", file=sys.stderr)
        return None

    show = remote_run_capture(
        ssh,
        "timedatectl show -p Timezone -p NTPSynchronized -p SystemClockSynchronized",
        dry_run=False,
    )
    info = parse_timedatectl_show(show.stdout or "")
    if show.returncode != 0 or info.timezone is None:
        status = remote_run_capture(ssh, "timedatectl status", dry_run=False)
        if status.returncode == 0:
            info = parse_timedatectl_status(status.stdout or "")

    tz = info.timezone or "?"
    ntp_s = (
        "yes"
        if info.ntp_synchronized is True
        else ("no" if info.ntp_synchronized is False else "?")
    )
    sys_s = (
        "yes"
        if info.system_clock_synchronized is True
        else ("no" if info.system_clock_synchronized is False else "?")
    )
    print(
        f"remote {label}: reachable; timezone={tz}; "
        f"NTPSynchronized={ntp_s}; SystemClockSynchronized={sys_s}",
        flush=True,
    )
    if info.ntp_synchronized is False or info.system_clock_synchronized is False:
        print(
            f"warning: remote {label} clock may not be NTP-synchronized "
            f"(check timedatectl on the host).",
            file=sys.stderr,
        )

    from catalpa_tooling.docker_logging import probe_host_logging, report_host_logging

    # Advisory like the clock check: an uncapped container log fills the disk (#109).
    log_status = probe_host_logging(ssh)
    if log_status is not None:
        report_host_logging(label, log_status, env_name=env_name)
    return info


def _probe_manual_hosts_remote(
    *,
    docker_host: str,
    dc_backup_docker_host: str | None,
    env_name: str,
) -> int:
    """Probe app (+ optional backup) hosts; advisory clock warnings; 0 unless SSH hard-fail."""
    app_info = _probe_one_host_remote("app", docker_host, env_name=env_name)
    backup_info: TimedatectlInfo | None = None
    if dc_backup_docker_host:
        backup_info = _probe_one_host_remote(
            "dc_backup", dc_backup_docker_host, env_name=env_name
        )

    if (
        app_info
        and backup_info
        and app_info.timezone
        and backup_info.timezone
        and app_info.timezone != backup_info.timezone
    ):
        print(
            f"warning: app timezone {app_info.timezone!r} differs from "
            f"dc_backup timezone {backup_info.timezone!r} "
            "(offsite OnCalendar uses each host's local time).",
            file=sys.stderr,
        )

    # Unreachable backup/app is advisory for v1 (status still useful offline).
    return 0


def cmd_env_host(
    config: ProjectConfig,
    env_name: str,
    *,
    write: bool = False,
    dry_run: bool = False,
    verify_dns: bool = True,
    sync_dns: bool = False,
    check_remote: bool = False,
    recovery_env_name: str | None = None,
) -> int:
    """Resolve droplet IP for ``env_name`` and print or patch ``docker_host`` in info.yaml."""
    from catalpa_tooling.doctl_binary import (
        DoctlCommandError,
        DoctlNotFoundError,
        print_doctl_required,
        try_resolve_doctl_binary,
    )

    loaded = load_env_info(config, env_name)
    if loaded is None:
        return 1
    info_path, info = loaded
    link = resolve_env_do_link(config, env_name, info)
    configured_host = str(info.get("docker_host") or "").strip()
    do_disabled = is_digitalocean_host_disabled(info)
    from catalpa_tooling.fcos.settings import runtime_of

    rendered = runtime_of(info) == "quadlet"
    if rendered and write:
        print(
            f"dk {env_name} host --write: not for a rendered host. Its docker_host is the "
            "account's podman socket (set by `host create`), not root@<droplet address>.",
            file=sys.stderr,
        )
        return 0

    if do_disabled:
        return _cmd_env_host_manual(
            config,
            env_name,
            info,
            configured_host=configured_host,
            write=write,
            verify_dns=verify_dns,
            check_remote=check_remote,
        )

    if write and not dry_run and try_resolve_doctl_binary() is None:
        print(
            f"dk {env_name} host --write requires the official doctl binary on PATH (or DOCTL_BIN).",
            file=sys.stderr,
        )
        print_doctl_required(None)
        return 1

    do_config = config.digitalocean
    context = do_config.context if do_config else None

    if try_resolve_doctl_binary() is None:
        if configured_host:
            return _cmd_env_host_manual(
                config,
                env_name,
                info,
                configured_host=configured_host,
                write=write,
                verify_dns=verify_dns,
                check_remote=check_remote,
            )
        _print_no_doctl_hints(env_name=env_name, link=link, info_path=info_path)
        return 1

    _print_droplet_name_source(config=config, env_name=env_name, link=link)

    if dry_run and write:
        print(
            f"dry-run: would look up droplet {link.droplet_name!r} and patch {info_path}",
            file=sys.stderr,
        )
        return 0

    try:
        droplet = find_droplet_for_link(config, link, context=context)
    except SystemExit:
        return 1
    except DoctlNotFoundError as e:
        if configured_host and not write:
            return _cmd_env_host_manual(
                config,
                env_name,
                info,
                configured_host=configured_host,
                write=False,
                verify_dns=verify_dns,
                check_remote=check_remote,
            )
        print(
            f"dk {env_name} host requires the official doctl binary on PATH (or DOCTL_BIN).",
            file=sys.stderr,
        )
        print_doctl_required(e)
        return 1
    except DoctlCommandError as e:
        print(str(e), file=sys.stderr)
        return e.returncode

    if droplet is None:
        if configured_host:
            orphan_hint = _orphan_droplet_message(
                config,
                link,
                context=context,
                env_name=env_name,
            )
            if orphan_hint:
                print(orphan_hint, file=sys.stderr)
            return _cmd_env_host_manual(
                config,
                env_name,
                info,
                configured_host=configured_host,
                write=write,
                verify_dns=verify_dns,
                check_remote=check_remote,
                do_lookup_missed=True,
            )
        orphan_hint = _orphan_droplet_message(
            config,
            link,
            context=context,
            env_name=env_name,
        )
        if orphan_hint:
            print(orphan_hint, file=sys.stderr)
        else:
            print(
                f"No DigitalOcean droplet named {link.droplet_name!r}. "
                f"Create one, e.g.:\n  dk {env_name} host create",
                file=sys.stderr,
            )
        return 1

    rc = _verify_droplet(link, droplet)
    if rc != 0:
        return rc

    ip = public_ipv4(droplet)
    docker_host = format_docker_host(link.ssh_user, ip)
    print_host_resolution(link=link, droplet=droplet, docker_host=docker_host)

    if configured_host:
        _compare_docker_host(configured_host, docker_host, writing=write, rendered=rendered)

    # host --write only refreshes docker_host; DNS checks run on plain `dk <env> host`
    # and after `host create` (which syncs DO A records first).
    if sync_dns:
        from catalpa_tooling.doctl_domains import sync_host_dns

        rc = sync_host_dns(
            config,
            info,
            droplet_ip=ip,
            context=context,
            dry_run=dry_run,
        )
        if rc == 0 and rendered:
            # The other half of what `host create --no-dns` left for later.
            from catalpa_tooling.fcos.host_create import _docker_host_ip_replaced

            _docker_host_ip_replaced(info_path, ip, dry_run=dry_run)
            from catalpa_tooling.ssh_known_hosts import alias_known_host, ssh_host_from_docker_host

            name = ssh_host_from_docker_host(str(info.get("docker_host") or ""))
            if name and not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", name):
                if dry_run:
                    print(f"dry-run: would give {name!r} the SSH host key of {ip}", file=sys.stderr)
                else:
                    # The name now reaches this droplet: it gets the droplet's keys (a no-op when
                    # `host create` already registered them; skipped when docker_host names an IP).
                    from catalpa_tooling.fcos.host import Host

                    if alias_known_host(name, ip, port=Host(ip).port) != 0:
                        print(
                            f"couldn't copy {ip}'s host key to {name!r}; if ssh to {name} reports a "
                            f"changed key, check it's {ip}'s and run `ssh-keygen -R {name}`.",
                            file=sys.stderr,
                        )
        return rc

    if verify_dns and not write:
        dns_rc = _run_host_dns_checks(
            config,
            info,
            expected_ip=ip,
            context=context,
            include_do_api=True,
            env_name=env_name,
        )
        if dns_rc != 0:
            return dns_rc

    if write:
        rc = patch_info_docker_host(info_path, docker_host, dry_run=dry_run)
        if rc != 0:
            return rc
        from catalpa_tooling.ssh_known_hosts import ensure_ssh_known_host_for_docker_host

        return ensure_ssh_known_host_for_docker_host(
            docker_host,
            dry_run=dry_run,
            recovery_env_name=recovery_env_name or env_name,
        )

    if check_remote:
        from catalpa_tooling.dc_backup.paths import INFO_DC_BACKUP_DOCKER_HOST

        backup = str(info.get(INFO_DC_BACKUP_DOCKER_HOST, "") or "").strip()
        return _probe_manual_hosts_remote(
            docker_host=configured_host or docker_host,
            dc_backup_docker_host=backup or None,
            env_name=env_name,
        )
    return 0


def droplet_name_for_env(config: ProjectConfig, env_name: str) -> str | None:
    """Return resolved droplet name for ``env_name``, or None if info.yaml is missing."""
    loaded = load_env_info(config, env_name)
    if loaded is None:
        return None
    _, info = loaded
    return resolve_env_do_link(config, env_name, info).droplet_name


def _host_create_parser(env_name: str) -> argparse.ArgumentParser:
    from catalpa_tooling.host_create_args import add_host_create_arguments

    p = argparse.ArgumentParser(
        prog=f"dk {env_name} host create",
        description=(
            "Create the DigitalOcean droplet for this environment, wait until active, "
            "then update docker_host in info.yaml."
        ),
    )
    add_host_create_arguments(p, "compose")
    return p


def _dry_run_find_existing_droplet(name: str, *, context: str | None) -> dict[str, Any] | None:
    """The droplet a real ``host create`` would find and reuse (#355), by the same read-only
    ``doctl compute droplet list``. Without a doctl login (or doctl) the plan still prints: it
    says the lookup couldn't be made and assumes a new droplet."""
    from catalpa_tooling.doctl_binary import DoctlCommandError, DoctlNotFoundError

    try:
        return find_droplet_by_name(name, context=context)
    except (DoctlCommandError, DoctlNotFoundError) as exc:
        print(
            f"dry-run: could not look up whether droplet {name!r} already exists ({exc}); "
            "the plan below assumes it doesn't.",
            file=sys.stderr,
        )
        return None


def cmd_env_host_create(
    config: ProjectConfig,
    env_name: str,
    argv: list[str],
    *,
    global_dry_run: bool = False,
    deprecation_message: str | None = None,
) -> int:
    """Create env droplet (always wait), then patch ``docker_host`` in info.yaml."""
    from catalpa_tooling.doctl_binary import ensure_doctl_available
    from catalpa_tooling.doctl_droplets import create_droplet
    from catalpa_tooling.doctl_projects import (
        resolve_project_id,
        resolve_project_id_dry_run,
    )

    if deprecation_message:
        print(deprecation_message, file=sys.stderr)

    if "--wait" in argv or "--no-wait" in argv:
        print(
            f"dk {env_name} host create always waits for the droplet to become active; "
            "do not pass --wait or --no-wait.",
            file=sys.stderr,
        )
        return 1

    loaded = load_env_info(config, env_name)
    if loaded is None:
        return 1
    info_path, info = loaded

    if is_digitalocean_host_disabled(info):
        print(
            f"dk {env_name} host create is not available when digitalocean.disabled is set "
            "in info.yaml. Remove the flag or set disabled: false to provision on DigitalOcean.",
            file=sys.stderr,
        )
        return 1

    from catalpa_tooling.fcos.settings import FcosConfigError, runtime_of

    try:
        quadlet = runtime_of(info) == "quadlet"
    except FcosConfigError as exc:
        print(f"{info_path}: {exc}", file=sys.stderr)
        return 1
    if quadlet:
        # A rendered host: its own volume, the render's Ignition, then `host provision`.
        from catalpa_tooling.fcos.host_create import cmd_quadlet_host_create

        return cmd_quadlet_host_create(config, env_name, info_path, info, argv, global_dry_run=global_dry_run)

    p = _host_create_parser(env_name)
    # QUICKSTART tells operators to put create-only flags after `--` so the top-level
    # parser leaves them alone; argparse would then read them as stray positionals.
    ns, rest = p.parse_known_args([a for a in argv if a != "--"])
    if rest:
        p.error(f"unrecognized arguments: {' '.join(rest)}")

    dry_run = global_dry_run or ns.dry_run

    link = resolve_env_do_link(config, env_name, info)
    _print_droplet_name_source(config=config, env_name=env_name, link=link)

    do_config = config.digitalocean
    context = ns.context or (do_config.context if do_config else None)
    from catalpa_tooling.doctl_projects import describe_do_target

    print(describe_do_target(ns.project, do_config=do_config, context=context, context_flag=ns.context), file=sys.stderr)

    overridden = _with_do_overrides(config, project=ns.project, context=ns.context)
    existing: dict[str, Any] | None = None
    if dry_run:
        try:
            project_id = resolve_project_id_dry_run(ns.project, do_config=do_config)
        except SystemExit:
            return 1
        existed = False
        existing = _dry_run_find_existing_droplet(link.droplet_name, context=context)
        if existing is not None and ns.no_reuse_existing:
            print(
                f"dry-run: droplet {link.droplet_name!r} already exists (id {existing.get('id')}) and "
                "--no-reuse-existing is set: the real run would stop here. "
                "Choose another name or remove the existing droplet.",
                file=sys.stderr,
            )
            return 1
    else:
        from catalpa_tooling.doctl_binary import DoctlCommandError

        ensure_doctl_available()
        try:
            project_id = resolve_project_id(ns.project, do_config=do_config, context=context)
            # Anywhere in the account, not only in the project: `create_droplet` reuses a
            # droplet of this name from outside the project too, and moves it in.
            existed = (
                find_droplet_for_link(overridden, link, context=context) is not None
                or find_droplet_by_name(link.droplet_name, context=context) is not None
            )
        except SystemExit:
            return 1
        except DoctlCommandError as e:
            if "access token is required" in str(e).lower():
                print(str(e), file=sys.stderr)  # a login problem; the message says what to run
            else:
                print(f"Could not look up droplet {link.droplet_name!r}: {e}", file=sys.stderr)
            return 1

    if dry_run and existing is not None:
        from catalpa_tooling.doctl_droplets import report_existing_droplet_for_dry_run

        try:
            report_existing_droplet_for_dry_run(
                existing, link.droplet_name,
                size=ns.size, image=ns.image, region=ns.region,
                env_size=link.size, env_region=link.region, env_image=link.image,
                do_config=do_config,
            )  # fmt: skip
        except SystemExit as exc:  # a missing size or region, as the real run's create step says
            return int(exc.code or 1)
        rc = 0
    else:
        rc = create_droplet(
            link.droplet_name,
            size=ns.size,
            image=ns.image,
            region=ns.region,
            env_size=link.size,
            env_region=link.region,
            env_image=link.image,
            project_id=project_id,
            ssh_keys=tuple(ns.ssh_keys),
            timezone=ns.timezone,
            context=context,
            wait=True,
            dry_run=dry_run,
            do_config=do_config,
            for_env=None,
            enable_monitoring=False if ns.no_monitoring else None,
            reuse_existing=not ns.no_reuse_existing,
        )
    if rc != 0:
        return rc
    if dry_run:
        return _dry_run_finish_provisioning(
            overridden, env_name, context=context,
            droplet_ip=(public_ipv4(existing) or None) if existing is not None else None,
        )  # fmt: skip
    if not existed:
        # Only a droplet this run built has the bundled cloud-config's docker group: one it reused
        # keeps whatever ID it has, so an older host never gets the marker.
        record_docker_group_gid(config.deploy_envs_dir / env_name / "info.yaml")
    return _finish_host_provisioning(
        overridden,
        env_name,
        context=context,
        dry_run=False,
        new_droplet=not existed,
    )


def record_docker_group_gid(info_path: Path, gid: int | None = None) -> None:
    """Set ``docker_group_gid`` in ``info.yaml`` (the ID the cloud-config gave the new host's
    ``docker`` group), keeping the file's comments. A compose render reads it instead of
    ``env.zabbix_docker_group_gid``, which still wins when set."""
    import re

    from catalpa_tooling.cloud_config.render import DOCKER_GROUP_GID

    line = f"docker_group_gid: {DOCKER_GROUP_GID if gid is None else gid}"
    text = info_path.read_text(encoding="utf-8")
    new, n = re.subn(r"(?m)^docker_group_gid:.*$", line, text, count=1)
    if n == 0:
        new = text + ("" if text.endswith("\n") or not text else "\n") + line + "\n"
    if new != text:
        info_path.write_text(new, encoding="utf-8")
    print(f"Recorded {line} in {info_path}: a compose render uses it as the host's docker group.", file=sys.stderr)


def _with_do_overrides(
    config: ProjectConfig, *, project: str | None, context: str | None
) -> ProjectConfig:
    """``config`` with ``host create --project/--context`` applied, so the steps after the
    droplet exists (docker_host, DNS) look in the same account and project it was made in."""
    import dataclasses

    from catalpa_tooling.config import DigitalOceanConfig

    if not project and not context:
        return config
    base = config.digitalocean or DigitalOceanConfig(
        project_name=None, project_id=None, context=None, timezone=None,
        region=None, size=None, image=None, ssh_keys=None,
    )  # fmt: skip
    changes: dict[str, str | None] = {}
    if project:
        changes.update(project_name=project, project_id=None)
    if context:
        changes["context"] = context
    return dataclasses.replace(config, digitalocean=dataclasses.replace(base, **changes))
