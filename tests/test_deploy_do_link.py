"""Tests for DigitalOcean ↔ dk environment linking."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from catalpa_tooling.deploy_do_link import (
    EnvDoLink,
    default_droplet_name,
    droplet_name_for_env,
    droplet_name_to_env_map,
    format_docker_host,
    is_digitalocean_host_disabled,
    normalize_droplet_hostname,
    patch_info_docker_host,
    public_ipv4,
    read_env_do_link,
    resolve_env_do_link,
)
from catalpa_tooling.doctl_projects import _droplet_row


def test_public_ipv4() -> None:
    droplet = {
        "networks": {
            "v4": [
                {"type": "private", "ip_address": "10.0.0.1"},
                {"type": "public", "ip_address": "203.0.113.5"},
            ]
        }
    }
    assert public_ipv4(droplet) == "203.0.113.5"


def test_is_digitalocean_host_disabled() -> None:
    assert is_digitalocean_host_disabled({}) is False
    assert is_digitalocean_host_disabled({"digitalocean": {}}) is False
    assert is_digitalocean_host_disabled({"digitalocean": {"disabled": True}}) is True
    assert is_digitalocean_host_disabled({"digitalocean": {"disabled": "yes"}}) is True


def test_read_env_do_link() -> None:
    assert read_env_do_link({}) is None
    assert read_env_do_link({"digitalocean": {}}) is None
    link = read_env_do_link({"digitalocean": {"droplet_name": "web-1", "ssh_user": "deploy"}})
    assert link == EnvDoLink(
        droplet_name="web-1",
        ssh_user="deploy",
        explicit_droplet_name=True,
        size=None,
        region=None,
    )
    link = read_env_do_link(
        {
            "digitalocean": {
                "droplet_name": "web-1",
                "size": "s-1vcpu-2gb",
                "region": "sgp1",
            }
        }
    )
    assert link == EnvDoLink(
        droplet_name="web-1",
        ssh_user="root",
        explicit_droplet_name=True,
        size="s-1vcpu-2gb",
        region="sgp1",
    )


def test_format_docker_host() -> None:
    assert format_docker_host("root", "1.2.3.4") == "ssh://root@1.2.3.4"
    assert format_docker_host("", "1.2.3.4") == "ssh://root@1.2.3.4"


def test_droplet_row_env_column() -> None:
    droplet = {
        "id": 1,
        "name": "marktwain-prod",
        "status": "active",
        "region": {"slug": "sgp1"},
        "networks": {"v4": [{"type": "public", "ip_address": "1.2.3.4"}]},
    }
    row = _droplet_row(
        droplet,
        ("Name", "Env"),
        env_by_droplet_name={"marktwain-prod": "prod"},
    )
    assert row == ["marktwain-prod", "prod"]


def test_patch_info_docker_host(tmp_path: Path) -> None:
    info_path = tmp_path / "info.yaml"
    info_path.write_text("site_origin: example.com\n", encoding="utf-8")
    assert patch_info_docker_host(info_path, "ssh://root@1.2.3.4", dry_run=True) == 0
    data = yaml.safe_load(info_path.read_text(encoding="utf-8"))
    assert "docker_host" not in data

    assert patch_info_docker_host(info_path, "ssh://root@1.2.3.4", dry_run=False) == 0
    data = yaml.safe_load(info_path.read_text(encoding="utf-8"))
    assert data["docker_host"] == "ssh://root@1.2.3.4"


_MINIMAL_TOOLING = """
project:
  name: test
  root_marker: tooling.yaml
paths:
  backend: django
  frontend: django
  scripts: scripts
  env_local: .env.local
  email_backend_dir: django/var/email_out
  fetch_db_dump: dump
  deploy:
    envs_dir: docker/envs
    images_config: docker/images.yaml
    default_compose: compose.yaml
    dev_compose: compose.dev.yaml
    credentials_optional_envs: []
stack:
  compose_project_default: tempu
  services:
    web: django
    proxy: caddy
    db: db
  images:
    registry_key: image_registry
    components:
      web: app-web
      proxy: app-caddy
      db: app-db
  healthcheck:
    service: django
    url: http://localhost:8000/
ops:
  install_prefix: /opt/app
  config_dir: /etc/app
  systemd_unit_prefix: app-
  transfer_workdir: .transfer
  default_db_container: db-1
  pgbackrest:
    postgres_conf: pg.conf
    pgbackrest_conf: pgb.conf
    default_registry: ghcr.io/example
    restore_temp_prefix: restore_
  zabbix:
    unit_name: zabbix.service
    userparams_file: zabbix.conf
  systemd_units:
    pgbackrest: []
    restic: []
    timers_enable_pgbackrest: []
    timers_enable_restic: []
