"""``local_proxy.localhost_alias``: extra ``*.localhost`` names for the Claude desktop browser pane (#335)."""

from __future__ import annotations

import pytest
import yaml

from catalpa_tooling import local_proxy
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.dev_lan_access import (
    apply_localhost_alias_caddy_addresses,
    build_localhost_alias_env,
    collect_localhost_alias_hosts,
    localhost_alias_enabled,
    localhost_alias_for,
    print_localhost_alias_urls,
)
from catalpa_tooling.local_proxy import LocalProxyRoute, local_proxy_routes, route_id_for_host
from catalpa_tooling.managed_deploy_env import load_managed_deploy_context

_BASE = {
    "site_origin": "https://ambulancia-dev.localdev.temp.build",
    "local_proxy": {"roles": ["admin"]},
    "env": {"compose_project_name": "ambulancia_dev"},
}
_OPT_IN = {**_BASE, "local_proxy": {"roles": ["admin"], "localhost_alias": True}}


def test_alias_names() -> None:
    assert localhost_alias_for("catalpa-bero-dev.localdev.temp.build") == "catalpa-bero-dev.localhost"
    assert (
        localhost_alias_for("admin.catalpa-bero-dev.localdev.temp.build")
        == "admin.catalpa-bero-dev.localhost"
    )
    assert localhost_alias_for("app.example.org") == "app.localhost"
    assert localhost_alias_for("foo.localhost") == ""
    assert localhost_alias_for("localhost") == ""


def test_enabled_needs_opt_in_and_local_proxy() -> None:
    assert localhost_alias_enabled(_BASE) is False
    assert localhost_alias_enabled(_OPT_IN) is True
    assert localhost_alias_enabled({**_OPT_IN, "docker_host": "ssh://u@h"}) is False
    assert localhost_alias_enabled({"local_proxy": False, "dev_lan_access": True}) is False


def test_routes_without_opt_in_are_unchanged(minimal_config: ProjectConfig) -> None:
    assert local_proxy_routes(_BASE, minimal_config, "dev", "ambulancia_dev") == [
        LocalProxyRoute(
            route_id=route_id_for_host(minimal_config, "dev", "ambulancia-dev.localdev.temp.build"),
            host="ambulancia-dev.localdev.temp.build",
            upstream_dial="ambulancia_dev-proxy:80",
        ),
        LocalProxyRoute(
            route_id=route_id_for_host(
                minimal_config, "dev", "admin.ambulancia-dev.localdev.temp.build"
            ),
            host="admin.ambulancia-dev.localdev.temp.build",
            upstream_dial="ambulancia_dev-proxy:80",
        ),
    ]


def test_routes_with_opt_in_add_aliases_without_host_rewrite(
    minimal_config: ProjectConfig,
) -> None:
    base = local_proxy_routes(_BASE, minimal_config, "dev", "ambulancia_dev")
    routes = local_proxy_routes(_OPT_IN, minimal_config, "dev", "ambulancia_dev")
    assert routes[:2] == base
    assert routes[2:] == [
        LocalProxyRoute(
            route_id=f"{base[0].route_id}-localhost",
            host="ambulancia-dev.localhost",
            upstream_dial="ambulancia_dev-proxy:80",
        ),
        LocalProxyRoute(
            route_id=f"{base[1].route_id}-localhost",
            host="admin.ambulancia-dev.localhost",
            upstream_dial="ambulancia_dev-proxy:80",
        ),
    ]


