"""Tests for DigitalOcean DNS helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from catalpa_tooling.doctl_domains import (
    DEFAULT_DNS_TTL,
    DnsConfigError,
    DnsTtlConfigError,
    env_shared_domains,
    host_dns_records_at,
    do_dns_resolve_ipv4,
    env_dns_ttl,
    find_a_record,
    find_cname_record,
    hostname_to_zone_and_record_name,
    sync_host_dns,
    targets_from_site_origins,
    verify_host_dns,
)
from catalpa_tooling.doctl_projects import (
    domain_names_from_resource_urns,
    list_project_domain_urns,
)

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
digitalocean:
  project_name: my-proj
"""


def _load_config(tmp_path: Path):
    from catalpa_tooling.config import load_project_config

    (tmp_path / "tooling.yaml").write_text(_MINIMAL_TOOLING, encoding="utf-8")
    return load_project_config(tmp_path)


def test_hostname_to_zone_apex() -> None:
    t = hostname_to_zone_and_record_name("catalpa.io", ["catalpa.io", "io"])
    assert t is not None
    assert t.zone == "catalpa.io"
    assert t.record_name == "@"


def test_hostname_to_zone_apex_subdomain_zone() -> None:
    t = hostname_to_zone_and_record_name("khs.temp.build", ["temp.build", "khs.temp.build"])
    assert t is not None
    assert t.zone == "khs.temp.build"
    assert t.record_name == "@"


def test_hostname_to_zone_www() -> None:
    t = hostname_to_zone_and_record_name("www.catalpa.io", ["catalpa.io"])
    assert t is not None
    assert t.zone == "catalpa.io"
    assert t.record_name == "www"


def test_hostname_to_zone_staging() -> None:
    t = hostname_to_zone_and_record_name(
        "staging.catalpa.io",
        ["catalpa.io", "getbero.io"],
    )
    assert t is not None
    assert t.zone == "catalpa.io"
    assert t.record_name == "staging"


def test_hostname_to_zone_longest_match() -> None:
    t = hostname_to_zone_and_record_name(
        "app.staging.catalpa.io",
        ["catalpa.io", "staging.catalpa.io"],
    )
    assert t is not None
    assert t.zone == "staging.catalpa.io"
    assert t.record_name == "app"


def test_hostname_to_zone_unknown() -> None:
    assert hostname_to_zone_and_record_name("example.com", ["catalpa.io"]) is None


def test_targets_from_site_origins() -> None:
    targets, skipped = targets_from_site_origins(
        ["staging.catalpa.io", "external.example.com"],
        ["catalpa.io"],
    )
    assert len(targets) == 1
    assert targets[0].hostname == "staging.catalpa.io"
    assert skipped == ["external.example.com"]


def test_domain_names_from_resource_urns() -> None:
    urns = ["do:domain:catalpa.io", "do:droplet:1", "do:domain:getbero.io"]
    assert domain_names_from_resource_urns(urns) == ["catalpa.io", "getbero.io"]


def test_list_project_domain_urns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.list_project_resource_urns",
        lambda _pid, *, context: [
            "do:domain:Catalpa.IO",
            "do:droplet:99",
        ],
    )
    assert list_project_domain_urns("proj-1", context=None) == {"catalpa.io"}


def test_do_dns_resolve_ipv4_via_cname(monkeypatch: pytest.MonkeyPatch) -> None:
    records_by_zone: dict[str, list[dict[str, Any]]] = {
        "catalpa.io": [
            {"type": "A", "name": "@", "data": "203.0.113.5"},
            {"type": "CNAME", "name": "www", "data": "catalpa.io."},
        ],
    }

    def fake_list(zone: str, *, context: str | None) -> list[dict[str, Any]]:
        return records_by_zone.get(zone, [])

    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_domain_records",
        fake_list,
    )
    assert (
        do_dns_resolve_ipv4("www.catalpa.io", ["catalpa.io"], context=None)
        == "203.0.113.5"
    )
    assert find_cname_record("catalpa.io", "www", context=None) is not None


def test_do_dns_resolve_ipv4_cname_to_at_apex(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [
        {"type": "A", "name": "@", "data": "203.0.113.5"},
        {"type": "CNAME", "name": "www", "data": "@"},
    ]

    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_domain_records",
        lambda _zone, *, context: records,
    )
    assert (
        do_dns_resolve_ipv4("www.catalpa.io", ["catalpa.io"], context=None)
        == "203.0.113.5"
    )


