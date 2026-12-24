"""A server shared by several envs: ``docker/hosts/<host>/host.yaml`` and ``dk host <dir> render``.

Every account comes from the server's first boot; each has a slot that fixes its uid,
subordinate IDs and loopback ports (docs/MULTI_ENV_HOST.md).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from catalpa_tooling.fcos.settings import SUBUID_COUNT, SUBUID_START
from catalpa_tooling.fcos.shared_host import (
    EDGE_SLOT,
    HostConfigError,
    load_host,
    render_host,
)

ADMIN = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAdminAdminAdminAdminAdminAdminAdminAdmin admin"
DK = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDkDkDkDkDkDkDkDkDkDkDkDkDkDkDkDkDkDkDkDk dk"


def _host(tmp_path: Path, **overrides) -> Path:
    doc = {
        "hostname": "shared-1",
        "timezone": "Asia/Dili",
        "admin_keys": [ADMIN],
        "ssh_authorized_keys": [DK],
        "accounts": [
            {"name": "deploy", "slot": 1, "project": "nextgen", "env": "staging",
             "names": ["nextgen.example.test"]},
            {"name": "partisipa", "slot": 2, "project": "partisipa", "env": "staging",
             "names": ["partisipa.example.test", "metabase.partisipa.example.test"]},
            {"name": "training", "slot": 3, "project": "partisipa", "env": "training"},
            {"name": "qa", "slot": 4, "project": "nextgen", "env": "qa", "role": "env"},
        ],
    }  # fmt: skip
    doc.update(overrides)
    d = tmp_path / "shared-1"
    d.mkdir(exist_ok=True)
    (d / "host.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return d


def test_slot_fixes_uid_subuid_and_ports(tmp_path):
    host = load_host(_host(tmp_path))
    training = host.account("training")
    assert training.uid == 1003
    assert training.subuid_start == SUBUID_START + 2 * SUBUID_COUNT
    assert training.port() == 20030 and training.port(4) == 20034
    assert host.edge.uid == 1000 + EDGE_SLOT


def test_accounts_of_an_env(tmp_path):
    host = load_host(_host(tmp_path))
    assert host.accounts_of("partisipa", "staging") == {"env": host.account("partisipa")}
    assert host.accounts_of("partisipa", "training") == {"env": host.account("training")}
    assert host.accounts_of("nextgen", "staging")["env"].name == "deploy"
    assert host.accounts_of("nextgen", "production") == {}


@pytest.mark.parametrize(
    ("accounts", "message"),
    [
        ([{"name": "a", "slot": 1, "project": "p", "env": "e"},
          {"name": "b", "slot": 1, "project": "p", "env": "f"}], "slot 1"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e"},
          {"name": "a", "slot": 2, "project": "p", "env": "f"}], "twice"),
        ([{"name": "core", "slot": 1, "project": "p", "env": "e"}], "core"),
        ([{"name": "edge", "slot": 1, "project": "p", "env": "e"}], "edge"),
        ([{"name": "a", "slot": EDGE_SLOT, "project": "p", "env": "e"}], "slot"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e", "role": "site"}], "role must be"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e", "role": "blue"}], "role must be"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e"},
          {"name": "b", "slot": 2, "project": "p", "env": "e"}], "one account"),
        ([{"name": "a", "slot": 5, "project": "p", "env": "e"}], "retired"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e", "names": ["x.test"]},
          {"name": "b", "slot": 2, "project": "p", "env": "f", "names": ["x.test"]}], "x.test"),
        # names Fedora CoreOS already has, read from the image
        ([{"name": "sshd", "slot": 1, "project": "p", "env": "e"}], "already a Fedora CoreOS"),
        ([{"name": "nobody", "slot": 1, "project": "p", "env": "e"}], "already a Fedora CoreOS"),
        ([{"name": "chrony", "slot": 1, "project": "p", "env": "e"}], "already a Fedora CoreOS"),
        ([{"name": "wheel", "slot": 1, "project": "p", "env": "e"}], "already a Fedora CoreOS"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e", "names": ["*"]}], "wildcards"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e", "names": ["*.x.test"]}], "wildcards"),
        ([{"name": "a", "slot": 1, "project": "p", "env": "e", "names": ["a.*.x.test"]}], "wildcards"),
    ],
)  # fmt: skip
def test_invalid_hosts_are_refused(tmp_path, accounts, message):
    d = _host(tmp_path, accounts=accounts, retired_slots=[5])
    with pytest.raises(HostConfigError, match=message):
        load_host(d)


def test_render_makes_every_account_at_first_boot(tmp_path):
    files = render_host(load_host(_host(tmp_path)))
    bu = yaml.safe_load(files["host.bu"])
    users = {u["name"]: u.get("uid") for u in bu["passwd"]["users"]}
    assert users == {"core": None, "deploy": 1001, "partisipa": 1002, "training": 1003, "qa": 1004,
                     "edge": 1000 + EDGE_SLOT}  # fmt: skip
    by_path = {f["path"]: f for f in bu["storage"]["files"]}
    subuid = by_path["/etc/subuid"]["contents"]["inline"]
    assert f"training:{SUBUID_START + 2 * SUBUID_COUNT}:{SUBUID_COUNT}" in subuid
    assert "AllowUsers core deploy partisipa training qa\n" in by_path["/etc/ssh/sshd_config.d/10-hardening.conf"]["contents"]["inline"]
    for name in ("deploy", "partisipa", "training", "qa", "edge"):
        assert f"/var/lib/systemd/linger/{name}" in by_path
    assert DK in by_path["/etc/dk/ssh/training.keys"]["contents"]["inline"]
    assert ADMIN in by_path["/var/home/core/.ssh/authorized_keys.d/dk"]["contents"]["inline"]
    assert (
        by_path["/var/home/qa/.config/environment.d/10-registry-auth.conf"]["contents"]["inline"]
        == "REGISTRY_AUTH_FILE=/var/home/qa/.config/containers/auth.json\n"
    )


def test_quadlet_folders_are_readable_only_by_their_account(tmp_path):
    bu = yaml.safe_load(render_host(load_host(_host(tmp_path)))["host.bu"])
    dirs = {d["path"]: d for d in bu["storage"]["directories"]}
    d = dirs["/etc/containers/systemd/users/1003"]
    assert d["mode"] == 0o750 and d["group"] == {"name": "training"} and "user" not in d


def test_each_accounts_data_folder_is_closed_to_the_others(tmp_path):
    """Otherwise another account could list and read an env's uploaded media."""
    host = load_host(_host(tmp_path))
    dirs = {d["path"]: d for d in yaml.safe_load(render_host(host)["host.bu"])["storage"]["directories"]}
    for a in host.accounts:
        d = dirs[host.data_dir(a)]
        assert (d["mode"], d.get("user"), d.get("group")) == (0o700, {"name": a.name}, {"name": a.name})


