"""Tooling 2.0 M6: ``dk <env> host create`` for a rendered host, and ``storage.data_volume``
shared by both runtimes. doctl, the render check, Butane and provisioning are faked."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from catalpa_tooling.config import load_project_config
from catalpa_tooling.deploy_do_link import cmd_env_host_create
from catalpa_tooling.fcos.settings import FcosConfigError, parse_fcos_settings
from catalpa_tooling.storage_config import (
    StorageConfigError,
    parse_data_volume,
    parse_storage_volumes_from_info,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fcos"
IP = "203.0.113.20"
DO = "digitalocean:\n  droplet_name: site-staging\n  image: '123456'\n  region: sgp1\n  size: s-2vcpu-4gb\n"


# --- storage.data_volume ---------------------------------------------------------------------


def test_data_volume_absent_is_the_quadlet_default() -> None:
    s = parse_fcos_settings({"fcos": {"hostname": "fcos"}})
    assert (s.data_mount, s.block_volume, s.block_volume_size, s.block_volume_filesystem) == (
        "/var/mnt/data", None, 10, "xfs",
    )  # fmt: skip


def test_data_volume_settings() -> None:
    info = {"storage": {"data_volume": {"path": "/srv/data", "digitalocean": {"name": "x-data", "size_gib": 50}}}}
    s = parse_fcos_settings(info)
    assert (s.data_mount, s.block_volume, s.block_volume_size) == ("/srv/data", "x-data", 50)
    s = parse_fcos_settings({"storage": {"data_volume": {"path": "/srv/data"}}})
    assert (s.data_mount, s.block_volume) == ("/srv/data", False)  # no DO volume: the root disk


@pytest.mark.parametrize(
    "info,message",
    [
        ({"storage": {"data_volume": {"digitalocean": {"name": "x"}}}}, "size_gib is required"),
        ({"storage": {"data_volume": {"path": "relative"}}}, "absolute path"),
        ({"storage": {"data_volume": {"pth": "/x"}}}, "unknown keys pth"),
        ({"storage": {"volumes": {"pgdata": {"path": "/x"}}}}, "storage.data_volume"),
        ({"fcos": {"data_mount": "/x"}}, "unknown fcos keys: data_mount"),
        ({"fcos": {"block_volume": "x"}}, "unknown fcos keys: block_volume"),
    ],
)
def test_bad_or_old_storage_settings_are_refused(info, message) -> None:
    with pytest.raises(FcosConfigError, match=message):
        parse_fcos_settings(info)


def test_compose_envs_dont_take_data_volume_yet(minimal_project) -> None:
    info = {"storage": {"data_volume": {"path": "/mnt/data"}}}
    with pytest.raises(StorageConfigError, match="M7"):
        parse_storage_volumes_from_info(info, minimal_project)
    # A quadlet env's storage.volumes aren't compose's to read.
    assert parse_storage_volumes_from_info({"runtime": "quadlet", **info}, minimal_project) == {}
    assert parse_data_volume({}) is None


# --- host create ------------------------------------------------------------------------------


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "site"
    shutil.copytree(FIXTURES / "site", root, ignore=shutil.ignore_patterns("expected"))
    env = root / "docker" / "envs" / "staging"
    shutil.copytree(FIXTURES / "site" / "expected", env / "generated" / "fcos")
    info = env / "info.yaml"
    info.write_text(info.read_text() + DO)
    monkeypatch.chdir(root)
    return load_project_config(root), info


@pytest.fixture
def do(monkeypatch: pytest.MonkeyPatch):
    """Records what would change on DigitalOcean and the host."""
    state = {"droplet": None, "created": False, "volume": None, "calls": []}
    calls = state["calls"]

    monkeypatch.setattr("catalpa_tooling.fcos.render.render_env", lambda config, env: object())
    monkeypatch.setattr("catalpa_tooling.fcos.cli._check", lambda *a, **k: 0)
    monkeypatch.setattr("catalpa_tooling.fcos.host.compile_ignition", lambda gen_dir: b'{"ignition":{}}')
    monkeypatch.setattr("catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: None)
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id", lambda *a, **k: "proj")
    from catalpa_tooling import doctl_projects

    real_dry_run_resolver = doctl_projects.resolve_project_id_dry_run
    state["real_project_resolver"] = False  # a test sets it to use the real dry-run resolver

    def dry_run_project(*a, **k):
        return real_dry_run_resolver(*a, **k) if state["real_project_resolver"] else "proj"

    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id_dry_run", dry_run_project)

    def find_droplet(config, link, **k):
        if state["created"]:
            return {"id": 7, "name": link.droplet_name, "networks": {"v4": [{"type": "public", "ip_address": IP}]}}
        return state["droplet"]

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", find_droplet)
    monkeypatch.setattr("catalpa_tooling.deploy_do_link._orphan_droplet_message", lambda *a, **k: None)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_block_storage.find_volume_by_name",
        lambda name, **k: state["volume"] if state["volume"] and state["volume"]["name"] == name else None,
    )

    def create_volume(name, size, region, **k):
        calls.append(("create_volume", name, size, region))
        return {"id": "vol-new", "name": name}

    monkeypatch.setattr("catalpa_tooling.doctl_block_storage.create_volume", create_volume)
    monkeypatch.setattr(
        "catalpa_tooling.fcos.host_create._assign_volume_to_project",
        lambda vid, pid, **k: calls.append(("assign", vid, pid)) or 0,
    )

    def create_droplet(name, **k):
        calls.append(("create_droplet", name, k))
        if not k["dry_run"]:
            state["created"] = True
        return 0

    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", create_droplet)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_firewall.ensure_droplet_firewall",
        lambda name, droplet_id, settings, **k: calls.append(("firewall", name, droplet_id)) or 0,
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_domains.sync_host_dns",
        lambda config, info, droplet_ip, **k: calls.append(("dns", droplet_ip)) or 0,
    )
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_known_host",
        lambda host, **k: calls.append(("known_host", host)) or 0,
    )
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.alias_known_host",
        lambda name, ip, **k: calls.append(("alias", name, ip)) or 0,
    )
    monkeypatch.setattr(
        "catalpa_tooling.fcos.cli._provision",
        lambda ns, config, env, c, target, **k: calls.append(("provision", target.address, ns.no_start)) or 0,
    )
    monkeypatch.setattr(
        "catalpa_tooling.fcos.cli.start_stack", lambda c, target: calls.append(("start", target.address)) or 0
    )
    return state


def names(calls) -> list[str]:
    return [c[0] for c in calls]


def test_a_new_host_gets_a_new_volume_the_ignition_dns_and_provisioning(site, do) -> None:
    config, _info = site
    assert cmd_env_host_create(config, "staging", []) == 0
    calls = do["calls"]
    assert names(calls) == [
        "create_volume", "assign", "create_droplet", "firewall", "dns", "known_host", "alias", "provision",
    ]  # fmt: skip
    assert calls[3] == ("firewall", "site-staging", 7)
    # Later dk commands connect by docker_host's name: it gets the new droplet's keys.
    assert calls[5] == ("known_host", IP) and calls[6] == ("alias", "staging.site.example", IP)
    assert calls[0][1:] == ("site-staging-data", 10, "sgp1")
    _n, droplet, k = calls[2]
    assert droplet == "site-staging"
    assert k["user_data"] == '{"ignition":{}}' and k["volume_ids"] == ("vol-new",)
    assert k["image"] == "123456" and k["enable_monitoring"] is False and k["reuse_existing"] is False
    assert calls[-1] == ("provision", IP, False)


def test_a_kept_volume_is_reused_and_no_start_is_passed_on(site, do, capsys) -> None:
    config, _ = site
    do["volume"] = {"id": "vol-kept", "name": "site-staging-data", "size_gigabytes": 10,
                    "droplet_ids": [], "region": {"slug": "sgp1"}}  # fmt: skip
    assert cmd_env_host_create(config, "staging", ["--no-start"]) == 0
    calls = do["calls"]
    assert "create_volume" not in names(calls)
    assert calls[0][2]["volume_ids"] == ("vol-kept",)
    assert calls[-1] == ("provision", IP, True)
    assert "reusing it, with its data" in capsys.readouterr().err


@pytest.mark.parametrize(
    "setup,message",
    [
        (lambda d: d.update(droplet={"id": 1, "networks": {}}), "already exists"),
        (lambda d: d.update(volume={"id": "v", "name": "site-staging-data", "droplet_ids": [99]}), "attached to droplet 99"),
        (lambda d: d.update(volume={"id": "v", "name": "site-staging-data", "droplet_ids": [],
                                    "region": {"slug": "nyc3"}}), "in nyc3"),
    ],
)  # fmt: skip
def test_refusals_change_nothing(site, do, capsys, setup, message) -> None:
    config, _ = site
    setup(do)
    assert cmd_env_host_create(config, "staging", []) == 1
    assert do["calls"] == []
    assert message in capsys.readouterr().err


def test_no_image_is_refused(site, do, capsys) -> None:
    config, info = site
    info.write_text(info.read_text().replace("  image: '123456'\n", ""))
    assert cmd_env_host_create(config, "staging", []) == 1
    assert "digitalocean.image" in capsys.readouterr().err and do["calls"] == []


def test_dry_run_creates_nothing(site, do, capsys) -> None:
    config, info = site
    before = info.read_text()
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    assert do["calls"][0][2]["dry_run"] is True
    # The finishing steps are shown (#326), against placeholders, and make no real calls.
    assert names(do["calls"]) == ["create_droplet", "firewall", "dns"]
    assert do["calls"][1][2] == "<droplet-id>" and do["calls"][2][1] == "<droplet-ip>"
    assert info.read_text() == before
    err = capsys.readouterr().err
    assert "would create volume site-staging-data (10 GiB, sgp1)" in err
    assert "would give 'staging.site.example' the SSH host key of <droplet-ip>" in err
    assert "would register <droplet-ip>'s SSH host key in known_hosts" in err
    assert "then run `host provision` on it" in err


def test_no_docker_host_is_refused_before_anything(site, do, capsys) -> None:
    """Every dk command after host create reaches the host through docker_host."""
    import re

    config, info = site
    info.write_text(re.sub(r"(?m)^docker_host:.*\n", "", info.read_text()))
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 1
    assert do["calls"] == []
    assert "docker_host: ssh://deploy@staging.site.example" in capsys.readouterr().err


def test_no_provision_stops_after_dns(site, do) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--", "--no-provision"]) == 0
    assert names(do["calls"])[-1] == "dns"


def test_no_dns_leaves_dns_and_the_known_hosts_name_alone_but_an_ip_docker_host_follows(site, do, capsys) -> None:
    """The records and a hostname's key alias are the live name's business; an IP docker_host is
    the env's own address, so its later commands (restore, db check) must reach the new host."""
    config, info = site
    info.write_text(info.read_text().replace("deploy@staging.site.example", "deploy@198.51.100.4"))
    assert cmd_env_host_create(config, "staging", ["--no-start", "--no-dns"]) == 0
    calls = do["calls"]
    assert "dns" not in names(calls) and "alias" not in names(calls)
    assert names(calls)[-1] == "provision" and calls[-1] == ("provision", IP, True)
    assert f"docker_host: ssh://deploy@{IP}/run/user/1001/podman/podman.sock" in info.read_text()
    err = capsys.readouterr().err
    assert "--no-dns" in err and "host --sync-dns" in err and IP in err