"""


def _load_test_config(tmp_path: Path):
    from catalpa_tooling.config import load_project_config

    (tmp_path / "tooling.yaml").write_text(_MINIMAL_TOOLING, encoding="utf-8")
    return load_project_config(tmp_path)


def _active_droplet(name: str, ip: str = "203.0.113.5") -> dict:
    return {
        "id": 1,
        "name": name,
        "status": "active",
        "region": {"slug": "sgp1"},
        "networks": {"v4": [{"type": "public", "ip_address": ip}]},
    }


def test_normalize_droplet_hostname_replaces_underscores() -> None:
    assert normalize_droplet_hostname("catalpa_bero-staging") == "catalpa-bero-staging"
    assert normalize_droplet_hostname("jid-staging") == "jid-staging"


def test_default_droplet_name(minimal_project) -> None:
    assert default_droplet_name(minimal_project, "prod") == "minimal-prod"


def test_default_droplet_name_replaces_underscores_in_project_name(
    minimal_project,
) -> None:
    from dataclasses import replace

    from catalpa_tooling.config import ProjectMetaConfig

    config = replace(
        minimal_project,
        meta=ProjectMetaConfig(name="catalpa_bero", root_marker="tooling.yaml"),
    )
    assert default_droplet_name(config, "staging") == "catalpa-bero-staging"


def test_resolve_env_do_link_default_and_explicit(minimal_project) -> None:
    default = resolve_env_do_link(minimal_project, "staging", {})
    assert default == EnvDoLink(
        droplet_name="minimal-staging",
        ssh_user="root",
        explicit_droplet_name=False,
        size=None,
        region=None,
    )
    explicit = resolve_env_do_link(
        minimal_project,
        "staging",
        {"digitalocean": {"droplet_name": "custom", "ssh_user": "deploy"}},
    )
    assert explicit == EnvDoLink(
        droplet_name="custom",
        ssh_user="deploy",
        explicit_droplet_name=True,
        size=None,
        region=None,
    )
    with_underscore = resolve_env_do_link(
        minimal_project,
        "prod",
        {"digitalocean": {"droplet_name": "catalpa_bero-production"}},
    )
    assert with_underscore.droplet_name == "catalpa-bero-production"


def test_resolve_env_do_link_size_region_without_droplet_name(minimal_project) -> None:
    link = resolve_env_do_link(
        minimal_project,
        "staging",
        {"digitalocean": {"size": "s-1vcpu-2gb", "region": "sgp1"}},
    )
    assert link == EnvDoLink(
        droplet_name="minimal-staging",
        ssh_user="root",
        explicit_droplet_name=False,
        size="s-1vcpu-2gb",
        region="sgp1",
    )


def test_resolve_env_do_link_reads_image(minimal_project) -> None:
    info = {"digitalocean": {"image": "ubuntu-26-04-x64"}}
    assert resolve_env_do_link(minimal_project, "staging", info).image == "ubuntu-26-04-x64"
    info["digitalocean"]["droplet_name"] = "web-1"
    assert resolve_env_do_link(minimal_project, "staging", info).image == "ubuntu-26-04-x64"
    assert read_env_do_link(info).image == "ubuntu-26-04-x64"


def test_droplet_name_to_env_map_includes_default_names(tmp_path: Path) -> None:
    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    mapping = droplet_name_to_env_map(config)
    assert mapping["test-prod"] == "prod"


def test_droplet_name_for_env_without_explicit_override(tmp_path: Path) -> None:
    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    assert droplet_name_for_env(config, "prod") == "test-prod"


def test_cmd_env_host_no_doctl_prints_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@203.0.113.5\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: None
    )
    assert cmd_env_host(config, "prod", write=False) == 0
    assert "docker_host: ssh://root@203.0.113.5" in capsys.readouterr().out


def test_cmd_env_host_no_doctl_missing_docker_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: None
    )
    assert cmd_env_host(config, "prod", write=False) == 1


def test_cmd_env_host_write_without_doctl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@1.2.3.4\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: None
    )
    assert cmd_env_host(config, "prod", write=True) == 1


def test_cmd_env_host_inactive_droplet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )

    def fake_find(*_a, **_k):
        d = _active_droplet("test-prod")
        d["status"] = "off"
        return d

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", fake_find)
    assert cmd_env_host(config, "prod", write=False) == 1


def test_cmd_env_host_active_droplet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: _active_droplet("test-prod"),
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.verify_host_dns",
        lambda *_a, **_k: 0,
    )
    assert cmd_env_host(config, "prod", write=False) == 0
    assert "docker_host: ssh://root@203.0.113.5" in capsys.readouterr().out


def test_cmd_env_host_write_registers_known_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    ensure_calls: list[tuple[str, dict]] = []

    def fake_ensure(dh: str, **kw: object) -> int:
        ensure_calls.append((dh, kw))
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: _active_droplet("test-prod"),
    )
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        fake_ensure,
    )
    assert cmd_env_host(config, "prod", write=True, verify_dns=False) == 0
    assert ensure_calls == [
        ("ssh://root@203.0.113.5", {"dry_run": False, "recovery_env_name": "prod"})
    ]
    data = yaml.safe_load((env_dir / "info.yaml").read_text(encoding="utf-8"))
    assert data["docker_host"] == "ssh://root@203.0.113.5"


def test_cmd_env_host_write_skips_dns_when_do_api_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@old.example.com\n"
        "site_origin:\n  - www.example.com\n",
        encoding="utf-8",
    )
    dns_calls: list[bool] = []

    def fake_do_verify(*_a, **_k) -> int:
        dns_calls.append(True)
        return 1

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: _active_droplet("test-prod"),
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.verify_host_dns", fake_do_verify)
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        lambda *_a, **_k: 0,
    )
    assert cmd_env_host(config, "prod", write=True) == 0
    assert dns_calls == []
    data = yaml.safe_load((env_dir / "info.yaml").read_text(encoding="utf-8"))
    assert data["docker_host"] == "ssh://root@203.0.113.5"


def test_cmd_env_host_calls_verify_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "site_origin:\n  - staging.example.com\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: _active_droplet("test-prod"),
    )
    do_calls: list[str] = []
    public_calls: list[str] = []

    def fake_do_verify(_config, _info, *, droplet_ip: str, context: str | None, **kwargs) -> int:
        do_calls.append(droplet_ip)
        return 0

    def fake_public_verify(_info, expected_ip: str, **kwargs) -> int:
        public_calls.append(expected_ip)
        return 0

    monkeypatch.setattr("catalpa_tooling.doctl_domains.verify_host_dns", fake_do_verify)
    monkeypatch.setattr(
        "catalpa_tooling.dns_resolve.verify_public_dns_from_info", fake_public_verify
    )
    assert cmd_env_host(config, "prod", write=False) == 0
    assert do_calls == ["203.0.113.5"]
    assert public_calls == ["203.0.113.5"]


def test_cmd_env_host_dry_run_uses_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    called: list[bool] = []

    def fake_find(*_a, **_k):
        called.append(True)
        return _active_droplet("test-prod")

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", fake_find)
    assert cmd_env_host(config, "prod", write=False, dry_run=True) == 0
    assert called


def test_find_droplet_for_link_project_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import EnvDoLink, find_droplet_for_link

    config = _load_test_config(tmp_path)
    tooling_path = tmp_path / "tooling.yaml"
    data = yaml.safe_load(tooling_path.read_text(encoding="utf-8"))
    data["digitalocean"] = {"project_name": "my-proj"}
    tooling_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    from catalpa_tooling.config import load_project_config

    config = load_project_config(tmp_path)
    link = EnvDoLink(droplet_name="test-prod")
    project_calls: list[str] = []

    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: (project_calls.append("resolve") or "proj-1"),
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.find_project_droplet_by_name",
        lambda pid, name, *, context: _active_droplet(name),
    )
    found = find_droplet_for_link(config, link, context=None)
    assert found is not None
    assert project_calls == ["resolve"]


def test_find_droplet_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling.deploy_do_link import find_droplet_by_name

    def fake_json(args: list[str], *, context: str | None) -> object:
        return [
            {"id": 1, "name": "alpha"},
            {"id": 2, "name": "marktwain-prod"},
        ]

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl_json", fake_json)
    found = find_droplet_by_name("marktwain-prod", context=None)
    assert found is not None
    assert found["id"] == 2
    assert find_droplet_by_name("missing", context=None) is None


def test_cmd_env_host_reports_orphan_droplet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")

    tooling_path = tmp_path / "tooling.yaml"
    data = yaml.safe_load(tooling_path.read_text(encoding="utf-8"))
    data["digitalocean"] = {"project_name": "Catalpa Bero"}
    tooling_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    from catalpa_tooling.config import load_project_config

    config = load_project_config(tmp_path)

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_by_name",
        lambda name, *, context: {"id": 583291329, "name": name},
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "ddeabc49-2ed2-458a-a7ba-3c8cf54024fd",
    )

    assert cmd_env_host(config, "staging", write=False) == 1
    err = capsys.readouterr().err
    assert "exists on this account" in err
    assert "583291329" in err
    assert "host create" in err


def test_cmd_env_host_disabled_skips_droplet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@203.0.113.5\n"
        "site_origin:\n  - staging.example.com\n"
        "digitalocean:\n  disabled: true\n",
        encoding="utf-8",
    )
    find_called = False

    def fake_find(*_a, **_k):
        nonlocal find_called
        find_called = True
        return _active_droplet("test-staging")

    public_calls: list[str] = []

    def fake_public(_info, expected_ip: str, **kwargs) -> int:
        public_calls.append(expected_ip)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", fake_find)
    monkeypatch.setattr(
        "catalpa_tooling.dns_resolve.verify_public_dns_from_info", fake_public
    )
    assert cmd_env_host(config, "staging", write=False) == 0
    assert find_called is False
    assert public_calls == ["203.0.113.5"]
    assert "digitalocean.disabled" in capsys.readouterr().err


def test_cmd_env_host_disabled_write_fails(tmp_path: Path) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@203.0.113.5\n"
        "digitalocean:\n  disabled: true\n",
        encoding="utf-8",
    )
    assert cmd_env_host(config, "staging", write=True) == 1


def test_cmd_env_host_droplet_missing_falls_back_to_manual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@203.0.113.10\n"
        "dc_backup_docker_host: ssh://root@203.0.113.11\n"
        "site_origin:\n  - prod.example.com\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_by_name",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "catalpa_tooling.dns_resolve.verify_public_dns_from_info",
        lambda *_a, **_k: 0,
    )

    assert cmd_env_host(config, "prod", write=False) == 0
    out = capsys.readouterr()
    assert "host create" not in out.err
    assert "No matching DigitalOcean droplet" in out.err
    assert "digitalocean.disabled: true" in out.err
    assert "docker_host: ssh://root@203.0.113.10" in out.out
    assert "dc_backup_docker_host: ssh://root@203.0.113.11" in out.out
    assert "site_origin:" in out.out


def test_cmd_env_host_disabled_prints_dc_backup_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@203.0.113.5\n"
        "dc_backup_docker_host: ssh://root@203.0.113.6\n"
        "digitalocean:\n  disabled: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.dns_resolve.verify_public_dns_from_info",
        lambda *_a, **_k: 0,
    )
    assert cmd_env_host(config, "staging", write=False, verify_dns=False) == 0
    out = capsys.readouterr().out
    assert "dc_backup_docker_host: ssh://root@203.0.113.6" in out


def test_parse_timedatectl_show() -> None:
    from catalpa_tooling.deploy_do_link import parse_timedatectl_show

    info = parse_timedatectl_show(
        "Timezone=Asia/Dili\nNTPSynchronized=yes\nSystemClockSynchronized=yes\n"
    )
    assert info.timezone == "Asia/Dili"
    assert info.ntp_synchronized is True
    assert info.system_clock_synchronized is True


def test_parse_timedatectl_status_fallback() -> None:
    from catalpa_tooling.deploy_do_link import parse_timedatectl_status

    info = parse_timedatectl_status(
        "               Local time: Thu 2026-07-16 12:00:00 +09\n"
        "           Universal time: Thu 2026-07-16 03:00:00 UTC\n"
        "                 RTC time: Thu 2026-07-16 03:00:00\n"
        "                Time zone: Asia/Dili (+09, +0900)\n"
        "System clock synchronized: yes\n"
        "              NTP service: active\n"
        "          RTC in local TZ: no\n"
    )
    assert info.timezone == "Asia/Dili"
    assert info.system_clock_synchronized is True


def test_check_remote_timezone_mismatch_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.dc_backup.ssh_install import RemoteResult
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "docker_host: ssh://root@203.0.113.10\n"
        "dc_backup_docker_host: ssh://root@203.0.113.11\n"
        "digitalocean:\n  disabled: true\n",
        encoding="utf-8",
    )

    calls: list[tuple[str, str]] = []

    def fake_remote(ssh_target: str, remote_cmd: str, *, dry_run: bool = False):
        calls.append((ssh_target, remote_cmd))
        if remote_cmd == "true":
            return RemoteResult(0, "", "")
        if "timedatectl show" in remote_cmd:
            if "203.0.113.10" in ssh_target or ssh_target.endswith("203.0.113.10"):
                return RemoteResult(
                    0,
                    "Timezone=Asia/Dili\nNTPSynchronized=yes\nSystemClockSynchronized=yes\n",
                    "",
                )
            return RemoteResult(
                0,
                "Timezone=UTC\nNTPSynchronized=no\nSystemClockSynchronized=yes\n",
                "",
            )
        return RemoteResult(1, "", "fail")

    monkeypatch.setattr(
        "catalpa_tooling.dc_backup.ssh_install.remote_run_capture", fake_remote
    )
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        lambda *_a, **_k: 0,
    )

    assert cmd_env_host(config, "prod", write=False, verify_dns=False, check_remote=True) == 0
    captured = capsys.readouterr()
    assert "remote app: reachable" in captured.out
    assert "timezone=Asia/Dili" in captured.out
    assert "remote dc_backup: reachable" in captured.out
    assert "timezone=UTC" in captured.out
    assert "differs from" in captured.err
    assert "NTP" in captured.err or "ntp" in captured.err.lower()


def test_cmd_env_host_create_rejects_disabled(tmp_path: Path) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "digitalocean:\n  disabled: true\n",
        encoding="utf-8",
    )
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 1


def test_cmd_env_host_create_wait_and_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")

    create_kwargs: list[dict] = []
    ensure_calls: list[str] = []

    def fake_create(*_a, **kwargs):
        create_kwargs.append(kwargs)
        return 0

    def fake_ensure(dh: str, **kw: object) -> int:
        ensure_calls.append(dh)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-1",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    # No droplet before the create; the new one after it.
    lookups: list[int] = []

    def fake_find(*_a, **_k):
        lookups.append(1)
        return None if len(lookups) == 1 else _active_droplet("test-prod")

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", fake_find)
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        fake_ensure,
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *_a, **_k: 0)
    firewalls: list[str] = []
    monkeypatch.setattr(
        "catalpa_tooling.doctl_firewall.ensure_droplet_firewall",
        lambda name, droplet_id, settings, **_k: firewalls.append(name) or 0,
    )
    dns_check_calls: list[bool] = []

    def fake_dns_checks(*_a, **kwargs):
        dns_check_calls.append(kwargs.get("include_do_api", False))
        return 0

    monkeypatch.setattr("catalpa_tooling.deploy_do_link._run_host_dns_checks", fake_dns_checks)

    assert (
        cmd_env_host_create(
            config,
            "prod",
            ["--size", "s-1vcpu-1gb", "--region", "sgp1"],
        )
        == 0
    )
    assert dns_check_calls == [True]
    assert create_kwargs[0]["wait"] is True
    assert create_kwargs[0]["for_env"] is None
    assert create_kwargs[0]["dry_run"] is False
    assert ensure_calls == ["ssh://root@203.0.113.5"]
    # Every new droplet gets its cloud firewall (doctl_firewall).
    assert firewalls == ["test-prod"]
    # A droplet this run built has the cloud-config's docker group: recorded for the render.
    assert yaml.safe_load((env_dir / "info.yaml").read_text(encoding="utf-8"))["docker_group_gid"] == 900


def test_cmd_env_host_create_dry_run_skips_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")

    write_called = False

    def fake_create(*_a, **kwargs):
        assert kwargs["wait"] is True
        assert kwargs["dry_run"] is True
        return 0

    def fake_host_write(*_a, **_k):
        nonlocal write_called
        write_called = True
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id_dry_run",
        lambda *_a, **_k: "proj-1",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    monkeypatch.setattr("catalpa_tooling.deploy_do_link.cmd_env_host", fake_host_write)

    assert cmd_env_host_create(config, "prod", ["--dry-run"], global_dry_run=False) == 0
    assert write_called is False
    assert "docker_group_gid" not in (env_dir / "info.yaml").read_text(encoding="utf-8")


def test_cmd_env_host_create_reused_droplet_gets_no_docker_gid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A droplet that already existed keeps the group id it has: nothing is recorded for it."""
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    monkeypatch.setattr("catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl"))
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id", lambda *_a, **_k: "proj-1")
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link", lambda *_a, **_k: _active_droplet("test-prod")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link._finish_host_provisioning", lambda *_a, **_k: 0
    )
    assert cmd_env_host_create(config, "prod", ["--size", "s-1vcpu-1gb", "--region", "sgp1"]) == 0
    assert "docker_group_gid" not in (env_dir / "info.yaml").read_text(encoding="utf-8")


