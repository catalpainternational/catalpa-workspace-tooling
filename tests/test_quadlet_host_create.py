"""Tooling 2.0 M6: ``dk <env> host create`` for a rendered host, and ``storage.data_volume``
shared by both runtimes. doctl, the render check, Butane and provisioning are faked."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from catalpa_tooling.config import load_project_config
from catalpa_tooling.deploy_do_link import cmd_env_host_create
from catalpa_tooling.fcos.render import generated_dir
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
    state = {"droplet": None, "created": False, "volume": None, "calls": [], "lookups": []}
    calls = state["calls"]

    monkeypatch.setattr("catalpa_tooling.fcos.render.render_env", lambda config, env: object())
    monkeypatch.setattr("catalpa_tooling.fcos.cli._check", lambda *a, **k: 0)
    # No real sops: every secret the render names has a value, unless a test changes state["creds"].
    manifest = json.loads((FIXTURES / "site" / "expected" / "manifest.json").read_text())
    state["creds"] = {k: "x" for k in (manifest.get("secrets") or {}).values()}
    monkeypatch.setattr("catalpa_tooling.fcos.cli._credentials", lambda config, env: dict(state["creds"]))
    monkeypatch.setattr("catalpa_tooling.fcos.host.compile_ignition", lambda gen_dir: b'{"ignition":{}}')
    monkeypatch.setattr(
        "catalpa_tooling.doctl_binary.ensure_doctl_available", lambda: state["lookups"].append("doctl") or None
    )
    monkeypatch.setattr(
        "catalpa_tooling.doctl_projects.resolve_project_id",
        lambda *a, **k: state["lookups"].append("project") or "proj",
    )
    from catalpa_tooling import doctl_projects

    real_dry_run_resolver = doctl_projects.resolve_project_id_dry_run
    state["real_project_resolver"] = False  # a test sets it to use the real dry-run resolver

    def dry_run_project(*a, **k):
        state["lookups"].append("project")
        return real_dry_run_resolver(*a, **k) if state["real_project_resolver"] else "proj"

    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id_dry_run", dry_run_project)

    def find_droplet(config, link, **k):
        state["lookups"].append("droplet")
        if state["created"]:
            return {"id": 7, "name": link.droplet_name, "networks": {"v4": [{"type": "public", "ip_address": IP}]}}
        return state["droplet"]

    monkeypatch.setattr("catalpa_tooling.deploy_do_link.find_droplet_for_link", find_droplet)
    monkeypatch.setattr("catalpa_tooling.deploy_do_link._orphan_droplet_message", lambda *a, **k: None)
    monkeypatch.setattr(
        "catalpa_tooling.doctl_block_storage.find_volume_by_name",
        lambda name, **k: state["lookups"].append("volume")
        or (state["volume"] if state["volume"] and state["volume"]["name"] == name else None),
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


def _first_secret_key() -> str:
    manifest = json.loads((FIXTURES / "site" / "expected" / "manifest.json").read_text())
    return next(iter(manifest["secrets"].values()))


FIX_TEXT = "Podman can't hold an empty secret"


def test_an_empty_credential_is_refused_before_anything_is_created(site, do, capsys) -> None:
    config, _ = site
    do["creds"][_first_secret_key()] = ""
    assert cmd_env_host_create(config, "staging", []) == 1
    assert do["calls"] == []  # no volume, droplet, firewall, DNS or provision
    assert do["lookups"] == []  # and no doctl lookup at all
    err = capsys.readouterr().err
    assert "host create:" in err and "not creating a host that `host provision` would then refuse" in err
    assert FIX_TEXT in err and "x-dk-optional" in err


def test_a_missing_credential_is_refused_the_same_way(site, do, capsys) -> None:
    config, _ = site
    del do["creds"][_first_secret_key()]
    assert cmd_env_host_create(config, "staging", []) == 1
    assert do["calls"] == [] and do["lookups"] == []
    assert "has no " in capsys.readouterr().err


def test_the_refusal_is_the_text_provision_prints(site, do, capsys) -> None:
    """Same function, so the two cannot drift: provision's problem text is inside create's."""
    from catalpa_tooling.fcos import host as h

    config, _ = site
    do["creds"][_first_secret_key()] = ""
    _v, problems = h.secret_values(h.load_committed(generated_dir(config, "staging")), do["creds"], None)
    assert problems
    assert cmd_env_host_create(config, "staging", []) == 1
    err = capsys.readouterr().err
    for problem in problems:
        assert problem in err


def test_the_same_env_with_a_value_proceeds(site, do) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", []) == 0
    assert "create_droplet" in names(do["calls"])


def test_no_provision_warns_but_does_not_refuse(site, do, capsys) -> None:
    config, _ = site
    do["creds"][_first_secret_key()] = ""
    assert cmd_env_host_create(config, "staging", ["--", "--no-provision"]) == 0
    assert names(do["calls"])[-1] == "dns"
    err = capsys.readouterr().err
    assert FIX_TEXT in err and "--no-provision: continuing" in err


def test_dry_run_warns_and_still_exits_zero(site, do, capsys) -> None:
    config, _ = site
    do["creds"][_first_secret_key()] = ""
    assert cmd_env_host_create(config, "staging", ["--", "--dry-run"]) == 0
    err = capsys.readouterr().err
    assert FIX_TEXT in err and "--dry-run: continuing" in err


@pytest.fixture
def unreadable(do, monkeypatch):
    from catalpa_tooling.sops_credentials import SopsNotFoundError

    def boom(config, env):
        raise SopsNotFoundError(SENTINEL)

    monkeypatch.setattr("catalpa_tooling.fcos.cli._credentials", boom)


def test_unreadable_credentials_refuse_a_real_run_before_anything(site, do, unreadable, capsys) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", []) == 1
    assert do["calls"] == [] and do["lookups"] == []
    assert "sops is not installed" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--no-provision", "--dry-run"])
def test_unreadable_credentials_only_note_with_no_provision_or_dry_run(site, do, unreadable, flag, capsys) -> None:
    config, _ = site
    assert cmd_env_host_create(config, "staging", ["--", flag]) == 0
    assert "sops is not installed" in capsys.readouterr().err


@pytest.fixture
def dk_made(do, monkeypatch):
    """The committed render has the backups' own keys (dk makes them after `host provision`)."""
    from catalpa_tooling.fcos import host as h

    real = h.load_committed

    def committed(gen_dir):
        c = real(gen_dir)
        c.manifest["secrets"]["pgbr_s3_write_key"] = "PGBR_S3_WRITE_KEY"
        c.manifest["composed_secrets"] = {
            "restic_aws": {"format": "aws-credentials", "from": {"access_key_id": "RESTIC_WRITE_KEY_ID",
                                                                  "secret_access_key": "RESTIC_WRITE_SECRET"}}
        }
        return c

    monkeypatch.setattr(h, "load_committed", committed)


