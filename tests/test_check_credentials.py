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
from catalpa_tooling.sops_credentials import SopsCommandError, SopsOutputError

from catalpa_tooling import sops_credentials

# The autouse sops mock replaces these per test; bound here at import they are the real ones.
REAL_DECRYPT = sops_credentials.decrypt_sops_yaml
REAL_DECRYPT_CREDENTIALS = sops_credentials.decrypt_credentials_yaml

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
    assert "dk staging check: credentials not checked: sops is not installed, so credentials.yaml was not read." in lines


def test_skip_is_not_reported_as_a_credentials_pass(site, monkeypatch, capsys) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert run_check(site) == 0
    assert "credentials.yaml was not checked" in capsys.readouterr().err


def test_without_a_credentials_file_check_says_so(site, monkeypatch, capsys) -> None:
    (site.deploy_envs_dir / "staging" / "credentials.yaml").unlink()
    creds(monkeypatch, {})
    assert run_check(site) == 0
    lines = capsys.readouterr().err.splitlines()
    assert "dk staging check: credentials not checked: there is no credentials.yaml to read." in lines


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


def boom_if_called(config, env):
    raise AssertionError("credentials must not be read")


def test_non_strict_check_does_not_read_credentials(site, monkeypatch) -> None:
    """Host commands run `_check(strict=False)` first; they and `host create` read credentials themselves."""
    monkeypatch.setattr(cli, "_credentials", boom_if_called)
    render = Render(files={}, compose_file="nowhere.yml", env={})
    assert cli._check(site, "staging", render, strict=False) == 0


def test_a_render_diff_skips_the_credentials_rule(site, monkeypatch) -> None:
    monkeypatch.setattr(cli, "compare_render", lambda *a: ["changed"])
    monkeypatch.setattr(cli, "_credentials", boom_if_called)
    assert run_check(site) == 1


def test_a_project_credentials_file_alone_counts(site, monkeypatch) -> None:
    (site.deploy_envs_dir / "staging" / "credentials.yaml").unlink()
    (site.deploy_envs_dir.parent / "credentials.yaml").write_text("encrypted: placeholder\n")
    creds(monkeypatch, {k: "x" for k in KEYS} | {KEYS[0]: ""})
    assert run_check(site) == 1


@pytest.fixture
def composed(monkeypatch):
    real = h.load_committed

    def committed(gen_dir):
        c = real(gen_dir)
        c.manifest["composed_secrets"] = {
            "restic_aws": {
                "format": "aws-credentials",
                "from": {"access_key_id": "OTHER_ID", "secret_access_key": "OTHER_SECRET"},
            }
        }
        return c

    monkeypatch.setattr(h, "load_committed", committed)


@pytest.mark.parametrize("bad", ["a\nb", "  ", '"quoted"', ""])
def test_composed_secret_check_and_provision_both_refuse(site, composed, monkeypatch, bad) -> None:
    values = {k: "x" for k in KEYS} | {"OTHER_ID": bad, "OTHER_SECRET": "ok"}
    creds(monkeypatch, values)
    c = h.load_committed(generated_dir(site, "staging"))
    assert h.secret_values(c, values, ["restic_aws"])[1]  # provision refuses
    assert run_check(site) == 1


# --- malformed YAML out of sops: the parser's message quotes the decrypted line ---------------


class _Out:
    returncode = 0
    stderr = ""

    def __init__(self, stdout: str) -> None:
        self.stdout = stdout


def fake_sops(monkeypatch, stdout: str) -> None:
    """The real decrypt functions over a fake `sops -d` that prints ``stdout``."""
    monkeypatch.setattr("catalpa_tooling.sops_credentials.decrypt_sops_yaml", REAL_DECRYPT)
    monkeypatch.setattr("catalpa_tooling.sops_credentials.decrypt_credentials_yaml", REAL_DECRYPT_CREDENTIALS)
    monkeypatch.setattr("catalpa_tooling.sops_credentials.ensure_sops_available", lambda: None)
    monkeypatch.setattr("catalpa_tooling.sops_credentials.run_cmd", lambda *a, **k: _Out(stdout))
    monkeypatch.setattr("catalpa_tooling.sops_credentials.shutil.which", lambda name: "/usr/bin/sops")


MALFORMED = [f"key: [{SENTINEL}\n", f"a: b: {SENTINEL}\n", f"\tkey: {SENTINEL}\n"]


def chain_text(exc: BaseException | None) -> str:
    out = []
    while exc is not None:
        out.append(f"{type(exc).__name__}: {exc}")
        # What a traceback prints: the cause, or the context unless `from None` suppressed it.
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n".join(out)


@pytest.mark.parametrize("text", MALFORMED)
def test_decrypt_of_malformed_yaml_raises_fixed_text_with_no_chain(tmp_path, monkeypatch, text) -> None:
    fake_sops(monkeypatch, text)
    with pytest.raises(SopsOutputError) as info:
        REAL_DECRYPT(tmp_path / "credentials.yaml")
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert SENTINEL not in chain_text(info.value)


@pytest.mark.parametrize("text", MALFORMED)
def test_check_with_malformed_decrypted_yaml_prints_no_value(site, monkeypatch, capsys, text) -> None:
    from catalpa_tooling.project_credentials import credentials_for_env

    fake_sops(monkeypatch, text)
    monkeypatch.setattr(cli, "_credentials", credentials_for_env)
    assert run_check(site) == 1
    out, err = capsys.readouterr()
    assert SENTINEL not in out + err
    assert "dk staging check: credentials.yaml decrypted but is not valid YAML; run `sops -d` on it yourself" in err


def test_no_value_is_printed_for_a_refused_secret(site, monkeypatch, capsys) -> None:
    creds(monkeypatch, {k: SENTINEL for k in KEYS} | {KEYS[0]: ""})
    assert run_check(site) == 1
    out, err = capsys.readouterr()
    assert SENTINEL not in out + err