def test_record_docker_group_gid_keeps_comments_and_replaces(tmp_path: Path) -> None:
    from catalpa_tooling.deploy_do_link import record_docker_group_gid

    info = tmp_path / "info.yaml"
    info.write_text("# keep me\ndescription: test", encoding="utf-8")
    record_docker_group_gid(info)
    assert info.read_text(encoding="utf-8") == "# keep me\ndescription: test\ndocker_group_gid: 900\n"
    record_docker_group_gid(info, 901)
    assert info.read_text(encoding="utf-8") == "# keep me\ndescription: test\ndocker_group_gid: 901\n"


def test_cmd_env_host_create_rejects_wait_flag(tmp_path: Path) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    assert cmd_env_host_create(config, "prod", ["--wait"]) == 1


def test_cmd_env_host_create_uses_info_yaml_size_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "digitalocean:\n  size: s-1vcpu-2gb\n  region: sgp1\n  image: ubuntu-26-04-x64\n",
        encoding="utf-8",
    )

    create_kwargs: list[dict] = []

    def fake_create(*_a, **kwargs):
        create_kwargs.append(kwargs)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id_dry_run",
        lambda *_a, **_k: "proj-1",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.cmd_env_host",
        lambda *_a, **_k: 0,
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *_a, **_k: 0)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.verify_host_dns", lambda *_a, **_k: 0)

    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    assert create_kwargs[0]["env_size"] == "s-1vcpu-2gb"
    assert create_kwargs[0]["env_region"] == "sgp1"
    assert create_kwargs[0]["env_image"] == "ubuntu-26-04-x64"
    assert create_kwargs[0]["size"] is None
    assert create_kwargs[0]["region"] is None
    assert create_kwargs[0]["image"] is None


