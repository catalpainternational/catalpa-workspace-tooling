"""Gitignored worktree overlay (``.catalpa-worktree.yaml``) for isolated ``dk dev`` stacks."""

from __future__ import annotations

import copy
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.restic_files import _sanitize_dk_env_for_compose_project_suffix
from catalpa_tooling.site_origin import (
    EXTRA_ALLOWED_HOSTS_KEY,
    EXTRA_CSRF_ORIGINS_KEY,
    PROXY_EXTRA_HOSTS_KEY,
    hostnames_from_origins,
    normalize_site_origin_entry,
    parse_site_origins_from_info,
    project_slug_from_config,
    role_site_origin_from_primary,
)

WORKTREE_MARKER_NAME = ".catalpa-worktree.yaml"
WORKTREES_DIRNAME = ".worktrees"
DEFAULT_BASE_ENV = "dev"
WORKTREE_MARKER_VERSION = 1

# Keys in info.env that pin origins / compose identity; strip so remapped site_origin wins.
_INFO_ENV_KEYS_TO_STRIP = frozenset(
    {
        "compose_project_name",
        "site_origin",
        "domain",
        "bero_origin",
        "django_origin",
        "metabase_origin",
        "metabase_site_origin",
        "caddy_site_address",
        "caddy_django_site_address",
        "caddy_metabase_site_address",
        "wagtailadmin_base_url",
    }
)


class WorktreeOverlayError(ValueError):
    """Invalid worktree marker or slug."""


@dataclass(frozen=True)
class WorktreeOverlay:
    """Parsed ``.catalpa-worktree.yaml`` at a worktree root."""

    version: int
    slug: str
    base_env: str
    compose_project_name: str
    site_origin: str
    parent_repo_root: str | None = None
    branch: str | None = None
    base_ref: str | None = None
    base_commit: str | None = None
    # Every worktree origin, primary first. Empty in markers written before #133: use
    # ``all_site_origins`` rather than reading this directly.
    site_origins: tuple[str, ...] = ()

    @property
    def all_site_origins(self) -> tuple[str, ...]:
        """The primary origin plus any extras recorded at create time (old markers: just one)."""
        rest = tuple(o for o in self.site_origins if o != self.site_origin)
        return (self.site_origin, *rest)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "version": self.version,
            "slug": self.slug,
            "base_env": self.base_env,
            "compose_project_name": self.compose_project_name,
            "site_origin": self.site_origin,
        }
        if len(self.all_site_origins) > 1:
            # Single-origin markers keep today's exact shape.
            out["site_origins"] = list(self.all_site_origins)
        if self.parent_repo_root:
            out["parent_repo_root"] = self.parent_repo_root
        if self.branch:
            out["branch"] = self.branch
        if self.base_ref:
            out["base_ref"] = self.base_ref
        if self.base_commit:
            out["base_commit"] = self.base_commit
        return out


def worktree_marker_path(repo_root: Path) -> Path:
    return Path(repo_root) / WORKTREE_MARKER_NAME


def worktrees_dir(repo_root: Path) -> Path:
    return Path(repo_root) / WORKTREES_DIRNAME