def test_find_a_record_matches_apex_at(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [
        {"id": 1, "type": "A", "name": "@", "data": "1.2.3.4"},
        {"id": 2, "type": "A", "name": "www", "data": "1.2.3.4"},
    ]

    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_domain_records",
        lambda _zone, *, context: records,
    )
    found = find_a_record("catalpa.io", "@", context=None)
    assert found is not None
    assert found["data"] == "1.2.3.4"


def _patch_dns_api(monkeypatch: pytest.MonkeyPatch, *, record_ip: str) -> None:
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-uuid",
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.list_project_domain_urns",
        lambda *_a, **_k: {"catalpa.io"},
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.find_a_record",
        lambda zone, name, *, context: {
            "id": 9,
            "type": "A",
            "name": name,
            "data": record_ip,
        },
    )


def test_verify_host_dns_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _load_config(tmp_path)
    _patch_dns_api(monkeypatch, record_ip="203.0.113.5")
    info = {"site_origin": ["staging.catalpa.io"]}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0


def test_verify_host_dns_wrong_ip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _load_config(tmp_path)
    _patch_dns_api(monkeypatch, record_ip="198.51.100.1")
    info = {"site_origin": ["staging.catalpa.io"]}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 1


def test_verify_host_dns_www_cname_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    records_by_zone: dict[str, list[dict[str, Any]]] = {
        "catalpa.io": [
            {"type": "A", "name": "@", "data": "203.0.113.5"},
            {"type": "CNAME", "name": "www", "data": "catalpa.io."},
        ],
    }

    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-uuid",
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.list_project_domain_urns",
        lambda *_a, **_k: {"catalpa.io"},
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_domain_records",
        lambda zone, *, context: records_by_zone.get(zone, []),
    )
    info = {"site_origin": ["www.catalpa.io"]}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert "203.0.113.5" in capsys.readouterr().err


def test_verify_host_dns_www_cname_to_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DO often uses ``@`` as CNAME rdata for the zone apex."""
    config = _load_config(tmp_path)
    records_by_zone: dict[str, list[dict[str, Any]]] = {
        "catalpa.io": [
            {"type": "A", "name": "@", "data": "203.0.113.5"},
            {"type": "CNAME", "name": "www", "data": "@"},
        ],
    }

    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *_a, **_k: "proj-uuid",
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.list_project_domain_urns",
        lambda *_a, **_k: {"catalpa.io"},
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_domain_records",
        lambda zone, *, context: records_by_zone.get(zone, []),
    )
    info = {"site_origin": ["www.catalpa.io"]}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0


def test_verify_host_dns_skips_external(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    info = {"site_origin": ["not-on-do.example.com"]}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert "skipping DigitalOcean DNS check" in capsys.readouterr().err


def test_verify_host_dns_excluded_origin_note_names_the_digitalocean_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The #329 note skips only the DO check, not the public one (#362)."""
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["catalpa.io"])
    info = {"site_origin": ["ext.catalpa.io"], "dns_exclude_origins": ["ext.catalpa.io"]}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert "skipping DigitalOcean DNS check" in capsys.readouterr().err


def test_env_dns_ttl_default() -> None:
    assert env_dns_ttl({}) == DEFAULT_DNS_TTL
    assert env_dns_ttl({"digitalocean": {}}) == DEFAULT_DNS_TTL


def test_env_dns_ttl_from_info() -> None:
    assert env_dns_ttl({"digitalocean": {"dns_ttl": 3600}}) == 3600


def test_env_dns_ttl_rejects_invalid() -> None:
    with pytest.raises(DnsTtlConfigError, match="integer"):
        env_dns_ttl({"digitalocean": {"dns_ttl": "300"}})
    with pytest.raises(DnsTtlConfigError, match="between"):
        env_dns_ttl({"digitalocean": {"dns_ttl": 10}})


def test_sync_host_dns_skips_cname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    records = [
        {"type": "A", "name": "@", "data": "203.0.113.5"},
        {"type": "CNAME", "name": "www", "data": "catalpa.io."},
    ]

    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_domain_records",
        lambda _zone, *, context: records,
    )
    run_calls: list[list[str]] = []

    def fake_run(args: list[str], *, context: str | None, **kwargs: Any) -> Any:
        run_calls.append(list(args))
        from types import SimpleNamespace

        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", fake_run)
    info = {"site_origin": ["www.catalpa.io"]}
    assert sync_host_dns(
        config, info, droplet_ip="203.0.113.5", context=None, dry_run=False
    ) == 0
    err = capsys.readouterr().err
    assert "uses CNAME" in err
    assert run_calls == []