def test_cmd_env_host_create_cli_overrides_info_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    tooling_path = tmp_path / "tooling.yaml"
    data = yaml.safe_load(tooling_path.read_text(encoding="utf-8"))
    data["digitalocean"] = {"size": "s-4vcpu-8gb", "region": "nyc1"}
    tooling_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    from catalpa_tooling.config import load_project_config

    config = load_project_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "digitalocean:\n  size: s-1vcpu-2gb\n  region: sgp1\n",
        encoding="utf-8",
    )

    create_kwargs: list[dict] = []

    def fake_create(*_a, **kwargs):
        create_kwargs.append(kwargs)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id_dry_run",
        lambda *_a, **_k: "proj-1",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.cmd_env_host",
        lambda *_a, **_k: 0,
    )

    assert (
        cmd_env_host_create(
            config,
            "prod",
            ["--dry-run", "--size", "s-2vcpu-4gb", "--region", "fra1"],
        )
        == 0
    )
    assert create_kwargs[0]["size"] == "s-2vcpu-4gb"
    assert create_kwargs[0]["region"] == "fra1"
    assert create_kwargs[0]["env_size"] == "s-1vcpu-2gb"
    assert create_kwargs[0]["env_region"] == "sgp1"


def test_cmd_env_host_create_passes_reuse_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")

    create_kwargs: list[dict] = []

    def fake_create(*_a, **kwargs):
        create_kwargs.append(kwargs)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-1",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link._finish_host_provisioning",
        lambda *_a, **_k: 0,
    )

    assert cmd_env_host_create(config, "prod", []) == 0
    assert create_kwargs[0]["reuse_existing"] is True

    assert cmd_env_host_create(config, "prod", ["--no-reuse-existing"]) == 0
    assert create_kwargs[1]["reuse_existing"] is False


