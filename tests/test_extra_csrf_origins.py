"""#383: one generic key for extra CSRF/CORS origins; ``DJANGO_EXTRA_ORIGINS`` stays out of it.

Stack under test: ``local_proxy.roles: [admin, stats]``, LAN access on, the ``.localhost`` alias
on, plus the same stack inside a worktree overlay. The *route* tests pin what the proxy routes
and Caddy serves; they held before this change and must keep holding. The *key* tests pin the
env a consumer reads.
"""

from __future__ import annotations

from urllib.parse import urlparse

import pytest
import yaml

from catalpa_tooling.local_proxy import local_proxy_routes
from catalpa_tooling.managed_deploy_env import load_managed_deploy_context

_INFO = {
    "name": "local",
    "credentials_decrypt_optional": True,
    "site_origin": "https://app-dev.localdev.temp.build",
    "local_proxy": {"roles": ["admin", "stats"], "lan_access": True, "localhost_alias": True},
}

# Resolved before the change (checked against origin/main): every host the proxy routes.
_EXPECTED_ROUTE_HOSTS = [
    "app-dev.localdev.temp.build",
    "admin.app-dev.localdev.temp.build",
    "stats.app-dev.localdev.temp.build",
    "app-dev.192-168-1-42.lan.localdev.temp.build",
    "admin.app-dev.192-168-1-42.lan.localdev.temp.build",
    "stats.app-dev.192-168-1-42.lan.localdev.temp.build",
    "app-dev.localhost",
    "admin.app-dev.localhost",
    "stats.app-dev.localhost",
]


def _split(value: str) -> list[str]:
    return [p for p in value.replace(",", " ").split() if p]


@pytest.fixture
def ctx(minimal_project, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "catalpa_tooling.dev_lan_access.detect_dev_lan_ipv4", lambda: ["192.168.1.42"]
    )
    monkeypatch.setattr("catalpa_tooling.local_proxy.detect_dev_lan_ipv4", lambda: ["192.168.1.42"])
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(yaml.safe_dump(_INFO), encoding="utf-8")
    loaded = load_managed_deploy_context(minimal_project, "local")
    assert loaded is not None
    return loaded


def test_routes_unchanged(minimal_project, ctx) -> None:
    routes = local_proxy_routes(_INFO, minimal_project, "local", "c", env_add=ctx.env_add)
    assert sorted(r.host for r in routes) == sorted(_EXPECTED_ROUTE_HOSTS)
    # Same list without the resolved env (what ``dk proxy`` sees from info.yaml alone).
    bare = local_proxy_routes(_INFO, minimal_project, "local", "c")
    assert sorted(r.host for r in bare) == sorted(_EXPECTED_ROUTE_HOSTS)


def test_caddy_hosts_unchanged(ctx) -> None:
    assert _split(ctx.env_add["CADDY_DJANGO_SITE_HOSTS"]) == [
        "admin.app-dev.localdev.temp.build",
        "stats.app-dev.localdev.temp.build",
        "admin.app-dev.localhost",
        "stats.app-dev.localhost",
    ]


def test_old_list_keys_keep_their_values(ctx) -> None:
    env = ctx.env_add
    assert _split(env["BERO_EXTRA_ALLOWED_HOSTS"]) == [
        "admin.app-dev.localdev.temp.build",
        "stats.app-dev.localdev.temp.build",
        "app-dev.localhost",
        "admin.app-dev.localhost",
        "stats.app-dev.localhost",
    ]
    assert _split(env["BERO_EXTRA_ORIGINS"]) == [
        "https://app-dev.localhost",
        "https://admin.app-dev.localhost",
        "https://stats.app-dev.localhost",
    ]


def test_new_csrf_key_holds_only_schemed_origins(ctx) -> None:
    origins = _split(ctx.env_add["DJANGO_EXTRA_CSRF_ORIGINS"])
    assert origins
    for origin in origins:
        parsed = urlparse(origin)
        assert parsed.scheme in ("http", "https"), origin
        assert parsed.netloc and not parsed.path, origin
    assert {"https://stats.app-dev.localdev.temp.build", "https://stats.app-dev.localhost"} <= set(
        origins
    )
    # BERO_EXTRA_ORIGINS' alias origins are all in the new key.
    assert set(_split(ctx.env_add["BERO_EXTRA_ORIGINS"])) <= set(origins)


def test_extra_allowed_hosts_mirrors_bero_twin(ctx) -> None:
    env = ctx.env_add
    assert _split(env["DJANGO_EXTRA_ALLOWED_HOSTS"]) == _split(env["BERO_EXTRA_ALLOWED_HOSTS"])
    assert all("://" not in h for h in _split(env["DJANGO_EXTRA_ALLOWED_HOSTS"]))


def test_django_extra_origins_is_not_written(ctx) -> None:
    assert "DJANGO_EXTRA_ORIGINS" not in ctx.env_add


def test_declared_django_extra_origins_still_routes(minimal_project) -> None:
    """A consumer that pins the key in info.yaml for proxy routing keeps that behaviour."""
    info = {
        "site_origin": "https://app-dev.localdev.temp.build",
        "local_proxy": {},
        "env": {"DJANGO_EXTRA_ORIGINS": "api.app-dev.localdev.temp.build"},
    }
    routes = local_proxy_routes(info, minimal_project, "local", "c")
    assert "api.app-dev.localdev.temp.build" in {r.host for r in routes}