def sanitize_worktree_slug(slug: str) -> str:
    """Compose-safe slug: lowercase ``[a-z0-9_]+`` (hyphens → underscores)."""
    s = (slug or "").strip().lower().replace("-", "_")
    s = re.sub(r"[^a-z0-9_]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        raise WorktreeOverlayError(f"invalid worktree slug: {slug!r}")
    if len(s) > 40:
        s = s[:40].rstrip("_")
    if not s or s[0].isdigit():
        raise WorktreeOverlayError(
            f"worktree slug must start with a letter after sanitization: {slug!r} → {s!r}"
        )
    return s


def dns_label_from_slug(slug: str) -> str:
    """Hostname label from sanitized slug (underscores → hyphens)."""
    return sanitize_worktree_slug(slug).replace("_", "-")


def derive_worktree_compose_project(
    config: ProjectConfig,
    *,
    base_env: str,
    slug: str,
) -> str:
    """``{compose_project_default}_{base_env}_{slug}``."""
    default = config.stack.compose_project_default
    env_sfx = _sanitize_dk_env_for_compose_project_suffix(base_env)
    slug_sfx = sanitize_worktree_slug(slug)
    return f"{default}_{env_sfx}_{slug_sfx}"


def derive_worktree_site_origin(
    config: ProjectConfig,
    *,
    base_env: str,
    slug: str,
) -> str:
    """``https://{project}-{base_env}-{slug}.{site_origin_base}``."""
    project = project_slug_from_config(config)
    env = (base_env or DEFAULT_BASE_ENV).strip().lower()
    label = dns_label_from_slug(slug)
    base = config.dev.site_origin_base.strip().rstrip(".")
    return normalize_site_origin_entry(f"{project}-{env}-{label}.{base}")


def worktree_origin_from_base(base_origin: str, slug: str) -> str | None:
    """Insert ``-{slug}`` after the first label: ``getbero-dev.X`` -> ``getbero-dev-{slug}.X``.

    Returns None (the caller warns and leaves the origin out) for a host with a port or an IP
    address, which have no label to extend. Hostnames are lowercased. A label that would exceed
    63 characters raises :class:`WorktreeOverlayError`. A label that already ends in ``-{slug}`` is
    still suffixed: mapping it to itself would serve the main stack's own host.
    """
    host = hostnames_from_origins([base_origin])[0].lower().rstrip(".")
    if ":" in host or re.fullmatch(r"[0-9.]+", host) or "." not in host:
        return None
    first, _, rest = host.partition(".")
    label = f"{first}-{dns_label_from_slug(slug)}"
    if len(label) > 63:
        raise WorktreeOverlayError(
            f"worktree hostname label {label!r} is {len(label)} characters (DNS allows 63): "
            f"use a shorter worktree slug or a shorter first label in site_origin {base_origin!r}"
        )
    return normalize_site_origin_entry(f"{label}.{rest}")


def extra_worktree_origins(
    info: dict[str, Any], *, slug: str, primary: str
) -> list[str]:
    """Worktree origins for a multi-origin base env, other than ``primary``.

    ``primary`` is derived from the project and env, not from the list, so it stands for the base
    origin that maps to it; every other base origin gets its own. With one base origin (or none)
    the result is empty and ``primary`` is the whole answer, as before #133. When no base origin
    maps to ``primary``, it is an additional origin and all of them are mapped.
    """
    try:
        bases = parse_site_origins_from_info(info)
    except ValueError as exc:
        raise WorktreeOverlayError(f"invalid site_origin in info.yaml: {exc}") from exc
    if len(bases) <= 1:
        return []
    taken = {hostnames_from_origins([primary])[0].lower()}
    out: list[str] = []
    for base in bases:
        mapped = worktree_origin_from_base(base, slug)
        if mapped is None:
            print(
                f"worktree overlay: leaving {base!r} out of the worktree's origins "
                f"(a port or IP address has no label to extend)",
                file=sys.stderr,
            )
            continue
        host = hostnames_from_origins([mapped])[0]
        if host in taken:
            continue
        taken.add(host)
        out.append(mapped)
    return out


def build_worktree_overlay(
    config: ProjectConfig,
    *,
    slug: str,
    base_env: str = DEFAULT_BASE_ENV,
    parent_repo_root: Path | None = None,
    branch: str | None = None,
    base_ref: str | None = None,
    base_commit: str | None = None,
    base_info: dict[str, Any] | None = None,
) -> WorktreeOverlay:
    """Derive a new overlay from project config + slug.

    ``base_info`` (the base env's ``info.yaml``) lets a multi-site env record every worktree origin.
    """
    clean = sanitize_worktree_slug(slug)
    env = (base_env or DEFAULT_BASE_ENV).strip().lower() or DEFAULT_BASE_ENV
    primary = derive_worktree_site_origin(config, base_env=env, slug=clean)
    extras = extra_worktree_origins(base_info, slug=clean, primary=primary) if base_info else []
    return WorktreeOverlay(
        version=WORKTREE_MARKER_VERSION,
        slug=clean,
        base_env=env,
        compose_project_name=derive_worktree_compose_project(
            config, base_env=env, slug=clean
        ),
        site_origin=primary,
        parent_repo_root=str(parent_repo_root.resolve()) if parent_repo_root else None,
        branch=branch.strip() if branch else None,
        base_ref=base_ref.strip() if base_ref else None,
        base_commit=base_commit.strip() if base_commit else None,
        site_origins=(primary, *extras) if extras else (),
    )


def load_worktree_overlay(repo_root: Path) -> WorktreeOverlay | None:
    """Load marker from ``repo_root``, or None if missing."""
    path = worktree_marker_path(repo_root)
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        # Callers handle WorktreeOverlayError; anything else surfaced as a traceback.
        raise WorktreeOverlayError(f"{path}: cannot read worktree marker: {exc}") from exc
    if not isinstance(raw, dict):
        raise WorktreeOverlayError(f"{path}: expected a mapping")
    try:
        version = int(raw.get("version") or WORKTREE_MARKER_VERSION)
        slug = str(raw.get("slug") or "").strip()
        base_env = str(raw.get("base_env") or DEFAULT_BASE_ENV).strip() or DEFAULT_BASE_ENV
        compose = str(raw.get("compose_project_name") or "").strip()
        origin = str(raw.get("site_origin") or "").strip()
        if not slug or not compose or not origin:
            raise WorktreeOverlayError(
                f"{path}: slug, compose_project_name, and site_origin are required"
            )
        parent = raw.get("parent_repo_root")
        branch = raw.get("branch")
        base_ref = raw.get("base_ref")
        base_commit = raw.get("base_commit")
        raw_origins = raw.get("site_origins")
        origins = (
            tuple(normalize_site_origin_entry(str(o)) for o in raw_origins if str(o).strip())
            if isinstance(raw_origins, list)
            else ()
        )
        return WorktreeOverlay(
            version=version,
            slug=sanitize_worktree_slug(slug),
            base_env=base_env,
            compose_project_name=compose,
            site_origin=normalize_site_origin_entry(origin),
            parent_repo_root=str(parent).strip() if parent else None,
            branch=str(branch).strip() if branch else None,
            base_ref=str(base_ref).strip() if base_ref else None,
            base_commit=str(base_commit).strip() if base_commit else None,
            site_origins=origins,
        )
    except (TypeError, ValueError) as exc:
        raise WorktreeOverlayError(f"{path}: {exc}") from exc


def write_worktree_overlay(repo_root: Path, overlay: WorktreeOverlay) -> Path:
    """Write ``.catalpa-worktree.yaml`` under ``repo_root``."""
    path = worktree_marker_path(repo_root)
    path.write_text(
        yaml.safe_dump(overlay.to_dict(), default_flow_style=False, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _strip_origin_keys_from_info_env(info: dict[str, Any]) -> None:
    env_block = info.get("env")
    if not isinstance(env_block, dict):
        return
    for key in list(env_block.keys()):
        if str(key).strip().lower() in _INFO_ENV_KEYS_TO_STRIP:
            del env_block[key]


def apply_worktree_overlay_to_info(
    info: dict[str, Any],
    overlay: WorktreeOverlay,
    *,
    env_name: str,
) -> dict[str, Any] | None:
    """Return a copy of ``info`` remapped for this worktree, or None if not applicable.

    Skips remapping when ``env_name`` is not the overlay base env, or when ``docker_host``
    targets a remote daemon.
    """
    canonical = env_name.strip()
    if canonical != overlay.base_env:
        return None
    docker_host = str(info.get("docker_host") or "").strip()
    if docker_host.lower().startswith("ssh://"):
        print(
            f"worktree overlay: refusing remap for remote env {env_name!r} "
            f"(docker_host={docker_host!r})",
            file=sys.stderr,
        )
        return None

    out = copy.deepcopy(info)
    extras = extra_worktree_origins(info, slug=overlay.slug, primary=overlay.site_origin)
    # One origin stays a plain string, exactly as before #133.
    out["site_origin"] = [overlay.site_origin, *extras] if extras else overlay.site_origin
    if "domain" in out:
        del out["domain"]
    env_block = out.get("env")
    if not isinstance(env_block, dict):
        env_block = {}
        out["env"] = env_block
    _strip_origin_keys_from_info_env(out)
    env_block = out["env"]
    assert isinstance(env_block, dict)
    env_block["compose_project_name"] = overlay.compose_project_name
    return out


def force_worktree_origin_env(
    env_add: dict[str, str],
    *,
    overlay: WorktreeOverlay,
    info: dict[str, Any],
) -> None:
    """Overwrite origin-related compose env keys after normal info/caddy merge.

    ``apply_caddy_site_addresses`` uses ``setdefault``; tracked ``info.env`` values would
    otherwise win. Worktree identity must always follow the overlay.
    """
    from catalpa_tooling.site_origin import (
        domain_env_from_origins,
        local_proxy_role_names,
    )

    primary = overlay.site_origin
    # ``info`` is the remapped info: its site_origin list is [primary, *extra worktree origins].
    site_origins = [
        o
        for o in parse_site_origins_from_info(info)
        if hostnames_from_origins([o])[0].lower() != hostnames_from_origins([primary])[0].lower()
    ]
    origins = [primary, *site_origins]
    roles = local_proxy_role_names(info)
    for role in roles:
        origins.append(role_site_origin_from_primary(primary, role))

    env_add["COMPOSE_PROJECT_NAME"] = overlay.compose_project_name
    env_add["SITE_ORIGIN"] = primary
    env_add["BERO_ORIGIN"] = primary
    env_add["WAGTAILADMIN_BASE_URL"] = primary
    domain_s = domain_env_from_origins(origins)
    if domain_s:
        env_add["DOMAIN"] = domain_s

    env_add["CADDY_SITE_ADDRESS"] = ", ".join(
        f"http://{h}" for h in hostnames_from_origins([primary, *site_origins])
    )
    if "admin" in roles:
        admin_origin = role_site_origin_from_primary(primary, "admin")
        admin_host = hostnames_from_origins([admin_origin])[0]
        env_add["DJANGO_ORIGIN"] = admin_origin
        env_add["CADDY_DJANGO_SITE_ADDRESS"] = f"http://{admin_host}"
    if "stats" in roles:
        stats_origin = role_site_origin_from_primary(primary, "stats")
        stats_host = hostnames_from_origins([stats_origin])[0]
        env_add["METABASE_ORIGIN"] = stats_origin
        env_add["METABASE_SITE_ORIGIN"] = stats_origin
        env_add["CADDY_METABASE_SITE_ADDRESS"] = f"http://{stats_host}"

    extra_hosts = [hostnames_from_origins([o])[0] for o in origins[1:]]
    if extra_hosts:
        env_add["BERO_EXTRA_ALLOWED_HOSTS"] = ", ".join(extra_hosts)
        env_add[EXTRA_ALLOWED_HOSTS_KEY] = ", ".join(extra_hosts)
        env_add[EXTRA_CSRF_ORIGINS_KEY] = ", ".join(origins[1:])
        env_add[PROXY_EXTRA_HOSTS_KEY] = ", ".join(origins[1:])


def worktree_env_mismatch(
    overlay: WorktreeOverlay | None,
    env_name: str,
    info: dict[str, Any] | None,
    *,
    include_remote: bool = False,
) -> bool:
    """True when ``env_name`` is a local env this worktree's overlay does not isolate.

    The overlay remaps only its ``base_env``; any other local env run from the worktree would
    act on the main checkout's stack for that env. Remote envs (``docker_host`` ``ssh://``) are
    never refused: they are not isolated by worktrees at all (``include_remote`` refuses them
    too, for ``tests``, which would build worktree code into a lean CI stack aimed at the host).
    An unreadable ``info`` counts as local.
    """
    if overlay is None or env_name.strip() == overlay.base_env:
        return False
    if include_remote:
        return True
    docker_host = str((info or {}).get("docker_host") or "").strip()
    return not docker_host.lower().startswith("ssh://")


def worktree_env_mismatch_message(
    overlay: WorktreeOverlay, env_name: str, *, what: str
) -> str:
    """Why ``what`` is refused for ``env_name`` here, and the ways out. One text for every caller."""
    env = env_name.strip()
    return (
        f"worktree {overlay.slug!r} isolates only its {overlay.base_env!r} stack; {what} would act "
        f"on the main checkout's {env!r} stack. Use {overlay.base_env!r} here, run {env!r} from "
        f"the main checkout ({overlay.parent_repo_root or '..'}), or make a worktree whose base "
        f"env is {env!r}, with its own compose project, using "
        f"`dk worktree create <name> --base-env {env}` (a worktree has one base env)."
    )
