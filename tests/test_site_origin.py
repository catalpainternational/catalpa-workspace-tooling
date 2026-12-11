"""Tests for site_origin / domain parsing and compose env injection."""

from __future__ import annotations

from unittest.mock import patch

import catalpa_tooling.site_origin as so
import pytest

from catalpa_tooling.managed_deploy_env import (
    load_managed_deploy_context,
    remote_env_site_origin_error,
)
from catalpa_tooling.site_origin import (
    derive_dev_hostname,
    derive_site_origin,
    dns_hostnames_from_info,
    domain_env_from_origins,
    hostnames_from_origins,
    normalize_site_origin_entry,
    parse_dns_origins_from_info,
    parse_redirect_origins_from_info,
    parse_site_origin_entries,
    parse_site_origins_from_info,
    primary_site_origin_for_env,
    primary_site_origin_from_info,
    project_slug_from_config,
    resolve_site_origins_for_env,
)


def test_normalize_hostname() -> None:
    assert normalize_site_origin_entry("catalpa.io") == "https://catalpa.io"


def test_normalize_url() -> None:
    assert normalize_site_origin_entry("https://www.example.com/path") == "https://www.example.com"


def test_parse_list_hostnames() -> None:
    origins = parse_site_origin_entries(
        ["catalpa.io", "www.catalpa.io"],
        field="site_origin",
    )
    assert origins == ["https://catalpa.io", "https://www.catalpa.io"]
    assert domain_env_from_origins(origins) == "catalpa.io, www.catalpa.io"


def test_parse_mixed_list() -> None:
    origins = parse_site_origin_entries(
        ["catalpa.io", "https://getbero.io"],
        field="site_origin",
    )
    assert hostnames_from_origins(origins) == ["catalpa.io", "getbero.io"]


def test_parse_single_string() -> None:
    assert parse_site_origin_entries("https://staging.example.com", field="site_origin") == [
        "https://staging.example.com"
    ]


def test_legacy_domain_warning(capsys: pytest.CaptureFixture[str]) -> None:
    so._LEGACY_DOMAIN_WARNED = False
    origins = parse_site_origins_from_info({"domain": ["legacy.example.com"]})
    assert origins == ["https://legacy.example.com"]
    err = capsys.readouterr().err
    assert "deprecated" in err


def test_site_origin_precedence_over_domain() -> None:
    so._LEGACY_DOMAIN_WARNED = False
    info = {
        "site_origin": ["primary.example.com"],
        "domain": ["ignored.example.com"],
    }
    assert parse_site_origins_from_info(info) == ["https://primary.example.com"]


def test_env_nested_fallback() -> None:
    info = {"env": {"site_origin": ["nested.example.com"]}}
    assert primary_site_origin_from_info(info) == "https://nested.example.com"


def test_parse_redirect_origins() -> None:
    info = {
        "site_origin": "https://example.org",
        "redirect_origins": [
            "www.example.org",
            "https://example.com",
            "www.example.com",
        ],
    }
    assert parse_redirect_origins_from_info(info) == [
        "https://www.example.org",
        "https://example.com",
        "https://www.example.com",
    ]


def test_parse_redirect_origins_env_nested() -> None:
    info = {"env": {"redirect_origins": ["alias.example.com"]}}
    assert parse_redirect_origins_from_info(info) == ["https://alias.example.com"]


def test_parse_redirect_origins_top_level_wins() -> None:
    info = {
        "redirect_origins": ["top.example.com"],
        "env": {"redirect_origins": ["nested.example.com"]},
    }
    assert parse_redirect_origins_from_info(info) == ["https://top.example.com"]


def test_dns_hostnames_include_redirect_origins() -> None:
    info = {
        "site_origin": "https://example.org",
        "redirect_origins": ["www.example.org", "example.com"],
    }
    assert dns_hostnames_from_info(info) == [
        "example.org",
        "www.example.org",
        "example.com",
    ]


def test_dns_hostnames_dedupe_overlap() -> None:
    info = {
        "site_origin": ["example.org", "www.example.org"],
        "redirect_origins": ["www.example.org", "example.com"],
    }
    assert dns_hostnames_from_info(info) == [
        "example.org",
        "www.example.org",
        "example.com",
    ]


def test_dns_origins_parse_list_string_and_nested() -> None:
    assert parse_dns_origins_from_info({"dns_origins": ["a.example.test", "https://b.example.test/x"]}) == [
        "https://a.example.test",
        "https://b.example.test",
    ]
    assert parse_dns_origins_from_info({"dns_origins": "a.example.test, b.example.test c.example.test"}) == [
        "https://a.example.test",
        "https://b.example.test",
        "https://c.example.test",
    ]
    assert parse_dns_origins_from_info({"env": {"dns_origins": "n.example.test"}}) == ["https://n.example.test"]
    assert parse_dns_origins_from_info({"dns_origins": "t.example.test", "env": {"dns_origins": "n.example.test"}}) == [
        "https://t.example.test"
    ]
    assert parse_dns_origins_from_info({}) == []
    with pytest.raises(ValueError, match="dns_origins"):
        parse_dns_origins_from_info({"dns_origins": 42})