def test_edge_routes_each_name_to_its_account(tmp_path):
    files = render_host(load_host(_host(tmp_path)))
    caddy = json.loads(files["edge/caddy.json"])
    routes = {
        tuple(r["match"][0]["host"]): r["handle"][0]["upstreams"][0]["dial"]
        for srv in caddy["apps"]["http"]["servers"].values()
        for r in srv.get("routes", [])
        if r.get("match")
    }
    assert routes == {
        ("nextgen.example.test",): "127.0.0.1:20010",
        ("partisipa.example.test", "metabase.partisipa.example.test"): "127.0.0.1:20020",
    }


def test_edge_answers_404_for_a_name_no_account_serves(tmp_path):
    """Caddy answers an unmatched host with an empty 200 (measured with
    Caddy 2.11.4 on this config: 200 before this route, 404 after)."""
    caddy = json.loads(render_host(load_host(_host(tmp_path)))["edge/caddy.json"])
    last = caddy["apps"]["http"]["servers"]["edge"]["routes"][-1]
    assert last == {"handle": [{"handler": "static_response", "status_code": 404}]}


def test_firewall_keeps_other_envs_off_an_accounts_ports(tmp_path):
    nft = render_host(load_host(_host(tmp_path)))["firewall/loopback.nft"]
    edge = 1000 + EDGE_SLOT
    # Every loopback address: a service bound to 0.0.0.0 also answers on
    # 127.0.0.2, and one bound to [::] on ::1.
    for daddr in ("ip daddr 127.0.0.0/8", "ip6 daddr ::1"):
        rule = f'oif "lo" {daddr} tcp dport {{}} meta skuid != {{{{ {{}} }}}} counter reject with tcp reset'
        assert rule.format("20010-20019", f"1001, {edge}") in nft
        # partisipa's staging and training: one project, still not each other's
        assert rule.format("20020-20029", f"1002, {edge}") in nft
        assert rule.format("20030-20039", f"1003, {edge}") in nft
    assert "127.0.0.1 " not in nft