def test_sync_host_dns_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    created: list[list[str]] = []

    def fake_run(args: list[str], *, context: str | None, **kwargs: Any) -> Any:
        created.append(list(args))
        from types import SimpleNamespace

        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", fake_run)
    info = {"site_origin": ["staging.catalpa.io"]}
    assert sync_host_dns(
        config, info, droplet_ip="203.0.113.5", context=None, dry_run=True
    ) == 0
    err = capsys.readouterr().err
    assert "dry-run" in err
    assert "--record-ttl" in err
    assert str(DEFAULT_DNS_TTL) in err
    assert "DNS sync complete" not in err  # a dry run changes nothing (#362)


def test_sync_host_dns_real_run_says_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["catalpa.io"])
    monkeypatch.setattr("catalpa_tooling.doctl_domains._upsert_a_record", lambda *a, **k: None)
    info = {"site_origin": ["staging.catalpa.io"]}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert "DNS sync complete: 1 hostname(s) on DO-managed zone(s)." in capsys.readouterr().err


def test_sync_host_dns_and_verify_include_dns_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["example.org"])
    upserts: list[str] = []
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains._upsert_a_record",
        lambda target, ip, *, context, dry_run, ttl: upserts.append(target.hostname),
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    info = {"site_origin": "https://example.org", "dns_origins": ["admin.example.org", "stats.example.org"]}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert upserts == ["example.org", "admin.example.org", "stats.example.org"]
    # verify reports an extra name that points elsewhere
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id", lambda *_a, **_k: "proj-uuid"
    )
    monkeypatch.setattr("catalpa_tooling.doctl_projects.list_project_domain_urns", lambda *_a, **_k: {"example.org"})
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.find_a_record",
        lambda zone, name, *, context: {"id": 1, "type": "A", "name": name,
                                         "data": "198.51.100.9" if name == "admin" else "203.0.113.5"},
    )
    capsys.readouterr()
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 1
    assert "admin.example.org" in capsys.readouterr().err


def test_sync_host_dns_says_what_changes_before_changing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["example.org"])
    existing = {"app": {"id": 1, "data": "198.51.100.1", "ttl": 300}, "ok": {"id": 2, "data": "203.0.113.5", "ttl": 300}}
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda zone, name, *, context: existing.get(name))
    seen_plan_before_upsert: list[bool] = []

    def fake_upsert(target: Any, ip: str, *, context: str | None, dry_run: bool, ttl: int) -> None:
        seen_plan_before_upsert.append("change A 198.51.100.1 -> 203.0.113.5" in capsys.readouterr().err)

    monkeypatch.setattr("catalpa_tooling.doctl_domains._upsert_a_record", fake_upsert)
    info = {"site_origin": ["app.example.org", "ok.example.org", "new.example.org"]}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert seen_plan_before_upsert[0] is True


def test_sync_host_dns_plan_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["example.org"])
    existing = {"app": {"id": 1, "data": "198.51.100.1"}, "ok": {"id": 2, "data": "203.0.113.5"}}
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda zone, name, *, context: existing.get(name))
    monkeypatch.setattr("catalpa_tooling.doctl_domains._upsert_a_record", lambda *a, **k: None)
    info = {"site_origin": ["app.example.org", "ok.example.org", "new.example.org"]}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None, dry_run=True) == 0
    err = capsys.readouterr().err
    assert "would be pointed at 203.0.113.5" in err
    assert "app.example.org: change A 198.51.100.1 -> 203.0.113.5" in err
    assert "ok.example.org: already -> 203.0.113.5" in err
    assert "new.example.org: create A -> 203.0.113.5" in err


def test_sync_host_dns_includes_redirect_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["example.org", "example.com"],
    )
    dry_msgs: list[str] = []

    def fake_upsert(target: Any, ip: str, *, context: str | None, dry_run: bool, ttl: int) -> None:
        dry_msgs.append(f"{target.hostname}->{ip}")

    monkeypatch.setattr("catalpa_tooling.doctl_domains._upsert_a_record", fake_upsert)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    info = {
        "site_origin": "https://example.org",
        "redirect_origins": ["www.example.org", "example.com"],
    }
    assert sync_host_dns(
        config, info, droplet_ip="203.0.113.5", context=None, dry_run=True
    ) == 0
    assert dry_msgs == [
        "example.org->203.0.113.5",
        "www.example.org->203.0.113.5",
        "example.com->203.0.113.5",
    ]