def test_dns_hostnames_include_dns_origins_deduped() -> None:
    info = {
        "site_origin": "https://example.org",
        "redirect_origins": ["www.example.org"],
        "dns_origins": "admin.example.org, example.org, stats.example.org",
    }
    assert dns_hostnames_from_info(info) == [
        "example.org",
        "www.example.org",
        "admin.example.org",
        "stats.example.org",
    ]


def test_dns_origins_stay_out_of_domain_and_caddy() -> None:
    info = {"site_origin": "https://example.org", "dns_origins": ["admin.example.org"]}
    assert domain_env_from_origins(parse_site_origins_from_info(info)) == "example.org"


def test_invalid_type_raises() -> None:
    with pytest.raises(ValueError, match="site_origin"):
        parse_site_origin_entries(42, field="site_origin")


def test_load_managed_deploy_context_sets_domain_and_site_origin(
    minimal_project,
    tmp_path: pytest.TempPathFactory,
) -> None:
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        "name: local\n"
        "site_origin:\n"
        "  - web.example.com\n"
        "  - https://api.example.com\n"
        "credentials_decrypt_optional: true\n",
        encoding="utf-8",
    )
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.site_origin == "https://web.example.com"
    assert ctx.site_origins == (
        "https://web.example.com",
        "https://api.example.com",
    )
    assert ctx.env_add["SITE_ORIGIN"] == "https://web.example.com"
    assert ctx.env_add["DOMAIN"] == "web.example.com, api.example.com"


def test_load_managed_deploy_context_redirect_origins_not_in_domain(
    minimal_project,
) -> None:
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        "name: local\n"
        "site_origin: https://example.org\n"
        "redirect_origins:\n"
        "  - www.example.org\n"
        "  - example.com\n"
        "local_proxy:\n"
        "  enabled: false\n"
        "credentials_decrypt_optional: true\n",
        encoding="utf-8",
    )
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["SITE_ORIGIN"] == "https://example.org"
    assert ctx.env_add["DOMAIN"] == "example.org"
    assert ctx.env_add["CADDY_REDIRECT_SITE_ADDRESSES"] == (
        "https://www.example.org https://example.com"
    )
    assert "www.example.org" not in ctx.env_add["DOMAIN"]
    assert "example.com" not in ctx.env_add["DOMAIN"]


def test_load_managed_deploy_context_respects_django_debug_from_info(
    minimal_project,
    tmp_path: pytest.TempPathFactory,
) -> None:
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        "name: local\n"
        "site_origin: http://dev.example\n"
        "credentials_decrypt_optional: true\n"
        "env:\n"
        "  django_debug: 'true'\n",
        encoding="utf-8",
    )
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["DJANGO_DEBUG"] == "true"


def test_load_managed_deploy_context_defaults_django_debug_off(
    minimal_project,
    tmp_path: pytest.TempPathFactory,
) -> None:
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        "name: local\n"
        "site_origin: https://staging.example\n"
        "credentials_decrypt_optional: true\n",
        encoding="utf-8",
    )
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["DJANGO_DEBUG"] == "0"