def test_keys_dk_makes_itself_are_a_note_not_a_refusal(site, do, dk_made, capsys) -> None:
    """The documented new-env flow: `host create`, `stanza-create` makes the keys, `provision` again."""
    config, _ = site
    assert cmd_env_host_create(config, "staging", []) == 0
    assert "create_droplet" in names(do["calls"]) and "provision" in names(do["calls"])
    err = capsys.readouterr().err
    assert "pgbr_s3_write_key" in err and "dk makes those itself" in err


def test_an_empty_dk_made_key_is_the_same_as_a_missing_one(site, do, dk_made) -> None:
    config, _ = site
    do["creds"]["PGBR_S3_WRITE_KEY"] = ""
    assert cmd_env_host_create(config, "staging", []) == 0


def test_another_empty_key_is_still_refused_beside_dk_made_ones(site, do, dk_made, capsys) -> None:
    config, _ = site
    do["creds"][_first_secret_key()] = ""
    assert cmd_env_host_create(config, "staging", []) == 1
    assert do["calls"] == [] and do["lookups"] == []
    err = capsys.readouterr().err
    assert FIX_TEXT in err and "not creating a host that `host provision` would then refuse" in err


SENTINEL = "SENTINEL-do-not-print-7f3a"


@pytest.mark.parametrize(
    "case",
    ["refusal", "dk-made note", "--no-provision", "--dry-run"],
)
def test_no_credential_value_reaches_the_output(site, do, dk_made, capsys, case) -> None:
    """Every credential holds a sentinel (a composed secret's inputs too); it is printed nowhere."""
    config, _ = site
    for key in list(do["creds"]):
        do["creds"][key] = SENTINEL
    do["creds"]["RESTIC_WRITE_KEY_ID"] = SENTINEL + "\nsecond line"  # composed: a line break is refused
    do["creds"]["PGBR_S3_WRITE_KEY"] = SENTINEL
    argv = {"refusal": [], "dk-made note": [], "--no-provision": ["--", "--no-provision"], "--dry-run": ["--", "--dry-run"]}[case]
    if case == "dk-made note":
        del do["creds"]["PGBR_S3_WRITE_KEY"]
        do["creds"]["RESTIC_WRITE_KEY_ID"] = SENTINEL
        do["creds"].pop("RESTIC_WRITE_SECRET", None)
    elif case == "refusal":
        do["creds"][_first_secret_key()] = ""
    cmd_env_host_create(config, "staging", argv)
    out = capsys.readouterr()
    assert SENTINEL not in out.out + out.err
    assert (out.out + out.err).strip(), "the case printed something"