def test_firewall_keeps_a_projects_staging_off_its_prod(tmp_path):
    accounts = [
        {"name": "deploy", "slot": 1, "project": "nextgen", "env": "staging"},
        {"name": "prod", "slot": 2, "project": "nextgen", "env": "prod"},
    ]
    nft = render_host(load_host(_host(tmp_path, accounts=accounts)))["firewall/loopback.nft"]
    edge = 1000 + EDGE_SLOT
    assert f"tcp dport 20020-20029 meta skuid != {{ 1002, {edge} }}" in nft


def test_render_is_stable_and_names_its_source(tmp_path):
    host = load_host(_host(tmp_path))
    assert render_host(host) == render_host(host)
    manifest = json.loads(render_host(host)["manifest.json"])
    assert manifest["accounts"]["qa"] == {
        "slot": 4, "uid": 1004, "subuid_start": SUBUID_START + 3 * SUBUID_COUNT,
        "ports": [20040, 20049], "project": "nextgen", "env": "qa", "role": "env",
    }  # fmt: skip


def test_insecure_registries_only_when_listed(tmp_path):
    bu = render_host(load_host(_host(tmp_path)))["host.bu"]
    assert "registries.conf.d" not in bu
    bu = yaml.safe_load(render_host(load_host(_host(tmp_path, insecure_registries=["10.0.2.2:15000"])))["host.bu"])
    by_path = {f["path"]: f for f in bu["storage"]["files"]}
    conf = by_path["/etc/containers/registries.conf.d/50-dk-insecure.conf"]["contents"]["inline"]
    assert 'location = "10.0.2.2:15000"' in conf and "insecure = true" in conf


# --- an env on a shared server ----------------------------------------------------------------

import shutil

from catalpa_tooling.config import load_project_config
from catalpa_tooling.fcos.render import RenderError, render_env
from tests.test_fcos_render import FIXTURES, _fake_adapter, needs_compose

HOST_OWNED = ("hostname", "admin_keys", "ssh_authorized_keys")


def _site_on_shared_host(
    tmp_path: Path, *, keep: tuple[str, ...] = (), accounts=None, host: dict | None = None, info_overrides: dict | None = None
) -> Path:
    """The ``site`` fixture's staging env, moved onto a shared server as account ``web``."""
    root = tmp_path / "site"
    shutil.copytree(FIXTURES / "site", root, ignore=shutil.ignore_patterns("expected"))
    accounts = accounts or [
        {"name": "other", "slot": 1, "project": "nextgen", "env": "staging"},
        {"name": "web", "slot": 6, "project": "site", "env": "staging", "names": ["staging.site.example"]},
    ]
    _host(tmp_path / "hosts", accounts=accounts, **(host or {})) if (tmp_path / "hosts").mkdir() is None else None
    info_path = root / "docker" / "envs" / "staging" / "info.yaml"
    info = yaml.safe_load(info_path.read_text())
    for key in HOST_OWNED:
        if key not in keep:
            info["fcos"].pop(key, None)
    info["host"] = "../hosts/shared-1"
    info["docker_host"] = "ssh://web@shared-1.example/run/user/1006/podman/podman.sock"
    info.update(info_overrides or {})
    info_path.write_text(yaml.safe_dump(info))
    return root