def test_load_managed_deploy_context_skips_sops_when_missing(
    minimal_project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GHA runners often lack sops; credentials_decrypt_optional must still load info.env."""
    env_dir = minimal_project.deploy_envs_dir / "local"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        "name: local\n"
        "site_origin: https://example.org\n"
        "credentials_decrypt_optional: true\n"
        "env:\n"
        "  postgres_password: from-info\n",
        encoding="utf-8",
    )
    (env_dir / "credentials.yaml").write_text(
        "postgres_password: ENC[AES256_GCM,data:dummy]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "catalpa_tooling.managed_deploy_env.shutil.which",
        lambda _name: None,
    )
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["POSTGRES_PASSWORD"] == "from-info"


def test_derive_dev_hostname(minimal_config) -> None:
    assert derive_dev_hostname(minimal_config, "dev") == "minimal-dev.localdev.temp.build"
    assert (
        derive_dev_hostname(minimal_config, "full", role="stats")
        == "stats.minimal-full.localdev.temp.build"
    )
    assert project_slug_from_config(minimal_config) == "minimal"
    assert derive_site_origin(minimal_config, "dev") == "https://minimal-dev.localdev.temp.build"


def test_resolve_site_origins_for_env(minimal_config) -> None:
    info = {"local_proxy": {"roles": ["admin", "stats"]}}
    origins = resolve_site_origins_for_env(info, minimal_config, "full")
    assert origins == [
        "https://minimal-full.localdev.temp.build",
        "https://admin.minimal-full.localdev.temp.build",
        "https://stats.minimal-full.localdev.temp.build",
    ]


def test_primary_site_origin_for_env_derives_when_missing(minimal_config) -> None:
    assert primary_site_origin_for_env({}, minimal_config, "dev") == (
        "https://minimal-dev.localdev.temp.build"
    )


def _write_info(config, name: str, body: str) -> None:
    env_dir = config.deploy_envs_dir / name
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "info.yaml").write_text(
        f"name: {name}\ncredentials_decrypt_optional: true\n{body}", encoding="utf-8"
    )


@pytest.mark.parametrize("docker_host", ["ssh://deploy@203.0.113.5", "tcp://203.0.113.5:2376"])
def test_remote_env_with_empty_site_origin_refuses(
    minimal_project, capsys: pytest.CaptureFixture[str], docker_host: str
) -> None:
    """#186: a remote env must not deploy on an invented *.localdev hostname."""
    _write_info(minimal_project, "staging", f'docker_host: {docker_host}\nsite_origin: ""\n')
    with patch(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        return_value=0,
    ):
        ctx = load_managed_deploy_context(minimal_project, "staging")
    assert ctx is None
    err = capsys.readouterr().err
    assert "docker/envs/staging/info.yaml: site_origin is empty" in err
    assert "remote env" in err
    assert "SITE_ORIGIN=" not in err


def test_remote_env_with_site_origin_loads(minimal_project) -> None:
    # "local" only because the fixture makes credentials optional for that name.
    _write_info(
        minimal_project,
        "local",
        "docker_host: ssh://deploy@203.0.113.5\nsite_origin: app.example.org\n",
    )
    with patch(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        return_value=0,
    ):
        ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["SITE_ORIGIN"] == "https://app.example.org"


@pytest.mark.parametrize("docker_host_line", ["", "docker_host: unix:///var/run/docker.sock\n"])
def test_local_env_with_empty_site_origin_still_derives(
    minimal_project, docker_host_line: str
) -> None:
    _write_info(minimal_project, "local", f'{docker_host_line}site_origin: ""\n')
    ctx = load_managed_deploy_context(minimal_project, "local")
    assert ctx is not None
    assert ctx.env_add["SITE_ORIGIN"] == derive_site_origin(minimal_project, "local")


def test_remote_env_dry_run_with_empty_site_origin_refuses(
    minimal_project, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--dry-run` skips the context load, so it needs the same check."""
    import argparse

    from catalpa_tooling.env_handlers import handle_env_command

    _write_info(
        minimal_project, "staging", 'docker_host: ssh://deploy@203.0.113.5\nsite_origin: ""\n'
    )
    ns = argparse.Namespace(
        env_name="staging",
        env_command=None,
        dry_run=True,
        tag=None,
        implicit_compose_argv=[],  # a bare `dk staging`: up -d
    )
    assert handle_env_command(ns, minimal_project) == 1
    err = capsys.readouterr().err
    assert "docker/envs/staging/info.yaml: site_origin is empty" in err
    assert "SITE_ORIGIN=" not in err


def test_remote_env_site_origin_error_helper(minimal_project) -> None:
    remote = {"docker_host": "ssh://deploy@203.0.113.5", "site_origin": ""}
    assert remote_env_site_origin_error(remote, minimal_project, "prod")
    explicit = {**remote, "site_origin": "app.example.org"}
    assert (
        remote_env_site_origin_error(explicit, minimal_project, "prod")
        is None
    )
    assert remote_env_site_origin_error({"site_origin": ""}, minimal_project, "local") is None


@pytest.mark.parametrize(
    "compose_argv,probes",
    [(["config"], False), (["config", "--services"], False), (["ps"], True)],
)
def test_compose_config_never_probes_the_server(
    minimal_project, monkeypatch: pytest.MonkeyPatch, compose_argv: list[str], probes: bool
) -> None:
    """vk-2633: `dk staging compose config` reached a real staging server (port 22, retried).

    Rendering the merged compose file needs no connection, so the host key is not registered.
    """
    import argparse

    from catalpa_tooling import env_handlers

    _write_info(
        minimal_project,
        "local",
        "docker_host: ssh://deploy@203.0.113.5\nsite_origin: app.example.org\n",
    )
    seen: list[bool] = []

    def fake_load(*_a, **kwargs):
        seen.append(kwargs.get("register_host_key", True))
        return None  # stop right after the load

    monkeypatch.setattr(env_handlers, "load_managed_deploy_context", fake_load)
    ns = argparse.Namespace(
        env_name="local", env_command="compose", dry_run=False, tag=None, compose_argv=compose_argv
    )
    assert env_handlers.handle_env_command(ns, minimal_project) == 1
    assert seen == [probes]


@pytest.mark.parametrize("register_host_key", [True, False])
def test_only_callers_that_connect_share_docker_ssh(minimal_project, register_host_key: bool) -> None:
    """vk-2628: a deploy shares one SSH connection; render (register_host_key=False) never connects."""
    _write_info(
        minimal_project,
        "local",
        "docker_host: ssh://deploy@203.0.113.5\nsite_origin: app.example.org\n",
    )
    with (
        patch(
            "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
            return_value=0,
        ),
        patch("catalpa_tooling.ssh_reuse.share_docker_ssh_connections") as share,
    ):
        ctx = load_managed_deploy_context(minimal_project, "local", register_host_key=register_host_key)
    assert ctx is not None
    if register_host_key:
        share.assert_called_once_with("ssh://deploy@203.0.113.5")
    else:
        share.assert_not_called()
