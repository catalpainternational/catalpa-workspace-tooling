"""#355: ``host create --dry-run`` looks for the droplet the real run would reuse."""

from __future__ import annotations

from pathlib import Path

import pytest

from catalpa_tooling.deploy_do_link import cmd_env_host_create
from catalpa_tooling.doctl_binary import DoctlCommandError, explain_doctl_failure
from tests.test_deploy_do_link import _active_droplet, _load_test_config

INFO = (
    "site_origin: https://app.example.org\ndocker_host: ssh://root@1.2.3.4\n"
    "digitalocean:\n  droplet_name: app-prod\n  size: s-2vcpu-4gb\n  region: sgp1\n  image: ubuntu-26-04-x64\n"
)
EXISTING_IP = "203.0.113.5"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = _load_test_config(tmp_path)
    env_dir = tmp_path / "docker" / "envs" / "prod"
    env_dir.mkdir(parents=True)
    info_path = env_dir / "info.yaml"
    info_path.write_text(INFO, encoding="utf-8")
    state: dict = {"droplets": [], "doctl": [], "dns": [], "creates": [], "login": True}

    def run_doctl_json(args, *, context=None):
        state["doctl"].append(list(args))
        if not state["login"]:
            raise DoctlCommandError(explain_doctl_failure("access token is required", context=None), returncode=1)
        return state["droplets"]

    def create_droplet(*a, **k):
        state["creates"].append(k)
        return 0

    monkeypatch.setattr("catalpa_tooling.doctl_binary.run_doctl_json", run_doctl_json)
    monkeypatch.setattr("catalpa_tooling.doctl_droplets.create_droplet", create_droplet)
    monkeypatch.setattr("catalpa_tooling.doctl_projects.resolve_project_id_dry_run", lambda *a, **k: "proj")
    monkeypatch.setattr("catalpa_tooling.doctl_domains.list_registered_domains", lambda **k: ["example.org"])

    def sync_host_dns(config, info, *, droplet_ip, context=None, dry_run=False):
        state["dns"].append(droplet_ip)
        if not state["login"]:
            raise DoctlCommandError("no login", returncode=1)
        return 0

    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", sync_host_dns)
    state["config"], state["info_path"] = config, info_path
    return state


def _run(env, *extra: str) -> int:
    return cmd_env_host_create(env["config"], "prod", ["--dry-run", "--project", "p", *extra])


def test_an_existing_droplet_is_reused_not_created(env, capsys) -> None:
    env["droplets"] = [_active_droplet("app-prod", EXISTING_IP)]
    assert _run(env) == 0
    err = capsys.readouterr().err
    assert "droplet 'app-prod' already exists" in err and "would reuse it, no create" in err
    assert "add it to the project if it isn't in it" in err and "as it is, no create" not in err
    assert env["creates"] == [] and "doctl compute droplet create" not in err
    assert env["dns"] == [EXISTING_IP]  # DNS is planned against its IP, not a placeholder
    assert ["compute", "droplet", "list"] in env["doctl"]
    assert all(a[:3] != ["compute", "droplet", "create"] for a in env["doctl"])


def test_a_reused_droplet_that_differs_gets_the_reuse_warning(env, capsys) -> None:
    d = _active_droplet("app-prod", EXISTING_IP)
    d["size_slug"] = "s-1vcpu-1gb"
    env["droplets"] = [d]
    assert _run(env) == 0
    err = capsys.readouterr().err
    assert "is being reused as it is" in err and "size s-1vcpu-1gb (requested s-2vcpu-4gb)" in err


def test_no_reuse_existing_says_the_real_run_would_stop(env, capsys) -> None:
    env["droplets"] = [_active_droplet("app-prod", EXISTING_IP)]
    assert _run(env, "--no-reuse-existing") == 1
    assert "would stop here" in capsys.readouterr().err and env["creates"] == []


def test_no_existing_droplet_plans_a_create_as_before(env, capsys) -> None:
    assert _run(env) == 0
    err = capsys.readouterr().err
    assert len(env["creates"]) == 1 and env["creates"][0]["dry_run"] is True
    assert "already exists" not in err and env["dns"] == ["<droplet-ip>"]


def test_without_a_doctl_login_the_plan_still_prints(env, capsys) -> None:
    env["login"] = False
    assert _run(env) == 0
    err = capsys.readouterr().err
    assert "could not look up whether droplet 'app-prod' already exists" in err
    assert len(env["creates"]) == 1 and "Traceback" not in err