@needs_compose
def test_env_on_a_shared_host_takes_its_account_from_the_slot(tmp_path):
    render = render_env(load_project_config(_site_on_shared_host(tmp_path)), "staging", adapter=_fake_adapter())
    manifest = json.loads(render.files["manifest.json"])
    assert (manifest["user"], manifest["uid"], manifest["host"]) == ("web", 1006, "shared-1")
    assert manifest["subuid"]["start"] == SUBUID_START + 5 * SUBUID_COUNT
    assert manifest["config_dir"].endswith("/staging")
    for spec in manifest["bind_volumes"].values():
        assert spec["path"].startswith("/var/mnt/data/web/")
        if "owner_uid" in spec:
            assert spec["owner_uid"] >= SUBUID_START + 5 * SUBUID_COUNT
    # The server owns host.bu, core's keys and the account's keys.
    assert "host.bu" not in render.files
    dests = {e["dest"] for e in manifest["install"]}
    assert not any("authorized_keys" in d for d in dests)
    # Behind the shared edge: plain HTTP on the account's port, the edge's address trusted.
    socket = next(t for p, t in render.files.items() if p.endswith(".socket"))
    assert "ListenStream=127.0.0.1:20060" in socket and ":443" not in socket
    caddy = json.loads(render.files["caddy/caddy.json"])
    (srv,) = caddy["apps"]["http"]["servers"].values()
    assert srv["listen"] == ["fd/3"] and srv["trusted_proxies"]["ranges"] == ["127.0.0.1/32", "::1/128"]
    assert "tls" not in caddy["apps"]
    assert manifest["links"] == {
        f"/var/home/web/.config/systemd/user/sockets.target.wants/{manifest['proxy']}.socket": f"../{manifest['proxy']}.socket"
    }