def test_no_dns_keeps_a_hostname_docker_host(site, do) -> None:
    config, info = site
    before = info.read_text()
    assert cmd_env_host_create(config, "staging", ["--no-start", "--no-dns"]) == 0
    assert "dns" not in names(do["calls"]) and "alias" not in names(do["calls"])
    assert info.read_text() == before


def test_no_dns_with_no_provision_stops_after_the_firewall(site, do) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--no-provision", "--no-dns"]) == 0
    assert names(do["calls"])[-1] == "firewall"


def test_dry_run_with_no_dns_says_so_and_changes_nothing(site, do, capsys) -> None:
    config, info = site
    before = info.read_text()
    assert cmd_env_host_create(config, "staging", ["--dry-run", "--no-dns"]) == 0
    assert names(do["calls"]) == ["create_droplet", "firewall"] and info.read_text() == before
    assert "--no-dns: leave the DNS records alone" in capsys.readouterr().err


def test_dry_run_without_no_dns_says_it_would_point_the_records(site, do, capsys) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    assert ("dns", "<droplet-ip>") in do["calls"]


def test_dry_run_firewall_false_shows_no_firewall(site, do, capsys) -> None:
    config, info = site
    info.write_text(info.read_text() + "  firewall: false\n")
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    assert "firewall" not in names(do["calls"])
    assert "no cloud firewall (digitalocean.firewall: false)" in capsys.readouterr().err