def test_down_removes_alias_routes(
    minimal_config: ProjectConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    removed: list[str] = []
    monkeypatch.setattr(
        local_proxy, "remove_route", lambda rid, dry_run=False: removed.append(rid) or 0
    )
    rc = local_proxy.sync_local_proxy_for_compose_action(
        _OPT_IN, minimal_config, "dev", ["down"], {"COMPOSE_PROJECT_NAME": "ambulancia_dev"}
    )
    assert rc == 0
    expected = [
        r.route_id for r in local_proxy_routes(_OPT_IN, minimal_config, "dev", "ambulancia_dev")
    ]
    assert removed == expected
    assert sum(rid.endswith("-localhost") for rid in removed) == 2


def test_alias_composes_with_lan_routes(
    minimal_config: ProjectConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = {**_OPT_IN, "local_proxy": {"localhost_alias": True, "lan_access": True}}
    monkeypatch.setattr(local_proxy, "detect_dev_lan_ipv4", lambda: ["192.168.1.42"])
    hosts = [r.host for r in local_proxy_routes(info, minimal_config, "dev", "ambulancia_dev")]
    assert hosts == [
        "ambulancia-dev.localdev.temp.build",
        "ambulancia-dev.192-168-1-42.lan.localdev.temp.build",
        "ambulancia-dev.localhost",
    ]


def test_domain_env(minimal_config: ProjectConfig) -> None:
    assert build_localhost_alias_env(_BASE, config=minimal_config, env_name="dev") == {}
    assert build_localhost_alias_env(_OPT_IN, config=minimal_config, env_name="dev") == {
        "DOMAIN": "https://ambulancia-dev.localhost, https://admin.ambulancia-dev.localhost"
    }


def test_worktree_alias_follows_resolved_origin(minimal_config: ProjectConfig) -> None:
    from catalpa_tooling.worktree_overlay import (
        apply_worktree_overlay_to_info,
        build_worktree_overlay,
    )

    overlay = build_worktree_overlay(
        minimal_config, slug="foo", base_env="dev", parent_repo_root=minimal_config.repo_root
    )
    info = {"site_origin": "https://minimal-dev.localdev.temp.build", "local_proxy": {"localhost_alias": True}}
    remapped = apply_worktree_overlay_to_info(info, overlay, env_name="dev")
    assert remapped is not None
    assert collect_localhost_alias_hosts(remapped, config=minimal_config, env_name="dev") == [
        "minimal-dev-foo.localhost"
    ]


def test_print_lists_urls_and_is_silent_without_opt_in(
    minimal_config: ProjectConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert print_localhost_alias_urls(_BASE, config=minimal_config, env_name="dev") == []
    assert capsys.readouterr().err == ""
    urls = print_localhost_alias_urls(_OPT_IN, config=minimal_config, env_name="dev")
    assert urls == ["https://ambulancia-dev.localhost", "https://admin.ambulancia-dev.localhost"]
    err = capsys.readouterr().err.splitlines()
    assert [line.strip() for line in err[1:]] == urls


def _context_domain(minimal_project, info: dict) -> str:
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        yaml.safe_dump({"name": "local", "credentials_decrypt_optional": True, **info}),
        encoding="utf-8",
    )
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["SITE_ORIGIN"] == "https://app-dev.localdev.temp.build"
    return ctx.env_add["DOMAIN"]


def test_context_domain_merges_alias_and_keeps_site_origin(minimal_project) -> None:
    info = {"site_origin": "https://app-dev.localdev.temp.build"}
    plain = _context_domain(minimal_project, info)
    assert [p for p in plain.split(", ")] == ["app-dev.localdev.temp.build"]
    opted = _context_domain(
        minimal_project, {**info, "local_proxy": {"localhost_alias": True}}
    )
    assert opted.split(", ") == ["app-dev.localdev.temp.build", "https://app-dev.localhost"]


def test_caddy_addresses_get_the_alias_including_pinned_ones() -> None:
    env = {
        "CADDY_SITE_ADDRESS": "http://app-dev.localdev.temp.build",
        "CADDY_DJANGO_SITE_ADDRESS": "http://admin.app-dev.localdev.temp.build",
        "CADDY_METABASE_SITE_ADDRESS": ":80",
        "CADDY_DJANGO_SITE_HOSTS": "admin.app-dev.localdev.temp.build",
        "DJANGO_EXTRA_ORIGINS": "admin.app-dev.localdev.temp.build",
    }
    apply_localhost_alias_caddy_addresses(
        env, {"local_proxy": {"localhost_alias": True}}
    )
    assert env == {
        "CADDY_SITE_ADDRESS": "http://app-dev.localdev.temp.build, http://app-dev.localhost",
        "CADDY_DJANGO_SITE_ADDRESS": (
            "http://admin.app-dev.localdev.temp.build, http://admin.app-dev.localhost"
        ),
        "CADDY_METABASE_SITE_ADDRESS": ":80",
        "CADDY_DJANGO_SITE_HOSTS": "admin.app-dev.localdev.temp.build admin.app-dev.localhost",
        "DJANGO_EXTRA_ORIGINS": "admin.app-dev.localdev.temp.build",
    }


def test_caddy_addresses_untouched_without_opt_in() -> None:
    env = {"CADDY_SITE_ADDRESS": "http://app-dev.localdev.temp.build"}
    apply_localhost_alias_caddy_addresses(env, {})
    assert env == {"CADDY_SITE_ADDRESS": "http://app-dev.localdev.temp.build"}


def test_context_caddy_addresses_and_extra_origins(minimal_project) -> None:
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "name": "local",
        "credentials_decrypt_optional": True,
        "site_origin": "https://app-dev.localdev.temp.build",
        "local_proxy": {"roles": ["admin"], "localhost_alias": True},
    }
    (env_dir / "info.yaml").write_text(yaml.safe_dump(info), encoding="utf-8")
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    env = ctx.env_add
    assert env["CADDY_SITE_ADDRESS"].split(", ") == [
        "http://app-dev.localdev.temp.build",
        "http://app-dev.localhost",
    ]
    assert env["CADDY_DJANGO_SITE_ADDRESS"].split(", ") == [
        "http://admin.app-dev.localdev.temp.build",
        "http://admin.app-dev.localhost",
    ]
    assert env["CADDY_DJANGO_SITE_HOSTS"].split() == [
        "admin.app-dev.localdev.temp.build",
        "admin.app-dev.localhost",
    ]
    assert env["DJANGO_EXTRA_ORIGINS"] == "admin.app-dev.localdev.temp.build"
    assert env["SITE_ORIGIN"] == "https://app-dev.localdev.temp.build"
    (env_dir / "info.yaml").write_text(
        yaml.safe_dump({**info, "local_proxy": {"roles": ["admin"]}}), encoding="utf-8"
    )
    plain = load_managed_deploy_context(minimal_project, "local")
    assert plain is not None
    assert plain.env_add["CADDY_SITE_ADDRESS"] == "http://app-dev.localdev.temp.build"