def test_cmd_env_host_create_reuses_existing_droplet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")

    finish_called = False

    def fake_finish(*_a, **_k):
        nonlocal finish_called
        finish_called = True
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-1",
    )
    def fake_create(*_a, **kwargs):
        assert kwargs.get("reuse_existing") is True
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-1",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link._finish_host_provisioning",
        fake_finish,
    )

    assert cmd_env_host_create(config, "prod", []) == 0
    assert finish_called is True


def test_finish_host_provisioning_runs_dns_after_known_hosts_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.deploy_do_link import _finish_host_provisioning

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")

    sync_called: list[bool] = []

    def fake_sync(*_a, **_k) -> int:
        sync_called.append(True)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.cmd_env_host",
        lambda *_a, **_k: 1,
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: _active_droplet("test-prod"),
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", fake_sync)
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link._run_host_dns_checks",
        lambda *_a, **_k: 0,
    )

    assert _finish_host_provisioning(config, "prod", context=None, dry_run=False) == 1
    assert sync_called == [True]
    err = capsys.readouterr().err
    assert "host --write" in err


def test_cmd_env_host_sync_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(
        "site_origin:\n  - prod.example.com\n",
        encoding="utf-8",
    )
    sync_calls: list[str] = []

    def fake_sync(_config, _info, *, droplet_ip: str, **_k) -> int:
        sync_calls.append(droplet_ip)
        return 0

    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl")
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link",
        lambda *_a, **_k: _active_droplet("test-prod"),
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", fake_sync)

    assert cmd_env_host(config, "prod", sync_dns=True) == 0
    assert sync_calls == ["203.0.113.5"]


def test_cmd_env_host_create_takes_its_flags_after_the_documented_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QUICKSTART: create-only flags go after `--` so the top-level parser leaves them alone."""
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    seen: dict = {}
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id_dry_run",
        lambda project, **_k: seen.setdefault("project", project) or "proj",
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_droplets.create_droplet",
        lambda *_a, **kw: seen.update(context=kw["context"]) or 0,
    )
    argv = ["--dry-run", "--", "--context", "personal", "--project", "mine"]
    assert cmd_env_host_create(config, "staging", argv) == 0
    assert seen == {"project": "mine", "context": "personal"}


def test_cmd_env_host_create_finishes_in_the_account_and_project_it_created_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--context`/`--project` reached the droplet create but not the DNS and docker_host steps,
    which then looked in tooling.yaml's project with the default doctl login."""
    from catalpa_tooling import deploy_do_link

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    monkeypatch.setattr("catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl"))
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id", lambda *_a, **_k: "p")
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *_a, **_k: 0)
    finished: list = []
    monkeypatch.setattr(
        deploy_do_link, "_finish_host_provisioning", lambda cfg, env, **kw: finished.append(cfg) or 0
    )
    argv = ["--", "--context", "personal", "--project", "mine"]
    assert deploy_do_link.cmd_env_host_create(config, "staging", argv) == 0
    do = finished[0].digitalocean
    assert (do.project_name, do.project_id, do.context) == ("mine", None, "personal")


def _host_create_harness(monkeypatch, tmp_path, info_yaml: str, *, exists: bool = False, fw_rc: int = 0):
    """`host create` with doctl, DNS and known_hosts stood in for; returns what it did."""
    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(info_yaml, encoding="utf-8")
    seen: dict = {"create": [], "firewalls": [], "lookups": 0}

    def fake_find(*_a, **_k):
        seen["lookups"] += 1
        return _active_droplet("test-prod") if exists or seen["lookups"] > 1 else None

    monkeypatch.setattr("catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl"))
    monkeypatch.setattr("catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl"))
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id", lambda *_a, **_k: "proj-1")
    monkeypatch.setattr(
        "catalpa_tooling.doctl_droplets.create_droplet", lambda *_a, **kw: seen["create"].append(kw) or 0
    )
    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", fake_find)
    monkeypatch.setattr("catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host", lambda *_a, **_k: 0)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *_a, **_k: 0)
    monkeypatch.setattr("catalpa_tooling.deploy_do_link._run_host_dns_checks", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_firewall.ensure_droplet_firewall",
        lambda name, droplet_id, settings, **_k: seen["firewalls"].append(name) or fw_rc,
    )
    return config, env_dir, seen


def test_host_create_leaves_an_existing_droplets_firewall_alone(tmp_path, monkeypatch, capsys) -> None:
    """Re-running `host create` to finish provisioning must not put the outbound allowlist
    on a server that is already running."""
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config, _, seen = _host_create_harness(monkeypatch, tmp_path, "description: test\n", exists=True)
    assert cmd_env_host_create(config, "prod", []) == 0
    assert seen["firewalls"] == []
    assert "already existed" in capsys.readouterr().err