@needs_compose
@pytest.mark.parametrize("key", HOST_OWNED)
def test_env_on_a_shared_host_refuses_what_the_host_owns(tmp_path, key):
    root = _site_on_shared_host(tmp_path, keep=(key,))
    with pytest.raises(RenderError, match=f"fcos.{key}"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_env_without_an_account_on_the_host_is_refused(tmp_path):
    root = _site_on_shared_host(tmp_path, accounts=[{"name": "other", "slot": 1, "project": "nextgen", "env": "staging"}])
    with pytest.raises(RenderError, match="no account for site staging"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


def test_a_certificate_authority_line_is_kept_through_a_rebuild(tmp_path):
    ca = 'cert-authority,principals="ops" ' + DK.replace(" dk", " ops-ca")
    bu = yaml.safe_load(render_host(load_host(_host(tmp_path, admin_keys=[ADMIN, ca])))["host.bu"])
    by_path = {f["path"]: f for f in bu["storage"]["files"]}
    assert ca in by_path["/var/home/core/.ssh/authorized_keys.d/dk"]["contents"]["inline"]
    with pytest.raises(HostConfigError, match="public keys"):
        load_host(_host(tmp_path, admin_keys=["command=\"x\" " + DK]))


def test_the_edge_has_no_admin_api_on_the_hosts_loopback(tmp_path):
    caddy = json.loads(render_host(load_host(_host(tmp_path)))["edge/caddy.json"])
    assert caddy["admin"] == {"disabled": True}


class _Host:
    """``Host.ssh`` that answers ``id -u`` and ``cat /etc/hostname`` as told."""

    address = "shared-1.example"

    def __init__(self, exists: bool, uid: int = 1005, hostname: str = "shared-1"):
        self.exists, self.uid, self.hostname, self.calls = exists, uid, hostname, []

    def ssh(self, login, command, *, input=None, check=True):  # noqa: ARG002
        self.calls.append((login, command))
        if not self.exists:
            return subprocess.CompletedProcess([], 1, b"", b"id: 'training': no such user")
        # Answer only the command dk sends, so dropping either half of it fails a test.
        assert re.fullmatch(r"id -u [a-z_][a-z0-9_-]* && cat /etc/hostname", command), command
        return subprocess.CompletedProcess([], 0, f"{self.uid}\n{self.hostname}\n".encode(), b"")


def test_dk_refuses_an_env_whose_account_the_server_lacks():
    from catalpa_tooling.fcos.host import Committed, HostError, check_account

    shared = Committed(manifest={"user": "training", "uid": 1005, "host": "shared-1", "hostname": "shared-1"}, files={})
    with pytest.raises(HostError, match="first boot"):
        check_account(_Host(exists=False), shared)
    check_account(_Host(exists=True), shared)
    with pytest.raises(HostError, match="is docker_host the right server"):
        check_account(_Host(exists=True, uid=1007), shared)
    own = _Host(exists=False)
    check_account(own, Committed(manifest={"user": "deploy", "uid": 1001}, files={}))
    assert own.calls == []  # a server of its own: nothing to check


def test_a_refused_admin_login_is_not_reported_as_a_missing_account():
    """An operator with only the account's login was told to build a new server."""
    from catalpa_tooling.fcos.host import Committed, HostError, check_account

    class Refused(_Host):
        def ssh(self, login, command, *, input=None, check=True):  # noqa: ARG002
            return subprocess.CompletedProcess([], 255, b"", b"core@shared-1.example: Permission denied (publickey).")

    shared = Committed(manifest={"user": "training", "uid": 1005, "host": "shared-1", "hostname": "shared-1"}, files={})
    with pytest.raises(HostError, match="core's login.*Permission denied") as refused:
        check_account(Refused(exists=True), shared)
    assert "first boot" not in str(refused.value)


def test_dk_refuses_a_production_server_whose_account_has_the_same_uid():
    """Slot 1 is deploy/1001, as on a dedicated server, so a docker_host
    copied from production passed the uid check and staging's units went into production's."""
    from catalpa_tooling.fcos.host import Committed, HostError, check_account

    staging = Committed(manifest={"user": "deploy", "uid": 1001, "host": "shared-1", "hostname": "shared-1"}, files={})
    prod = _Host(exists=True, uid=1001, hostname="catalpa-site-prod")
    with pytest.raises(HostError, match="is catalpa-site-prod, but host.yaml of shared-1 names its server shared-1"):
        check_account(prod, staging)
    older = Committed(manifest={"user": "deploy", "uid": 1001, "host": "shared-1"}, files={})
    with pytest.raises(HostError, match="names no server hostname"):
        check_account(_Host(exists=True, uid=1001, hostname="shared-1"), older)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"timezone": "Asia/Dili\n    - path: /etc/x"}, "timezone"),
        ({"edge": {"image": "caddy:2\nExec=sh"}}, "edge.image"),
        ({"insecure_registries": ['x"\ninsecure = true']}, "insecure_registries"),
        ({"edge": {"email": "ops@x\n    - path: /etc/y"}}, "edge.email"),
    ],
)
def test_host_yaml_values_written_into_butane_are_one_line(tmp_path, override, message):
    with pytest.raises(HostConfigError, match=message):
        load_host(_host(tmp_path, **override))