def test_sync_host_dns_uses_env_dns_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.run_doctl",
        lambda *a, **k: __import__("types").SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    info = {
        "site_origin": ["staging.catalpa.io"],
        "digitalocean": {"dns_ttl": 3600},
    }
    assert sync_host_dns(
        config, info, droplet_ip="203.0.113.5", context=None, dry_run=True
    ) == 0
    assert "3600" in capsys.readouterr().err


def test_sync_host_dns_invalid_ttl_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["catalpa.io"],
    )
    info = {"site_origin": ["staging.catalpa.io"], "digitalocean": {"dns_ttl": 5}}
    assert sync_host_dns(
        config, info, droplet_ip="203.0.113.5", context=None, dry_run=True
    ) == 1
    assert "dns_ttl" in capsys.readouterr().err.lower()


def test_sync_host_dns_apex_uses_at_record_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["khs.temp.build"],
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.find_a_record_exact",
        lambda *a, **k: None,
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    created: list[list[str]] = []

    def fake_run(args: list[str], *, context: str | None, **kwargs: Any) -> Any:
        created.append(list(args))
        from types import SimpleNamespace

        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", fake_run)
    info = {"site_origin": ["https://khs.temp.build"]}
    assert sync_host_dns(
        config, info, droplet_ip="178.128.109.40", context=None, dry_run=False
    ) == 0
    assert created
    assert "--record-name" in created[0]
    assert created[0][created[0].index("--record-name") + 1] == "@"


def test_sync_host_dns_removes_malformed_apex_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["khs.temp.build"],
    )
    malformed = {"id": 42, "type": "A", "name": "khs.temp.build", "data": "178.128.109.40"}
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.find_a_record_exact",
        lambda zone, name, *, context: malformed if name == zone else None,
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, context: str | None, **kwargs: Any) -> Any:
        calls.append(list(args))
        from types import SimpleNamespace

        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", fake_run)
    info = {"site_origin": ["https://khs.temp.build"]}
    assert sync_host_dns(
        config, info, droplet_ip="178.128.109.40", context=None, dry_run=False
    ) == 0
    err = capsys.readouterr().err
    assert "Removing malformed apex A record" in err
    assert calls[0][0:4] == ["compute", "domain", "records", "delete"]
    assert calls[1][calls[1].index("--record-name") + 1] == "@"


# --- #324: names several labels below a managed zone ---------------------------------


def test_hostname_to_zone_multi_label_below_zone() -> None:
    t = hostname_to_zone_and_record_name("stats.app-staging.temp.build", ["temp.build"])
    assert t is not None
    assert (t.zone, t.record_name) == ("temp.build", "stats.app-staging")


def test_hostname_to_zone_multi_label_prefers_longest_zone() -> None:
    t = hostname_to_zone_and_record_name(
        "stats.app-staging.temp.build", ["temp.build", "app-staging.temp.build"]
    )
    assert t is not None
    assert (t.zone, t.record_name) == ("app-staging.temp.build", "stats")


def test_sync_host_dns_creates_dotted_record_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["temp.build"])
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_domain_records", lambda zone, *, context: [])
    cmds: list[list[str]] = []

    def fake_run(args: list[str], *, context: str | None, **kwargs: Any) -> Any:
        cmds.append(args)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl", fake_run)
    info = {"site_origin": "https://app-staging.temp.build", "dns_origins": ["stats.app-staging.temp.build"]}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    names = [c[c.index("--record-name") + 1] for c in cmds if "create" in c]
    assert names == ["app-staging", "stats.app-staging"]


# --- #328: digitalocean.shared_domains -----------------------------------------------


def _verify_shared_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["temp.build"])
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id", lambda *_a, **_k: "proj-uuid")
    monkeypatch.setattr("catalpa_tooling.doctl_projects.list_project_domain_urns", lambda *_a, **_k: set())
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.find_a_record",
        lambda zone, name, *, context: {"id": 1, "type": "A", "name": name, "data": "203.0.113.5"},
    )
    return config


def test_verify_host_dns_warns_about_unassigned_zone_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _verify_shared_setup(tmp_path, monkeypatch)
    info = {"site_origin": "https://app.temp.build"}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 1
    assert "not assigned to the configured DigitalOcean project" in capsys.readouterr().err


def test_verify_host_dns_shared_domains_silences_project_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _verify_shared_setup(tmp_path, monkeypatch)
    info = {"site_origin": "https://app.temp.build", "digitalocean": {"shared_domains": ["Temp.Build"]}}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert "not assigned" not in capsys.readouterr().err