def test_dry_run_no_provision_stops_before_known_hosts_and_provision(site, do, capsys) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run", "--no-provision"]) == 0
    err = capsys.readouterr().err
    assert "--no-provision: stop here" in err
    assert "known_hosts" not in err and "host provision" not in err


def test_dry_run_prints_known_hosts_for_the_ip_before_the_names_alias(site, do, capsys) -> None:
    """The real run's order (ensure_known_host(ip), then alias_known_host(name))."""
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    err = capsys.readouterr().err
    assert err.index("would register <droplet-ip>'s SSH host key") < err.index("would give 'staging.site.example'")


def test_dry_run_with_no_project_fails_like_the_real_run(site, do, monkeypatch, capsys) -> None:
    """#325: the dry run is where this has to show up."""
    from catalpa_tooling.doctl_projects import MISSING_PROJECT_MESSAGE

    do["real_project_resolver"] = True  # no project is configured in the fixture
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 1
    assert MISSING_PROJECT_MESSAGE in capsys.readouterr().err


def test_docker_host_by_ip_follows_the_new_droplet(site, do) -> None:
    config, info = site
    text = info.read_text().replace("deploy@staging.site.example", "deploy@198.51.100.4")
    info.write_text(text)
    assert cmd_env_host_create(config, "staging", []) == 0
    assert f"docker_host: ssh://deploy@{IP}/run/user/1001/podman/podman.sock" in info.read_text()
    # By hostname, it stays (test above: the fixture's docker_host names staging.site.example).