def test_host_create_fails_when_the_firewall_could_not_be_made(tmp_path, monkeypatch) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config, _, seen = _host_create_harness(monkeypatch, tmp_path, "description: test\n", fw_rc=3)
    assert cmd_env_host_create(config, "prod", []) != 0
    assert seen["firewalls"] == ["test-prod"]


def test_a_project_override_drops_tooling_yamls_project_id(tmp_path) -> None:
    import dataclasses

    from catalpa_tooling.deploy_do_link import _with_do_overrides

    from catalpa_tooling.config import DigitalOceanConfig

    config = _load_test_config(tmp_path)
    do_pinned = DigitalOceanConfig(
        project_name="Catalpa Site", project_id="uuid-prod", context=None, timezone=None,
        region=None, size=None, image=None, ssh_keys=None,
    )  # fmt: skip
    pinned = dataclasses.replace(config, digitalocean=do_pinned)
    do = _with_do_overrides(pinned, project="mine", context=None).digitalocean
    assert (do.project_name, do.project_id) == ("mine", None)


def test_host_create_leaves_a_droplet_from_outside_the_project_alone(tmp_path, monkeypatch, capsys):
    """A server made by hand sits in the account's default project; `create_droplet` reuses
    it and moves it in, so it existed already and must keep its firewall (review round 2)."""
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text("description: test\n", encoding="utf-8")
    state = {"in_project": False}
    fws = []

    def fake_json(args, **_k):
        if args[:3] == ["projects", "resources", "list"]:
            return ["do:droplet:1"] if state["in_project"] else []
        if args[:3] == ["compute", "droplet", "list"]:
            return [_active_droplet("test-prod")]
        if args[:3] == ["projects", "resources", "assign"]:
            state["in_project"] = True
            return []
        raise AssertionError(args)

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl_json", fake_json)
    import subprocess
    def fake_run(args, **_k):
        state["in_project"] = True
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", fake_run)
    monkeypatch.setattr("catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: Path("/doctl"))
    monkeypatch.setattr("catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl"))
    monkeypatch.setattr("catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host", lambda *_a, **_k: 0)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *_a, **_k: 0)
    monkeypatch.setattr("catalpa_tooling.deploy_do_link._run_host_dns_checks", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_firewall.ensure_droplet_firewall",
        lambda name, droplet_id, settings, **_k: fws.append(name) or 0,
    )
    from catalpa_tooling.doctl_droplets import _resolve_existing_droplet_for_create

    def fake_create(name, **kw):
        # what create_droplet does first with reuse_existing=True
        rc = _resolve_existing_droplet_for_create(
            name, project_id=kw["project_id"], context=kw["context"], reuse_existing=True
        )
        assert rc == 0, rc
        return 0

    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", fake_create)
    rc = cmd_env_host_create(config, "prod", ["--project", "11111111-1111-1111-1111-111111111111"])
    err = capsys.readouterr().err
    assert rc == 0
    assert fws == [], f"firewall attached to pre-existing droplet: {fws}"
    assert "already existed" in err


def test_host_create_reports_a_failed_droplet_lookup_without_a_traceback(tmp_path, monkeypatch, capsys) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create
    from catalpa_tooling.doctl_binary import DoctlCommandError

    config, _, seen = _host_create_harness(monkeypatch, tmp_path, "description: test\n")

    def broken(*_a, **_k):
        raise DoctlCommandError("Unable to initialize DigitalOcean API client", returncode=1)

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", broken)
    assert cmd_env_host_create(config, "prod", []) == 1
    assert seen["create"] == [], "nothing is created when the lookup failed"
    assert "Could not look up droplet 'test-prod'" in capsys.readouterr().err


# --- the "docker_host differs from droplet" note (found hand-testing #207) ---------------


def _note(capsys, configured, resolved="ssh://root@203.0.113.5", **kw) -> str:
    from catalpa_tooling.deploy_do_link import _compare_docker_host

    _compare_docker_host(configured, resolved, **kw)
    return capsys.readouterr().err


def test_docker_host_note_skipped_when_the_name_resolves_to_the_droplet(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link._hostname_resolves_to", lambda host, ip: (host, ip) == ("bero.example", "203.0.113.5")
    )
    assert _note(capsys, "ssh://root@bero.example") == ""


def test_docker_host_note_kept_for_another_address_or_user(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr("catalpa_tooling.deploy_do_link._hostname_resolves_to", lambda host, ip: False)
    assert "differs from droplet" in _note(capsys, "ssh://root@other.example")
    monkeypatch.setattr("catalpa_tooling.deploy_do_link._hostname_resolves_to", lambda host, ip: True)
    assert "differs from droplet" in _note(capsys, "ssh://deploy@bero.example")


def test_docker_host_note_never_for_a_rendered_host(capsys: pytest.CaptureFixture) -> None:
    configured = "ssh://deploy@staging.example/run/user/1001/podman/podman.sock"
    assert _note(capsys, configured, rendered=True) == ""


def test_host_write_refuses_on_a_rendered_host(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "staging"
    env_dir.mkdir(parents=True)
    info = env_dir / "info.yaml"
    text = "runtime: quadlet\ndocker_host: ssh://deploy@staging.example/run/user/1001/podman/podman.sock\n"
    info.write_text(text, encoding="utf-8")
    assert cmd_env_host(config, "staging", write=True) == 0
    assert "not for a rendered host" in capsys.readouterr().err
    assert info.read_text(encoding="utf-8") == text


def _sync_dns_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker_host: str, runtime: str):
    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    info_path = env_dir / "info.yaml"
    info_path.write_text(
        f"runtime: {runtime}\ndocker_host: {docker_host}\nsite_origin: app.example.test\n", encoding="utf-8"
    )
    monkeypatch.setattr("catalpa_tooling.doctl_binary.try_resolve_doctl_binary", lambda: Path("/doctl"))
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_for_link", lambda *_a, **_k: _active_droplet("test-prod")
    )
    return config, info_path