def test_a_composed_secret_is_judged_as_provision_judges_it(site, do, dk_made) -> None:
    """A line break in a composed secret's input is refused by provision; the placeholder keeps that."""
    from catalpa_tooling.fcos import host as h

    config, _ = site
    for key in ("RESTIC_WRITE_KEY_ID", "RESTIC_WRITE_SECRET", "PGBR_S3_WRITE_KEY"):
        do["creds"][key] = "good"
    c = h.load_committed(generated_dir(config, "staging"))
    c.manifest["composed_secrets"] = {
        "restic_aws": {"format": "aws-credentials", "from": {"access_key_id": "OTHER_ID", "secret_access_key": "OTHER_SECRET"}}
    }
    from catalpa_tooling.fcos.host_create import _redacted

    for bad in ("a\nb", "  ", '"quoted"', ""):
        creds = {"OTHER_ID": bad, "OTHER_SECRET": "ok"}
        real = h.secret_values(c, creds, ["restic_aws"])[1]
        assert bool(real) == bool(h.secret_values(c, _redacted(creds), ["restic_aws"])[1]) and real


@pytest.mark.parametrize("argv", [[], ["--", "--no-provision"], ["--", "--dry-run"]])
@pytest.mark.parametrize("kind", ["not-found", "command"])
def test_sops_error_text_never_reaches_the_output(site, do, monkeypatch, capsys, argv, kind) -> None:
    """A failed decrypt's message (sops's stderr, or its stdout when stderr is empty) is not printed."""
    from catalpa_tooling.sops_credentials import SopsCommandError, SopsNotFoundError

    def boom(config, env):
        if kind == "not-found":
            raise SopsNotFoundError(SENTINEL)
        raise SopsCommandError(SENTINEL, returncode=128)

    monkeypatch.setattr("catalpa_tooling.fcos.cli._credentials", boom)
    cmd_env_host_create(site[0], "staging", argv)
    out = capsys.readouterr()
    assert SENTINEL not in out.out + out.err
    assert "sops" in out.err
    if kind == "command":
        assert "exit 128" in out.err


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


# --- #358: the docker_host IP is replaced whatever trails it, and the message says what happened ---

_PLACEHOLDER = "ssh://deploy@203.0.113.5/run/user/1001/podman/podman.sock"