@needs_compose
def test_monitoring_is_refused_on_a_shared_host_until_it_is_built(tmp_path):
    root = _site_on_shared_host(tmp_path)
    info_path = root / "docker" / "envs" / "staging" / "info.yaml"
    info = yaml.safe_load(info_path.read_text())
    info["monitoring"] = "zabbix"
    info_path.write_text(yaml.safe_dump(info))
    with pytest.raises(RenderError, match="isn't built for a shared server"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


def test_image_references_may_have_uppercase_tags(tmp_path):
    assert load_host(_host(tmp_path, edge={"image": "docker.io/library/caddy:2.8-Alpine"})).edge_image.endswith("Alpine")


@needs_compose
def test_a_registry_host_yaml_lists_as_insecure_needs_no_login(tmp_path):
    """The server's plain test registry has no logins, so a pull from it asks for no token."""
    from catalpa_tooling.fcos import host as h

    root = _site_on_shared_host(
        tmp_path,
        host={"insecure_registries": ["192.168.122.1:5003"]},
        info_overrides={"image_registry": "192.168.122.1:5003/example"},
    )
    manifest = json.loads(render_env(load_project_config(root), "staging", adapter=_fake_adapter()).files["manifest.json"])
    assert manifest["insecure_registries"] == ["192.168.122.1:5003"]
    assert any(i.startswith("192.168.122.1:5003/") for i in manifest["images"].values())
    assert h.private_registries(h.Committed(manifest, {})) == []


@needs_compose
def test_a_registry_host_yaml_does_not_list_still_needs_a_login(tmp_path):
    from catalpa_tooling.fcos import host as h

    root = _site_on_shared_host(tmp_path, host={"insecure_registries": ["192.168.122.1:5003"]})
    manifest = json.loads(render_env(load_project_config(root), "staging", adapter=_fake_adapter()).files["manifest.json"])
    assert h.private_registries(h.Committed(manifest, {})) == ["ghcr.io"]


def test_the_firewall_loads_at_boot(tmp_path):
    bu = yaml.safe_load(render_host(load_host(_host(tmp_path)))["host.bu"])
    units = {u["name"]: u for u in bu["systemd"]["units"]}
    assert units["dk-loopback-firewall.service"]["enabled"] is True
    assert "nft -f /etc/dk/loopback.nft" in units["dk-loopback-firewall.service"]["contents"]


def test_the_committed_example_matches_a_fresh_render():
    """The guide's example server is committed render output; a change to the render must
    re-render it."""
    from catalpa_tooling.fcos.render import compare_render

    example = Path(__file__).resolve().parent.parent / "docs/examples/shared-host/shared-1"
    assert compare_render(example / "generated", render_host(load_host(example))) == []


# --- who may log in to which account ---------------------------------------------------------

OPS = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsOpsO ops"


def _with_keys(tmp_path: Path, keys_by_name: dict[str, list[str]], **overrides) -> Path:
    accounts = yaml.safe_load((_host(tmp_path) / "host.yaml").read_text())["accounts"]
    for a in accounts:
        if a["name"] in keys_by_name:
            a["ssh_authorized_keys"] = keys_by_name[a["name"]]
    return _host(tmp_path, accounts=accounts, **overrides)


def _login_files(host_dir: Path) -> dict[str, dict]:
    bu = yaml.safe_load(render_host(load_host(host_dir))["host.bu"])
    return {f["path"]: f for f in bu["storage"]["files"]}


def test_an_operator_key_listed_on_one_env_logs_in_to_that_env_only(tmp_path):
    files = _login_files(_with_keys(tmp_path, {"deploy": [OPS]}))
    assert OPS in files["/etc/dk/ssh/deploy.keys"]["contents"]["inline"]
    for other in ("partisipa", "training", "qa"):
        keys = files[f"/etc/dk/ssh/{other}.keys"]["contents"]["inline"]
        assert OPS not in keys and DK in keys


def test_login_keys_are_roots_so_an_account_cannot_add_one(tmp_path):
    files = _login_files(_host(tmp_path))
    f = files["/etc/dk/ssh/training.keys"]
    assert "user" not in f and f["mode"] == 0o644
    assert not any(p.startswith("/var/home/training/.ssh/") for p in files)
    sshd = files["/etc/ssh/sshd_config.d/10-hardening.conf"]["contents"]["inline"]
    # A Match block ends the file, and names every account but not core.
    assert sshd.endswith(
        "Match User deploy,partisipa,training,qa\n"
        "    AuthorizedKeysFile /etc/dk/ssh/%u.keys\n"
        "    AuthorizedKeysCommand none\n"
    )


def test_host_wide_keys_may_be_empty_only_if_every_account_has_its_own(tmp_path):
    with pytest.raises(HostConfigError, match="ssh_authorized_keys is empty"):
        load_host(_with_keys(tmp_path, {"deploy": [OPS]}, ssh_authorized_keys=[]))
    every = {n: [OPS] for n in ("deploy", "partisipa", "training", "qa")}
    host = load_host(_with_keys(tmp_path, every, ssh_authorized_keys=[]))
    assert host.login_keys(host.account("deploy")) == (OPS,)


# --- certificates: one principal per account ------------------------------------------------

CA = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICaCaCaCaCaCaCaCaCaCaCaCaCaCaCaCaCaCaCaCaCa user-ca"


def _with_principals(tmp_path: Path, by_name: dict[str, list[str]], **overrides) -> Path:
    accounts = yaml.safe_load((_host(tmp_path) / "host.yaml").read_text())["accounts"]
    for a in accounts:
        if a["name"] in by_name:
            a["ssh_ca_principals"] = by_name[a["name"]]
    return _host(tmp_path, accounts=accounts, **overrides)


def test_an_account_accepts_certificates_only_for_its_own_principals(tmp_path):
    files = _login_files(_with_principals(tmp_path, {"deploy": ["deploy-nextgen-staging", "agent"]}, ssh_user_ca=[CA]))
    assert files["/etc/dk/ssh/user-ca.pub"]["contents"]["inline"] == CA + "\n"
    assert files["/etc/dk/ssh/principals/deploy"]["contents"]["inline"] == "deploy-nextgen-staging\nagent\n"
    assert files["/etc/dk/ssh/principals/partisipa"].get("contents", {}).get("inline", "") == ""  # accepts none
    for p in ("/etc/dk/ssh/user-ca.pub", "/etc/dk/ssh/principals/deploy"):
        assert "user" not in files[p]  # root's: an account can't add a principal
    sshd = files["/etc/ssh/sshd_config.d/10-hardening.conf"]["contents"]["inline"]
    match = sshd[sshd.index("Match User"):]
    # Inside the accounts' Match only: core never takes a certificate.
    assert "TrustedUserCAKeys /etc/dk/ssh/user-ca.pub\n" in match
    assert "AuthorizedPrincipalsFile /etc/dk/ssh/principals/%u\n" in match
    assert "TrustedUserCAKeys" not in sshd[: sshd.index("Match User")]


def test_no_ca_means_no_certificate_settings(tmp_path):
    files = _login_files(_host(tmp_path))
    assert "/etc/dk/ssh/user-ca.pub" not in files
    assert "TrustedUserCAKeys" not in files["/etc/ssh/sshd_config.d/10-hardening.conf"]["contents"]["inline"]


def test_a_principal_on_two_envs_is_refused(tmp_path):
    with pytest.raises(HostConfigError, match="principal shared-ops is on nextgen staging and partisipa staging"):
        load_host(_with_principals(tmp_path, {"deploy": ["shared-ops"], "partisipa": ["shared-ops"]}, ssh_user_ca=[CA]))


def test_principals_need_a_ca(tmp_path):
    with pytest.raises(HostConfigError, match="ssh_user_ca names no CA"):
        load_host(_with_principals(tmp_path, {"deploy": ["x"]}))


# --- swap ---------------------------------------------------------------------------------------


def test_swap_is_compressed_memory_first_then_a_file(tmp_path):
    bu = yaml.safe_load(render_host(load_host(_host(tmp_path, swap_gib=8)))["host.bu"])
    files = {f["path"]: f["contents"]["inline"] for f in bu["storage"]["files"] if "inline" in f.get("contents", {})}
    assert "swap-priority = 100" in files["/etc/systemd/zram-generator.conf"]
    assert "vm.swappiness=180" in files["/etc/sysctl.d/99-zram-swappiness.conf"]
    (unit,) = [u for u in bu["systemd"]["units"] if u["name"] == "dk-swapfile.service"]
    assert unit["enabled"] and "fallocate -l 8G" in unit["contents"] and "swapon -p 10 " in unit["contents"]
    assert "WantedBy=multi-user.target" in unit["contents"]


def test_a_server_has_no_swap_unless_asked(tmp_path):
    bu = render_host(load_host(_host(tmp_path)))["host.bu"]
    assert "swap" not in bu


@pytest.mark.parametrize("value", [0, 65, "8", True, 1.5])
def test_swap_is_a_whole_number_of_gib(tmp_path, value):
    with pytest.raises(HostConfigError, match="swap_gib"):
        load_host(_host(tmp_path, swap_gib=value))