def test_host_sync_dns_on_a_rendered_host_also_moves_an_ip_docker_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config, info_path = _sync_dns_env(tmp_path, monkeypatch, "ssh://deploy@198.51.100.4/run/p.sock", "quadlet")
    synced: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.sync_host_dns",
        lambda config, info, *, droplet_ip, context, dry_run=False: synced.append((droplet_ip, dry_run)) or 0,
    )
    aliased: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.alias_known_host", lambda name, ip, **k: aliased.append((name, ip)) or 0
    )
    # --dry-run: records and docker_host untouched, nothing aliased
    before = info_path.read_text()
    assert cmd_env_host(config, "prod", sync_dns=True, dry_run=True) == 0
    assert synced == [("203.0.113.5", True)] and info_path.read_text() == before and aliased == []
    assert cmd_env_host(config, "prod", sync_dns=True) == 0
    assert "ssh://deploy@203.0.113.5/run/p.sock" in info_path.read_text()
    assert aliased == []  # docker_host named an IP: no name to give the key to
    info_path.write_text(info_path.read_text().replace("203.0.113.5", "host.example.test"))
    assert cmd_env_host(config, "prod", sync_dns=True) == 0
    assert aliased == [("host.example.test", "203.0.113.5")]


def test_host_sync_dns_names_the_key_alias_in_a_dry_run_and_warns_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config, info_path = _sync_dns_env(tmp_path, monkeypatch, "ssh://deploy@host.example.test/run/p.sock", "quadlet")
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *a, **k: 0)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.alias_known_host", lambda name, ip, **k: calls.append((name, ip)) or 1
    )
    assert cmd_env_host(config, "prod", sync_dns=True, dry_run=True) == 0
    err = capsys.readouterr().err
    assert "would give 'host.example.test' the SSH host key of 203.0.113.5" in err and calls == []
    assert cmd_env_host(config, "prod", sync_dns=True) == 0  # a failed alias is a warning, not a failure
    err = capsys.readouterr().err
    assert calls == [("host.example.test", "203.0.113.5")] and "ssh-keygen -R host.example.test" in err


def test_host_sync_dns_leaves_a_compose_docker_host_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host

    config, info_path = _sync_dns_env(tmp_path, monkeypatch, "ssh://root@198.51.100.4", "compose")
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *a, **k: 0)
    before = info_path.read_text()
    assert cmd_env_host(config, "prod", sync_dns=True) == 0
    assert info_path.read_text() == before


def test_host_create_login_failure_is_not_reported_as_a_droplet_lookup_failure(
    tmp_path, monkeypatch, capsys
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create
    from catalpa_tooling.doctl_binary import DoctlCommandError, explain_doctl_failure

    config, _, _seen = _host_create_harness(monkeypatch, tmp_path, "description: test\n")

    def no_login(*_a, **_k):
        raise DoctlCommandError(explain_doctl_failure("access token is required", context=None), returncode=1)

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", no_login)
    assert cmd_env_host_create(config, "prod", ["--project", "p"]) == 1
    err = capsys.readouterr().err
    assert "doctl auth init" in err and "Could not look up droplet" not in err

EXPECTED_HOST = ".".join(["app", "example", "org"])


def _words(text: str) -> set[str]:
    """The whitespace-separated words of ``text`` without surrounding punctuation."""
    return {w.strip(":,;()'\"") for w in text.split()}


def _dry_run_env(tmp_path: Path, info: str = "description: test\n") -> tuple:
    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    (env_dir / "info.yaml").write_text(info, encoding="utf-8")
    return config, env_dir / "info.yaml"


def test_host_create_dry_run_without_a_project_fails_like_the_real_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#325: no project configured and no --project: the dry run stops, as the real run does."""
    from catalpa_tooling.deploy_do_link import cmd_env_host_create
    from catalpa_tooling.doctl_projects import MISSING_PROJECT_MESSAGE

    config, _ = _dry_run_env(tmp_path)
    created: list[str] = []
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *a, **k: created.append("x") or 0)
    assert cmd_env_host_create(config, "prod", ["--dry-run"]) == 1
    assert MISSING_PROJECT_MESSAGE in capsys.readouterr().err
    assert created == []
    # ... and the global --dry-run spelling
    assert cmd_env_host_create(config, "prod", [], global_dry_run=True) == 1
    # a named project is enough for a dry run (it can't ask DigitalOcean whether it exists)
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *a, **k: 0)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda **k: [])
    assert cmd_env_host_create(config, "prod", ["--dry-run", "--project", "Some Project"]) == 0


def test_host_create_dry_run_shows_firewall_dns_known_hosts_and_docker_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#326: the steps after the droplet exists are printed, and none of them is done."""
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config, info_path = _dry_run_env(
        tmp_path,
        "site_origin: https://app.example.org\ndocker_host: ssh://root@1.2.3.4\n",
    )
    before = info_path.read_text(encoding="utf-8")
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *a, **k: 0)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda **k: ["example.org"])
    doctl_calls: list[list[str]] = []

    def fake_doctl_json(args, **_k):  # reads only: no zone has records yet
        doctl_calls.append(list(args))
        return []

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl_json", fake_doctl_json)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.run_doctl",
        lambda *a, **k: pytest.fail("a dry run must not change anything through doctl"),
    )
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_known_host",
        lambda *a, **k: pytest.fail("a dry run must not scan host keys"),
    )

    assert cmd_env_host_create(config, "prod", ["--dry-run", "--project", "p"]) == 0
    err = capsys.readouterr().err
    assert "dry-run: firewall dk-" in err and "in " in err
    assert "would set docker_host" in err and "<droplet-ip>" in err
    assert "would register <droplet-ip>'s SSH host key" in err
    assert EXPECTED_HOST in _words(err)
    assert "would be pointed at <droplet-ip>" in err
    assert info_path.read_text(encoding="utf-8") == before
    # reads only: the domains, and (#355) the droplet list that finds a droplet to reuse
    assert all(a[:2] == ["compute", "domain"] or a == ["compute", "droplet", "list"] for a in doctl_calls)