@pytest.mark.parametrize(
    "line",
    [
        f"docker_host: {_PLACEHOLDER}",
        f"docker_host: {_PLACEHOLDER}  # placeholder until host create",
        f"docker_host: {_PLACEHOLDER}   ",
        f'docker_host: "{_PLACEHOLDER}"  # quoted',
        f"docker_host: '{_PLACEHOLDER}'",
        "docker_host: ssh://deploy@203.0.113.5:2222/run/x.sock",
    ],
)
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_docker_host_ip_replaced_keeping_everything_else(tmp_path, line, eol) -> None:
    from catalpa_tooling.fcos.host_create import _docker_host_ip_replaced

    path = tmp_path / "info.yaml"
    before = f"a: 1{eol}{line}{eol}b: 2{eol}"
    path.write_bytes(before.encode())
    assert _docker_host_ip_replaced(path, "143.198.216.225", dry_run=False) == "replaced"
    assert path.read_bytes().decode() == before.replace("203.0.113.5", "143.198.216.225")


def test_docker_host_hostname_and_same_ip_and_dry_run_leave_the_file(tmp_path) -> None:
    from catalpa_tooling.fcos.host_create import _docker_host_ip_replaced

    path = tmp_path / "info.yaml"
    for text, want in [
        ("docker_host: ssh://deploy@h.example.org/run/x.sock\n", "hostname"),
        ("docker_host: ssh://deploy@143.198.216.225/run/x.sock\n", "unchanged"),
        (f"docker_host: {_PLACEHOLDER}\n", "would-replace"),
    ]:
        path.write_text(text)
        assert _docker_host_ip_replaced(path, "143.198.216.225", dry_run=True) == want
        assert path.read_text() == text


def test_docker_host_ip_in_an_unsupported_form_is_reported_not_skipped(tmp_path, capsys) -> None:
    from catalpa_tooling.fcos.host_create import _docker_host_ip_replaced

    path = tmp_path / "info.yaml"
    text = "docker_host: ssh://203.0.113.5/run/x.sock\n"
    path.write_text(text)
    assert _docker_host_ip_replaced(path, "143.198.216.225", dry_run=False) == "unsupported"
    assert path.read_text() == text
    assert "143.198.216.225" in capsys.readouterr().err


def test_no_dns_message_follows_the_ip_when_it_was_replaced_even_with_a_comment(site, do, capsys) -> None:
    config, info = site
    info.write_text(
        info.read_text().replace("deploy@staging.site.example", "deploy@198.51.100.4") .replace(
            "podman.sock", "podman.sock  # placeholder"
        )
    )
    assert cmd_env_host_create(config, "staging", ["--no-start", "--no-dns"]) == 0
    assert f"deploy@{IP}/run/user/1001/podman/podman.sock  # placeholder" in info.read_text()
    err = capsys.readouterr().err
    assert f"docker_host names {IP}" in err and "NOT changed" not in err


def test_no_dns_message_does_not_claim_a_follow_for_a_hostname_or_an_unedited_ip(site, do, capsys) -> None:
    config, info = site
    assert cmd_env_host_create(config, "staging", ["--no-start", "--no-dns"]) == 0
    err = capsys.readouterr().err
    assert "docker_host stays as it is" in err and "follows" not in err


def test_no_dns_says_an_unedited_ip_docker_host_was_not_changed(site, do, capsys) -> None:
    config, info = site
    info.write_text(info.read_text().replace("ssh://deploy@staging.site.example", "ssh://198.51.100.4"))
    before = info.read_text()
    assert cmd_env_host_create(config, "staging", ["--no-start", "--no-dns"]) == 0
    err = capsys.readouterr().err
    assert info.read_text() == before and "follows" not in err
    assert "NOT changed" in err and IP in err


def test_missing_docker_host_under_no_dns_suggests_the_ip_not_the_unresolved_name(site, do, capsys) -> None:
    import re

    config, info = site
    info.write_text(re.sub(r"(?m)^docker_host:.*\n", "", info.read_text()))
    assert cmd_env_host_create(config, "staging", ["--dry-run", "--no-dns"]) == 1
    err = capsys.readouterr().err
    assert "docker_host: ssh://deploy@<droplet-ip>" in err


