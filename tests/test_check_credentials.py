"""`dk <env> check` applies the credentials rule `host provision` applies (#375)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from catalpa_tooling.config import load_project_config
from catalpa_tooling.fcos import cli
from catalpa_tooling.fcos import host as h
from catalpa_tooling.fcos.render import Render, generated_dir
from catalpa_tooling.sops_credentials import SopsCommandError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fcos"
MANIFEST = json.loads((FIXTURES / "site" / "expected" / "manifest.json").read_text())
KEYS = list(MANIFEST["secrets"].values())
SENTINEL = "s3cr3t-sops-output"


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "site"
    shutil.copytree(FIXTURES / "site", root, ignore=shutil.ignore_patterns("expected"))
    env = root / "docker" / "envs" / "staging"
    shutil.copytree(FIXTURES / "site" / "expected", env / "generated" / "fcos")
    (env / "credentials.yaml").write_text("encrypted: placeholder\n")
    monkeypatch.chdir(root)
    config = load_project_config(root)
    # Only the credentials rule is under test: the render matches, compose rules pass.
    monkeypatch.setattr(cli, "compare_render", lambda *a: [])
    monkeypatch.setattr(cli, "required_secret_problems", lambda *a, **k: [])
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/sops")
    return config


def run_check(config) -> int:
    render = Render(files={}, compose_file="nowhere.yml", env={})
    return cli._check(config, "staging", render, strict=True)


def creds(monkeypatch, values: dict) -> None:
    monkeypatch.setattr(cli, "_credentials", lambda config, env: dict(values))


def provision_problems(config, values: dict) -> list[str]:
    """What `host provision` reports for these credentials: its own call, not check's."""
    c = h.load_committed(generated_dir(config, "staging"))
    names = sorted({*c.manifest["secrets"], *(c.manifest.get("system_secrets") or {})})
    return h.secret_values(c, values, names)[1]


def test_check_refuses_an_empty_secret_provision_refuses(site, monkeypatch, capsys) -> None:
    values = {k: "x" for k in KEYS} | {KEYS[0]: ""}
    creds(monkeypatch, values)
    assert provision_problems(site, values)  # provision refuses
    assert run_check(site) == 1
    err = capsys.readouterr().err
    assert set(err.splitlines()) >= {f"dk staging check: {p}" for p in provision_problems(site, _kinds(values))}


def _kinds(values: dict) -> dict:
    from catalpa_tooling.fcos.host_create import _redacted

    return _redacted(values)


def test_check_leaves_what_provision_accepts_alone(site, monkeypatch) -> None:
    # A plain secret that is only spaces is not refused by `host provision`; check agrees.
    values = {k: "x" for k in KEYS} | {KEYS[1]: "   "}
    creds(monkeypatch, values)
    assert provision_problems(site, values) == []
    assert run_check(site) == 0


def test_check_passes_when_every_secret_is_usable(site, monkeypatch, capsys) -> None:
    values = {k: "x" for k in KEYS}
    creds(monkeypatch, values)
    assert provision_problems(site, values) == []  # provision accepts
    assert run_check(site) == 0
    assert "every credential is required" in capsys.readouterr().err


def test_check_and_provision_agree_on_every_case(site, monkeypatch) -> None:
    for bad in ("", " ", "x\nx"):
        values = {k: "x" for k in KEYS} | {KEYS[0]: bad}
        creds(monkeypatch, values)
        assert (run_check(site) == 1) == bool(provision_problems(site, values)), repr(bad)
    values = {k: "x" for k in KEYS}
    creds(monkeypatch, values)
    assert (run_check(site) == 1) == bool(provision_problems(site, values))


def test_without_sops_check_says_so_and_exits_as_before(site, monkeypatch, capsys) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    creds(monkeypatch, {})  # would refuse if it ran
    assert run_check(site) == 0
    lines = capsys.readouterr().err.splitlines()
    assert "dk staging check: credentials not checked: sops is not installed (`host provision` needs it)." in lines


def test_without_a_credentials_file_check_says_so(site, monkeypatch, capsys) -> None:
    (site.deploy_envs_dir / "staging" / "credentials.yaml").unlink()
    creds(monkeypatch, {})
    assert run_check(site) == 0
    lines = capsys.readouterr().err.splitlines()
    assert "dk staging check: credentials not checked: no credentials.yaml to read (`host provision` needs it)." in lines


def test_decrypt_failure_fails_check_without_sops_output(site, monkeypatch, capsys) -> None:
    def boom(config, env):
        raise SopsCommandError(SENTINEL, returncode=2)

    monkeypatch.setattr(cli, "_credentials", boom)
    assert run_check(site) == 1
    err = capsys.readouterr().err
    assert SENTINEL not in err and "sops could not decrypt credentials.yaml (exit 2)" in err


def test_a_key_dk_makes_later_is_not_a_refusal(site, monkeypatch) -> None:
    real = h.load_committed

    def committed(gen_dir):
        c = real(gen_dir)
        c.manifest["secrets"]["pgbr_s3_write_key"] = "PGBR_S3_WRITE_KEY"
        return c

    monkeypatch.setattr(h, "load_committed", committed)
    creds(monkeypatch, {k: "x" for k in KEYS})  # no PGBR_S3_WRITE_KEY yet
    assert run_check(site) == 0


def test_no_value_is_printed(site, monkeypatch, capsys) -> None:
    creds(monkeypatch, {k: SENTINEL for k in KEYS} | {KEYS[0]: ""})
    run_check(site)
    assert SENTINEL not in capsys.readouterr().err