def test_a_compose_env_still_gets_cloud_config(minimal_project, monkeypatch) -> None:
    env = minimal_project.deploy_envs_dir / "prod"
    env.mkdir(parents=True, exist_ok=True)
    (env / "info.yaml").write_text("name: prod\n")
    seen = []
    monkeypatch.setattr(
        "catalpa_tooling.fcos.host_create.cmd_quadlet_host_create", lambda *a, **k: seen.append(a) or 0
    )
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", lambda *a, **k: seen.append("compose") or 0)
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id_dry_run", lambda *a, **k: "proj")
    cmd_env_host_create(minimal_project, "prod", ["--dry-run"])
    assert seen == ["compose"]


def test_project_and_context_apply_to_every_step(site, do, monkeypatch) -> None:
    """As for compose (Josh's 1e6c12b): the droplet is looked for where it was made."""
    config, _ = site
    seen = []
    import catalpa_tooling.deploy_do_link as ddl

    orig = ddl.find_droplet_for_link
    monkeypatch.setattr(
        ddl, "find_droplet_for_link",
        lambda config, link, **k: seen.append((config.digitalocean.project_name, config.digitalocean.context))
        or orig(config, link, **k),
    )  # fmt: skip
    assert cmd_env_host_create(config, "staging", ["--", "--project", "Other", "--context", "work"]) == 0
    assert seen and set(seen) == {("Other", "work")}


def test_firewall_false_makes_none(site, do) -> None:
    config, info = site
    info.write_text(info.read_text() + "  firewall: false\n")  # under digitalocean: (DO is last)
    assert cmd_env_host_create(config, "staging", []) == 0
    assert "firewall" not in names(do["calls"])


# --- restoring onto a new data volume -------------------------------------------------------


@pytest.fixture
def restoring(do, monkeypatch):
    """The committed render restores prod's backups; the Backend's host side is recorded."""
    from catalpa_tooling.fcos import backend as be
    from catalpa_tooling.fcos import host as h

    real = h.load_committed

    def committed(gen_dir):
        c = real(gen_dir)
        c.manifest["restore"] = {"from": "prod", "pgbackrest": ["Secret=x"], "restic": ["Image=r"]}
        return c

    monkeypatch.setattr(h, "load_committed", committed)
    state = {"found": {"db": True, "files": True}}
    calls = do["calls"]
    monkeypatch.setattr(be.Backend, "restorable", lambda self: dict(state["found"]))
    monkeypatch.setattr(
        be.Backend, "restore_all",
        lambda self, extra, snap, **k: calls.append(("restore", k["kinds"], k["then_start"])) or 0,
    )  # fmt: skip
    monkeypatch.setattr(be.Backend, "_after_db_restore", lambda self: calls.append(("hooks",)) or 0)
    return state