def test_env_shared_domains_parsing_and_validation() -> None:
    assert env_shared_domains({}) == set()
    assert env_shared_domains({"digitalocean": {"shared_domains": "a.io, b.io."}}) == {"a.io", "b.io"}
    with pytest.raises(DnsConfigError):
        env_shared_domains({"digitalocean": {"shared_domains": 5}})
    with pytest.raises(DnsConfigError):
        env_shared_domains({"digitalocean": {"shared_domains": [{"x": 1}]}})


def test_verify_host_dns_invalid_shared_domains_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _verify_shared_setup(tmp_path, monkeypatch)
    info = {"site_origin": "https://app.temp.build", "digitalocean": {"shared_domains": 5}}
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 1
    assert "shared_domains" in capsys.readouterr().err


# --- #329: dns_exclude_origins -------------------------------------------------------


def test_dns_exclude_origins_left_out_of_sync_verify_and_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.list_registered_domains",
        lambda *, context: ["example.org", "app.partner.example"],
    )
    upserts: list[str] = []
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains._upsert_a_record",
        lambda target, ip, *, context, dry_run, ttl: upserts.append(target.hostname),
    )
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_cname_record", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.find_a_record", lambda *a, **k: None)
    info = {
        "site_origin": "https://app.partner.example",
        "dns_origins": ["admin.example.org"],
        "dns_exclude_origins": ["https://app.partner.example"],
    }
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert upserts == ["admin.example.org"]
    assert "externally managed" in capsys.readouterr().err

    looked_up: list[str] = []
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.find_a_record_exact",
        lambda zone, name, *, context: looked_up.append(f"{name}.{zone}") or None,
    )
    found, _ = host_dns_records_at(info, droplet_ip="203.0.113.5", context=None)
    assert found == [] and looked_up == ["admin.example.org"]


def test_dns_exclude_origins_only_excluded_does_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    config = _load_config(tmp_path)

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("DO DNS must not be touched")

    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", boom)
    info = {"site_origin": "https://app.partner.example", "dns_exclude_origins": "app.partner.example"}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 0
    assert "externally managed" in capsys.readouterr().err


def test_dns_exclude_origins_still_in_public_dns_names() -> None:
    from catalpa_tooling.site_origin import dns_hostnames_from_info

    info = {"site_origin": "https://app.partner.example", "dns_exclude_origins": ["app.partner.example"]}
    assert dns_hostnames_from_info(info) == ["app.partner.example"]


def test_dns_exclude_origins_rejects_bad_type() -> None:
    from catalpa_tooling.site_origin import parse_dns_exclude_origins_from_info

    with pytest.raises(ValueError, match="dns_exclude_origins"):
        parse_dns_exclude_origins_from_info({"dns_exclude_origins": 5})


# --- review follow-ups ---------------------------------------------------------------


def test_hostname_to_zone_requires_label_boundary() -> None:
    assert hostname_to_zone_and_record_name("notexample.com", ["example.com"]) is None


def test_hostname_to_zone_is_case_insensitive() -> None:
    t = hostname_to_zone_and_record_name("Stats.App.Example.COM", ["example.com"])
    assert t is not None and (t.zone, t.record_name) == ("example.com", "stats.app")


def test_dns_exclude_origins_case_insensitive_and_exact() -> None:
    from catalpa_tooling.site_origin import do_dns_hostnames_from_info

    info = {
        "site_origin": ["https://App.Partner.Example", "https://www.partner.example"],
        "dns_exclude_origins": ["app.partner.example"],
    }
    assert do_dns_hostnames_from_info(info) == ["www.partner.example"]


def test_dns_exclude_origins_nested_env_form() -> None:
    from catalpa_tooling.site_origin import do_dns_hostnames_from_info

    info = {"site_origin": "https://a.example.org", "dns_origins": ["b.example.org"],
            "env": {"dns_exclude_origins": ["b.example.org"]}}
    assert do_dns_hostnames_from_info(info) == ["a.example.org"]


def test_bad_dns_exclude_origins_is_a_clean_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling.doctl_domains import remove_host_dns

    config = _load_config(tmp_path)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda *, context: ["example.org"])
    info = {"site_origin": "https://example.org", "dns_exclude_origins": 5}
    assert sync_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 1
    assert verify_host_dns(config, info, droplet_ip="203.0.113.5", context=None) == 1
    assert remove_host_dns(info, droplet_ip="203.0.113.5", context=None) == 1
    assert capsys.readouterr().err.count("dns_exclude_origins must be") == 3
    with pytest.raises(DnsConfigError):
        host_dns_records_at(info, droplet_ip="203.0.113.5", context=None)