def test_host_create_dry_run_dns_falls_back_to_names_without_a_doctl_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create
    from catalpa_tooling.doctl_binary import DoctlCommandError

    config, _ = _dry_run_env(tmp_path, "site_origin: https://app.example.org\n")
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *a, **k: 0)

    def no_login(**_k):
        raise DoctlCommandError("access token is required", returncode=1)

    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", no_login)
    assert cmd_env_host_create(config, "prod", ["--dry-run", "--project", "p"]) == 0
    err = capsys.readouterr().err
    assert "could not ask DigitalOcean which domains it manages" in err
    assert EXPECTED_HOST in _words(err)


def test_host_create_dry_run_firewall_false_and_storage_volumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling.deploy_do_link import cmd_env_host_create

    config, _ = _dry_run_env(
        tmp_path,
        "docker_host: ssh://root@1.2.3.4\ndigitalocean:\n  firewall: false\n  region: sgp1\n  size: s-1vcpu-1gb\n"
        "storage:\n  volumes:\n    caddy_data:\n      path: /mnt/caddy\n      digitalocean:\n        size_gib: 5\n",
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *a, **k: 0)
    assert cmd_env_host_create(config, "prod", ["--dry-run", "--project", "p"]) == 0
    err = capsys.readouterr().err
    assert "no cloud firewall (digitalocean.firewall: false)" in err and "dry-run: firewall dk-" not in err
    assert "DigitalOcean volume" in err and "(5 GiB)" in err and "/mnt/caddy" in err

# --- a reused droplet that differs from what was requested (#160) ---------------------------------


def _existing_droplet(**over) -> dict:
    d = {
        "id": 42,
        "name": "test-prod",
        "image": {"id": 1, "slug": "ubuntu-24-04-x64"},
        "size_slug": "s-1vcpu-1gb",
        "region": {"slug": "sgp1"},
        "networks": {"v4": []},
    }
    d.update(over)
    return d


def test_droplet_differences() -> None:
    from catalpa_tooling.doctl_droplets import droplet_differences

    d = _existing_droplet()
    assert droplet_differences(d, image="ubuntu-24-04-x64", size="s-1vcpu-1gb", region="sgp1") == []
    assert droplet_differences(d, image=None, size=None, region=None) == []
    assert droplet_differences(d, image="ubuntu-26-04-x64", size="s-2vcpu-4gb", region="fra1") == [
        "image ubuntu-24-04-x64 (requested ubuntu-26-04-x64)",
        "size s-1vcpu-1gb (requested s-2vcpu-4gb)",
        "region sgp1 (requested fra1)",
    ]
    # A custom image has an ID and no slug; the requested ID matches it.
    fcos = _existing_droplet(image={"id": 123456, "slug": ""})
    assert droplet_differences(fcos, image="123456", size=None, region=None) == []
    assert droplet_differences(fcos, image="999", size=None, region=None) == ["image 123456 (requested 999)"]
    # A null slug (deprecated/private image) can't be compared with a requested slug: no warning.
    null_slug = _existing_droplet(image={"id": 12345, "slug": None})
    assert droplet_differences(null_slug, image="ubuntu-24-04-x64", size=None, region=None) == []
    # Case and whitespace don't make a difference.
    assert droplet_differences(d, image=" Ubuntu-24-04-X64 ", size="S-1VCPU-1GB ", region=" SGP1") == []
    # JSON without the fields: nothing to compare, nothing to warn about.
    assert droplet_differences({"id": 1}, image="x", size="y", region="z") == []


@pytest.mark.parametrize("where", ["in the project", "outside the project"])
def test_reusing_a_droplet_warns_when_it_differs(
    where: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling.doctl_droplets import _resolve_existing_droplet_for_create

    droplet = _existing_droplet()
    inside = where == "in the project"
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.find_project_droplet_by_name",
        lambda *a, **k: droplet if inside else None,
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.find_project_droplet_id_by_name",
        lambda *a, **k: 42 if inside else None,
    )
    monkeypatch.setattr(
        "catalpa_tooling.deploy_do_link.find_droplet_by_name", lambda *a, **k: droplet
    )
    monkeypatch.setattr("catalpa_tooling.doctl_projects.ensure_droplet_in_project", lambda *a, **k: None)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.wait_for_project_droplet_by_name", lambda *a, **k: droplet
    )

    def run(**requested):
        return _resolve_existing_droplet_for_create(
            "test-prod", project_id="p", context=None, reuse_existing=True, **requested
        )

    assert run(image="ubuntu-26-04-x64", size="s-1vcpu-1gb", region="sgp1") == 0  # warns, never fails
    err = capsys.readouterr().err
    assert "Warning" in err and "image ubuntu-24-04-x64 (requested ubuntu-26-04-x64)" in err
    assert "reused as it is" in err and "size s-1vcpu-1gb" not in err and "region sgp1" not in err

    assert run(image="ubuntu-24-04-x64", size="s-1vcpu-1gb", region="sgp1") == 0
    assert "Warning" not in capsys.readouterr().err


def test_defaulted_image_does_not_warn_through_create_droplet(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nobody requested an image, so a droplet on an older Ubuntu is not 'different'; an explicit
    one that differs does warn (the whole path, create_droplet -> reuse)."""
    from catalpa_tooling.doctl_droplets import create_droplet

    droplet = _existing_droplet(image={"id": 1, "slug": "ubuntu-22-04-x64"})
    monkeypatch.setattr("catalpa_tooling.doctl_projects.find_project_droplet_id_by_name", lambda *a, **k: 42)
    monkeypatch.setattr("catalpa_tooling.doctl_projects.find_project_droplet_by_name", lambda *a, **k: droplet)
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.list_account_ssh_key_ids", lambda **k: ("k",))
    common = dict(size="s-1vcpu-1gb", region="sgp1", project_id="p", reuse_existing=True)

    assert create_droplet("test-prod", **common) == 0
    err = capsys.readouterr().err
    assert "continuing provisioning" in err and "Warning" not in err

    assert create_droplet("test-prod", image="ubuntu-24-04-x64", **common) == 0
    assert "image ubuntu-22-04-x64 (requested ubuntu-24-04-x64)" in capsys.readouterr().err