def test_a_new_volume_is_restored_before_the_stack_starts(site, do, restoring) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", []) == 0
    tail = do["calls"][-4:]
    # Provisioned once (secrets pushed once), restored, then only started.
    assert tail == [("provision", IP, True), ("restore", ("db", "files"), True), ("start", IP), ("hooks",)]
    assert [c[0] for c in do["calls"]].count("provision") == 1


def test_a_repository_with_nothing_yet_is_skipped(site, do, restoring, capsys) -> None:
    config, _ = site
    restoring["found"] = {"db": True, "files": False}
    assert cmd_env_host_create(config, "staging", []) == 0
    assert ("restore", ("db",), True) in do["calls"]
    assert "No media snapshot to restore yet" in capsys.readouterr().err


@pytest.mark.parametrize("why", ["reused", "empty"])
def test_no_restore_on_a_reused_volume_or_with_empty(site, do, restoring, why) -> None:
    config, _ = site
    argv = []
    if why == "reused":
        do["volume"] = {"id": "vol-kept", "name": "site-staging-data", "size_gigabytes": 10,
                        "droplet_ids": [], "region": {"slug": "sgp1"}}  # fmt: skip
    else:
        argv = ["--empty"]
    assert cmd_env_host_create(config, "staging", argv) == 0
    assert not any(c[0] in ("restore", "hooks") for c in do["calls"])
    assert do["calls"][-1] == ("provision", IP, False)


def test_no_start_restores_but_leaves_it_stopped(site, do, restoring) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--no-start"]) == 0
    assert do["calls"][-2:] == [("provision", IP, True), ("restore", ("db", "files"), True)]


def test_dry_run_says_it_would_restore(site, do, restoring, capsys) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    assert "Then restore the database and media from prod's backups" in capsys.readouterr().err


def test_a_distribution_slug_is_refused(site, do, capsys) -> None:
    """tooling.yaml's image is usually Ubuntu's slug, for compose envs: the droplet would
    boot it and ignore the Ignition."""
    config, info = site
    info.write_text(info.read_text().replace("image: '123456'", "image: ubuntu-24-04-x64"))
    assert cmd_env_host_create(config, "staging", []) == 1
    err = capsys.readouterr().err
    assert "distribution slug" in err and do["calls"] == []


def test_host_create_says_which_account_and_project(site, do, capsys) -> None:
    """#146: before anything is created, the account (doctl context) and project are named."""
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run", "--context", "acct-b", "--project", "Staging"]) == 0
    assert "DigitalOcean: doctl context 'acct-b' (--context), project Staging." in capsys.readouterr().err


def test_a_missing_doctl_login_is_a_message_not_a_traceback(site, do, monkeypatch, capsys) -> None:
    """#146: the real run of a rendered host reports a doctl login failure and exits non-zero."""
    from catalpa_tooling.doctl_binary import DoctlCommandError, explain_doctl_failure

    def no_login(*a, **k):
        raise DoctlCommandError(explain_doctl_failure("access token is required", context="acct-b"), returncode=1)

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", no_login)
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--context", "acct-b"]) == 1
    err = capsys.readouterr().err
    assert "doctl auth init --context acct-b" in err and "Traceback" not in err
    assert do["calls"] == []


def test_dry_run_without_a_doctl_login_still_prints_the_plan(site, do, monkeypatch, capsys) -> None:
    """#355: the existing-droplet lookup fails without a login; the plan says so and goes on."""
    from catalpa_tooling.doctl_binary import DoctlCommandError

    def no_login(*a, **k):
        raise DoctlCommandError("Error: access token is required", returncode=1)

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", no_login)
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--dry-run"]) == 0
    err = capsys.readouterr().err
    assert "could not look up whether droplet 'site-staging' already exists" in err
    assert "create_droplet" in names(do["calls"])