def test_worktree_overlay_keys_and_routes(tmp_path, isolated_tooling, monkeypatch) -> None:
    from catalpa_tooling.config import load_project_config
    from catalpa_tooling.worktree_overlay import build_worktree_overlay, write_worktree_overlay
    from tests.helpers import write_dev_env, write_minimal_tooling_tree

    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    config = load_project_config(tmp_path)
    write_worktree_overlay(tmp_path, build_worktree_overlay(config, slug="bar", parent_repo_root=tmp_path))
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        lambda *a, **k: 0,
    )
    loaded = load_managed_deploy_context(config, "dev")
    assert loaded is not None
    env = loaded.env_add
    assert "DJANGO_EXTRA_ORIGINS" not in env
    origins = _split(env["DJANGO_EXTRA_CSRF_ORIGINS"])
    assert origins == [
        "https://admin.minimal-dev-bar.localdev.temp.build",
        "https://stats.minimal-dev-bar.localdev.temp.build",
    ]
    assert _split(env["DJANGO_EXTRA_ALLOWED_HOSTS"]) == _split(env["BERO_EXTRA_ALLOWED_HOSTS"])
    routes = local_proxy_routes(loaded.info, config, "dev", env["COMPOSE_PROJECT_NAME"], env_add=env)
    assert sorted(r.host for r in routes) == [
        "admin.minimal-dev-bar.localdev.temp.build",
        "minimal-dev-bar.localdev.temp.build",
        "stats.minimal-dev-bar.localdev.temp.build",
    ]


def test_each_host_list_caller_unchanged(minimal_project, ctx) -> None:
    """Every caller of the extra-host list sees the same hosts as before the key moved."""
    from catalpa_tooling.context_cli import _env_origins
    from catalpa_tooling.dev_lan_access import localhost_alias_source_hosts

    env = ctx.env_add
    # dev_lan_access: the alias/LAN builder reads env_add; the role hosts must be in its list.
    source = localhost_alias_source_hosts(_INFO, config=minimal_project, env_name="local", env=env)
    assert "admin.app-dev.localdev.temp.build" in source
    assert "stats.app-dev.localdev.temp.build" in source
    # ``dk context``: roles come from the resolved origins; the info.yaml env block adds nothing.
    origins = [urlparse(o).netloc for o in _env_origins(_INFO, minimal_project, "local")]
    assert origins == [
        "app-dev.localdev.temp.build",
        "admin.app-dev.localdev.temp.build",
        "stats.app-dev.localdev.temp.build",
    ]


def test_pinned_django_extra_origins_still_routes_with_roles(minimal_project) -> None:
    """Pinning the legacy key no longer shadows the role hosts in the Caddy host list."""
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "name": "local",
        "credentials_decrypt_optional": True,
        "site_origin": "https://app-dev.localdev.temp.build",
        "local_proxy": {"roles": ["admin", "stats"]},
        "env": {"django_extra_origins": "api.app-dev.localdev.temp.build"},
    }
    (env_dir / "info.yaml").write_text(yaml.safe_dump(info), encoding="utf-8")
    loaded = load_managed_deploy_context(minimal_project, "local")
    assert loaded is not None
    assert loaded.env_add["DJANGO_EXTRA_ORIGINS"] == "api.app-dev.localdev.temp.build"
    assert _split(loaded.env_add["CADDY_DJANGO_SITE_HOSTS"]) == [
        "admin.app-dev.localdev.temp.build",
        "stats.app-dev.localdev.temp.build",
        "api.app-dev.localdev.temp.build",
    ]


def test_legacy_lan_merges_with_overlay_role_hosts(tmp_path, isolated_tooling, monkeypatch) -> None:
    """Legacy host-port LAN (proxy off) extends the overlay's extra hosts instead of replacing them.

    Roles plus legacy LAN is only reachable through the worktree overlay (it writes the role
    hosts whether or not the proxy is on); ``merge_keys`` in ``managed_deploy_env`` guards it.
    """
    from catalpa_tooling.config import load_project_config
    from catalpa_tooling.worktree_overlay import build_worktree_overlay, write_worktree_overlay
    from tests.helpers import write_dev_env, write_minimal_tooling_tree

    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    info_path = tmp_path / "docker" / "envs" / "dev" / "info.yaml"
    info = yaml.safe_load(info_path.read_text(encoding="utf-8"))
    info["local_proxy"] = {"enabled": False, "roles": ["admin", "stats"]}
    info["dev_lan_access"] = True
    info_path.write_text(yaml.safe_dump(info), encoding="utf-8")
    config = load_project_config(tmp_path)
    write_worktree_overlay(tmp_path, build_worktree_overlay(config, slug="bar", parent_repo_root=tmp_path))
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        lambda *a, **k: 0,
    )
    monkeypatch.setattr("catalpa_tooling.dev_lan_access.detect_dev_lan_hosts", lambda: ["192.168.1.42"])
    loaded = load_managed_deploy_context(config, "dev")
    assert loaded is not None
    env = loaded.env_add
    roles = [
        "https://admin.minimal-dev-bar.localdev.temp.build",
        "https://stats.minimal-dev-bar.localdev.temp.build",
    ]
    for key in ("DJANGO_EXTRA_CSRF_ORIGINS", "DK_PROXY_EXTRA_HOSTS"):
        assert set(roles) <= set(_split(env[key])), key
        assert any(o.startswith("http://192.168.1.42:") for o in _split(env[key])), key
    allowed = _split(env["DJANGO_EXTRA_ALLOWED_HOSTS"])
    assert "admin.minimal-dev-bar.localdev.temp.build" in allowed
    assert "192.168.1.42" in allowed
    assert allowed == _split(env["BERO_EXTRA_ALLOWED_HOSTS"])