@pytest.mark.parametrize(
    "text",
    [
        "docker_host: ssh://deploy@203.0.113.5/run/x.sock\ndocker_host: ssh://deploy@203.0.113.6/run/x.sock\n",
        "docker_host: ssh://deploy@203.0.113.5/run/x.sock\n---\nother: 1\n",
        "---\na: 1\n---\ndocker_host: ssh://deploy@203.0.113.5/run/x.sock\n",
        "# staging\n---\na: 1\n---\ndocker_host: ssh://deploy@203.0.113.5/run/x.sock\n",
    ],
)
def test_docker_host_ambiguous_files_are_left_alone_and_reported(tmp_path, capsys, text) -> None:
    from catalpa_tooling.fcos.host_create import _docker_host_ip_replaced

    path = tmp_path / "info.yaml"
    path.write_text(text)
    assert _docker_host_ip_replaced(path, "143.198.216.225", dry_run=False) == "unsupported"
    assert path.read_text() == text
    assert "yourself" in capsys.readouterr().err


def test_no_dns_says_not_changed_for_a_duplicate_docker_host(site, do, capsys) -> None:
    config, info = site
    info.write_text(
        info.read_text().replace("deploy@staging.site.example", "deploy@198.51.100.4")
        + "docker_host: ssh://deploy@198.51.100.9/run/user/1001/podman/podman.sock\n"
    )
    before = info.read_text()
    assert cmd_env_host_create(config, "staging", ["--no-start", "--no-dns"]) == 0
    err = capsys.readouterr().err
    assert info.read_text() == before and "NOT changed" in err and f"docker_host names {IP}" not in err


@pytest.mark.parametrize("head", ["---\n", "# the staging env\n---\n", "# c\n\n---\n"])
def test_docker_host_in_a_single_document_with_a_start_marker_is_replaced(tmp_path, head) -> None:
    from catalpa_tooling.fcos.host_create import _docker_host_ip_replaced

    path = tmp_path / "info.yaml"
    text = f"{head}name: x\ndocker_host: ssh://deploy@203.0.113.5/run/x.sock\n"
    path.write_text(text)
    assert _docker_host_ip_replaced(path, "143.198.216.225", dry_run=False) == "replaced"
    assert path.read_text() == text.replace("203.0.113.5", "143.198.216.225")


@pytest.mark.parametrize("argv", [[], ["--", "--no-provision"]])
def test_malformed_decrypted_yaml_prints_no_value_in_host_create(site, do, monkeypatch, capsys, argv) -> None:
    """The parser's message quotes the decrypted line; the preflight prints fixed text instead."""
    from catalpa_tooling.project_credentials import credentials_for_env

    sentinel = "s3cr3t-sops-output"
    config, _ = site
    (config.deploy_envs_dir / "staging" / "credentials.yaml").write_text("encrypted: placeholder\n")

    class Out:
        returncode, stderr, stdout = 0, "", f"key: [{sentinel}\n"

    from tests.test_check_credentials import REAL_DECRYPT, REAL_DECRYPT_CREDENTIALS

    monkeypatch.setattr("catalpa_tooling.sops_credentials.decrypt_sops_yaml", REAL_DECRYPT)
    monkeypatch.setattr("catalpa_tooling.sops_credentials.decrypt_credentials_yaml", REAL_DECRYPT_CREDENTIALS)
    monkeypatch.setattr("catalpa_tooling.sops_credentials.ensure_sops_available", lambda: None)
    monkeypatch.setattr("catalpa_tooling.sops_credentials.run_cmd", lambda *a, **k: Out())
    monkeypatch.setattr("catalpa_tooling.sops_credentials.shutil.which", lambda name: "/usr/bin/sops")
    monkeypatch.setattr("catalpa_tooling.fcos.cli._credentials", credentials_for_env)
    cmd_env_host_create(config, "staging", argv)
    out, err = capsys.readouterr()
    assert sentinel not in out + err
    assert "credentials.yaml decrypted but is not valid YAML" in err
