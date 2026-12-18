"""#149 slice 4: restic's secrets reach its containers as files on a rendered compose host."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tarfile
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalpa_tooling.compose_render import host as ch
from catalpa_tooling.compose_render.backups import (
    restic_container_args,
    restic_secret_files,
    secret_file_text,
)
from catalpa_tooling.compose_render.render import generated_dir, render_compose_env
from catalpa_tooling.fcos.render import RenderError, write_render
from tests.test_compose_render import bero  # noqa: F401  (fixture)

CREDS = {
    "restic_write_repository": "s3:sgp1.example.com/bucket/restic",
    "restic_write_password": "pw-SECRET-1",
    "restic_write_s3_access_key_id": "AKIA-SECRET-2",
    "restic_write_s3_secret_access_key": "sk-SECRET-3",
    "restic_write_s3_default_region": "sgp1",
    "pgbr_s3_write_stanza": "main",
}
DIR = "/etc/bero_shape/restic-secrets"


def _specs(keys: set[str]) -> dict[str, dict]:
    d, files, problems = restic_secret_files("/etc/x", keys)
    assert problems == [] and d == "/etc/x/restic-secrets"
    return {Path(p).name: spec for p, spec in files.items()}


def test_which_files_the_render_lists() -> None:
    full = {k.upper() for k in CREDS}
    assert sorted(_specs(full)) == ["aws_credentials", "region.env", "restic_password", "restic_repository"]
    # A repository that is not S3 has no S3 keys: no AWS file, no region file, nothing to name in the container.
    only = {"RESTIC_WRITE_REPOSITORY", "RESTIC_WRITE_PASSWORD"}
    assert sorted(_specs(only)) == ["restic_password", "restic_repository"]
    # The session token is part of the same file; the region is not.
    tok = _specs(full | {"RESTIC_WRITE_S3_SESSION_TOKEN"})["aws_credentials"]["from"]
    assert tok["aws_session_token"] == "RESTIC_WRITE_S3_SESSION_TOKEN" and len(tok) == 3
    # The older flat names are read when there is no restic_write_*.
    legacy = _specs({"RESTIC_REPOSITORY", "RESTIC_PASSWORD", "RESTIC_S3_ACCESS_KEY_ID", "RESTIC_S3_SECRET_ACCESS_KEY"})
    assert legacy["restic_password"]["key"] == "RESTIC_PASSWORD"
    assert legacy["aws_credentials"]["from"]["aws_access_key_id"] == "RESTIC_S3_ACCESS_KEY_ID"
    # Nothing set yet (before `files init`): the repository and password are listed under the write names.
    assert _specs(set())["restic_password"]["key"] == "RESTIC_WRITE_PASSWORD"


@pytest.mark.parametrize("have", ["RESTIC_WRITE_S3_ACCESS_KEY_ID", "RESTIC_WRITE_S3_SECRET_ACCESS_KEY"])
def test_a_half_set_key_pair_is_a_render_error(have: str) -> None:
    _d, _files, problems = restic_secret_files("/etc/x", {"RESTIC_WRITE_PASSWORD", have})
    assert len(problems) == 1 and "need both" in problems[0] and have.lower() in problems[0]


def test_render_refuses_a_half_set_pair(bero) -> None:  # noqa: F811
    creds = bero.deploy_envs_dir / "staging" / "credentials.yaml"
    text = creds.read_text(encoding="utf-8")
    creds.write_text(
        "\n".join(ln for ln in text.splitlines() if not ln.startswith("restic_write_s3_secret_access_key")) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(RenderError, match="restic_write_s3_secret_access_key is missing"):
        render_compose_env(bero, "staging")


def test_file_contents_from_the_credentials() -> None:
    d, files, _p = restic_secret_files("/etc/x", {k.upper() for k in CREDS})
    text = {Path(p).name: secret_file_text(spec, CREDS) for p, spec in files.items()}
    assert all(problems == [] for _t, problems in text.values())
    assert text["restic_password"][0] == "pw-SECRET-1"  # exactly the value: it is the file
    assert text["restic_repository"][0] == "s3:sgp1.example.com/bucket/restic"
    assert text["region.env"][0] == "AWS_DEFAULT_REGION=sgp1\n"
    assert text["aws_credentials"][0] == (
        "[default]\naws_access_key_id = AKIA-SECRET-2\naws_secret_access_key = sk-SECRET-3\n"
    )


def test_a_missing_value_or_a_line_break_is_refused_without_naming_a_value() -> None:
    _d, files, _p = restic_secret_files("/etc/x", {k.upper() for k in CREDS})
    spec = {Path(p).name: s for p, s in files.items()}
    _t, problems = secret_file_text(spec["restic_password"], {})
    assert "restic_write_password" in problems[0] and "files init" in problems[0]
    for name in ("restic_password", "aws_credentials", "region.env"):
        bad = {**CREDS, "restic_write_password": "a\nb", "restic_write_s3_access_key_id": "k\nx", "restic_write_s3_default_region": "r\n2"}
        _t, problems = secret_file_text(spec[name], bad)
        assert problems and "line break" in " ".join(problems), name
        assert "k\nx" not in " ".join(problems) and "a\nb" not in " ".join(problems)
    _t, problems = secret_file_text(spec["aws_credentials"], {k: v for k, v in CREDS.items() if k != "restic_write_s3_secret_access_key"})
    assert "restic_write_s3_secret_access_key" in problems[0]


def _committed(cfg) -> ch.Committed:
    render = render_compose_env(cfg, "staging")
    gen = generated_dir(cfg, "staging")
    write_render(gen, render.files)
    return ch.load_committed(gen)


class _Host:
    def __init__(self) -> None:
        self.scripts: list[str] = []

    def root_script(self, script: str) -> str:
        self.scripts.append(script)
        return ""


def _decoded_files(script: str) -> dict[str, str]:
    """dest → decoded payload of a push script (what would be on the host)."""
    out = {}
    for m in re.finditer(r"t=\$\(mktemp '?([^ ']+?)\.dk-XXXXXX'?\)\nprintf %s '?([A-Za-z0-9+/=]+)'? \| base64 -d", script):
        out[m.group(1)] = base64.b64decode(m.group(2)).decode()
    return out


def test_push_writes_root_only_files_and_rotation_refreshes_the_aws_file(bero, capsys) -> None:  # noqa: F811
    c = _committed(bero)
    host = _Host()
    assert ch.push_secret_files(host, c, CREDS, dry_run=False) == 0
    script = host.scripts[-1]
    assert "umask 077" in script and f"install -d -m 0700 {DIR}" in script
    assert 'chmod 0600 "$t"' in script
    written = _decoded_files(script)
    assert written[f"{DIR}/restic_password"] == "pw-SECRET-1"
    assert written[f"{DIR}/aws_credentials"].startswith("[default]\n")
    assert "restic-files-backup.secret.env" not in script  # the old file is not pushed (apply removes it)
    # A value is only in the base64 payloads, and never in what dk prints.
    for secret in ("pw-SECRET-1", "AKIA-SECRET-2", "sk-SECRET-3"):
        assert secret not in script.replace(base64.b64encode(secret.encode()).decode(), "")
        assert secret not in capsys.readouterr().err
    # Rotation: a new key, pushed again, is the new file; the password file is unchanged.
    assert ch.push_secret_files(host, c, {**CREDS, "restic_write_s3_secret_access_key": "sk-ROTATED"}, dry_run=False) == 0
    again = _decoded_files(host.scripts[-1])
    assert "sk-ROTATED" in again[f"{DIR}/aws_credentials"] and "sk-SECRET-3" not in again[f"{DIR}/aws_credentials"]
    assert again[f"{DIR}/restic_password"] == written[f"{DIR}/restic_password"]
    # A missing credential stops the whole push, naming the setting.
    host2 = _Host()
    broken = {k: v for k, v in CREDS.items() if k != "restic_write_password"}
    assert ch.push_secret_files(host2, c, broken, dry_run=False) == 1 and host2.scripts == []
    err = capsys.readouterr().err
    assert "restic_write_password" in err and "pw-SECRET" not in err


def test_check_and_diff_see_a_missing_or_loose_secret_file(bero) -> None:  # noqa: F811
    c = _committed(bero)
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={p: 0o600 for p in c.manifest["secret_files"]},
        links=dict(ch._timer_links(c)),
    )
    assert ch.make_plan(c, state).secrets_in_sync
    state.secret_files[f"{DIR}/restic_password"] = None
    state.secret_files[f"{DIR}/aws_credentials"] = 0o644
    missing = ch.make_plan(c, state).secrets_missing
    assert f"{DIR}/restic_password" in missing and f"{DIR}/aws_credentials (mode 644, want 0600)" in missing


def test_apply_on_a_host_with_the_old_unit_migrates(bero) -> None:  # noqa: F811
    """An existing host: the old manifest lists restic-files-backup.secret.env. The new render lists
    the directory's files instead, so apply removes the old file (with the old secrets in it), and
    until `secrets push` the plan says the new files are missing."""
    c = _committed(bero)
    old_secret = "/etc/bero_shape/restic-files-backup.secret.env"
    old_manifest = json.loads(c.files["manifest.json"])
    old_manifest["secret_files"] = {
        old_secret: {"kind": "restic", "mode": "0600"},
        "/etc/bero_shape/pgbackrest-backup.secret.env": {"kind": "pgbackrest", "mode": "0600"},
    }
    state = ch.HostState(
        files={
            e["dest"]: ch.HostFile(mode=int(e["mode"], 8), owner="root", text=c.files[e["file"]])
            for e in c.manifest["install"]
        },
        secret_files={old_secret: 0o600, "/etc/bero_shape/pgbackrest-backup.secret.env": 0o600},
        links=dict(ch._timer_links(c)),
    )
    state.files[c.manifest_dest] = ch.HostFile(mode=0o644, owner="root", text=json.dumps(old_manifest))
    # The old unit and script are still there: changed files.
    script_dest = next(e["dest"] for e in c.manifest["install"] if e["dest"].endswith("/restic-files-backup.sh"))
    state.files[script_dest] = ch.HostFile(mode=0o755, owner="root", text="#!/bin/sh\nold\n")
    plan = ch.make_plan(c, state)
    assert plan.remove == [old_secret]
    assert not plan.secrets_in_sync and len(plan.secrets_missing) == 4
    apply = ch.apply_script(c, plan, ch.restarts_for(c, plan))
    assert f"rm -f {old_secret}" in apply
    # The new files are pushed first (push needs nothing applied), the old unit keeps running on
    # the old file until apply replaces both together.
    host = _Host()
    assert ch.push_secret_files(host, c, CREDS, dry_run=False) == 0
    assert old_secret not in host.scripts[-1]


def test_no_restic_secret_in_any_rendered_file(bero) -> None:  # noqa: F811
    files = render_compose_env(bero, "staging").files
    # Scripts name variables (the legacy branch); env files, units and the manifest hold settings only.
    blob = "\n".join(v for k, v in files.items() if not k.startswith(("scripts/", "zabbix/zabbix-backup-status.sh")))
    for needle in ("RESTIC_PASSWORD=", "RESTIC_REPOSITORY=", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "RESTIC_S3_SECRET"):
        assert needle not in blob, needle
    # The script's legacy branch for hosts set up by install-systemd still names the variables,
    # but the rendered unit and env file select the file branch.
    assert "RESTIC_SECRETS_DIR=" in files["env/restic-files-backup.env"]


def test_container_args_hold_names_only() -> None:
    args = restic_container_args("/etc/x/restic-secrets", {"restic_repository", "restic_password", "aws_credentials", "region.env"})
    assert args == [
        "-v", "/etc/x/restic-secrets:/run/secrets:ro",
        "-e", "RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository",
        "-e", "RESTIC_PASSWORD_FILE=/run/secrets/restic_password",
        "-e", "AWS_SHARED_CREDENTIALS_FILE=/run/secrets/aws_credentials",
        "--env-file", "/etc/x/restic-secrets/region.env",
    ]  # fmt: skip
    plain = restic_container_args("/etc/x/restic-secrets", {"restic_repository", "restic_password"})
    assert not any("AWS" in a for a in plain)  # a rest:/sftp:/local repository: no AWS variable


# --- the backup script ------------------------------------------------------------------------

SCRIPT = Path(__file__).resolve().parents[1] / "src" / "catalpa_tooling" / "systemd" / "restic-files-backup.sh"


def _run_script(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Run the real script with a fake ``docker`` that records its arguments (one per line)."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "docker.args"
    fake = bindir / "docker"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n[ "$1" = volume ] && exit 0\nexit 0\n', encoding="utf-8")
    fake.chmod(0o755)
    return subprocess.run(
        ["bash", str(SCRIPT)], env={"PATH": f"{bindir}:{os.environ['PATH']}", "COMPOSE_PROJECT_NAME": "p", **env},
        capture_output=True, text=True, check=False,
    )  # fmt: skip


def test_script_mounts_the_files_and_passes_no_secret_variable(tmp_path: Path) -> None:
    sd = tmp_path / "restic-secrets"
    sd.mkdir()
    (sd / "restic_repository").write_text("s3:x/y")
    (sd / "restic_password").write_text("pw-SECRET-1")
    (sd / "aws_credentials").write_text("[default]\naws_access_key_id = AKIA-SECRET-2\n")
    (sd / "region.env").write_text("AWS_DEFAULT_REGION=sgp1\n")
    r = _run_script(tmp_path, {"RESTIC_SECRETS_DIR": str(sd)})
    assert r.returncode == 0, r.stderr
    argv = (tmp_path / "docker.args").read_text().splitlines()
    assert f"{sd}:/run/secrets:ro" in argv
    assert "RESTIC_PASSWORD_FILE=/run/secrets/restic_password" in argv
    assert "RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository" in argv
    assert "AWS_SHARED_CREDENTIALS_FILE=/run/secrets/aws_credentials" in argv
    assert "--env-file" in argv and str(sd / "region.env") in argv
    joined = " ".join(argv)
    assert "RESTIC_PASSWORD " not in joined + " " and "pw-SECRET-1" not in joined and "AKIA" not in joined
    assert "-e RESTIC_PASSWORD" not in joined.replace("RESTIC_PASSWORD_FILE", "")


def test_script_without_an_aws_file_or_region_names_neither(tmp_path: Path) -> None:
    sd = tmp_path / "restic-secrets"
    sd.mkdir()
    (sd / "restic_repository").write_text("rest:https://h/r")
    (sd / "restic_password").write_text("pw")
    r = _run_script(tmp_path, {"RESTIC_SECRETS_DIR": str(sd)})
    assert r.returncode == 0, r.stderr
    argv = (tmp_path / "docker.args").read_text()
    assert "AWS_SHARED_CREDENTIALS_FILE" not in argv and "--env-file" not in argv


def test_script_stops_clearly_when_a_secret_file_is_missing(tmp_path: Path) -> None:
    sd = tmp_path / "restic-secrets"
    sd.mkdir()
    (sd / "restic_repository").write_text("s3:x/y")
    r = _run_script(tmp_path, {"RESTIC_SECRETS_DIR": str(sd)})
    assert r.returncode == 1 and "restic_password is missing or empty" in r.stderr and "secrets push" in r.stderr
    assert not (tmp_path / "docker.args").exists()  # docker never ran


def test_script_keeps_the_variable_branch_for_a_host_set_up_by_install_systemd(tmp_path: Path) -> None:
    r = _run_script(tmp_path, {"RESTIC_REPOSITORY": "s3:x/y", "RESTIC_PASSWORD": "pw", "RESTIC_S3_ACCESS_KEY_ID": "AK", "RESTIC_S3_SECRET_ACCESS_KEY": "SK"})
    assert r.returncode == 0, r.stderr
    argv = (tmp_path / "docker.args").read_text().splitlines()
    assert "RESTIC_PASSWORD" in argv and "AWS_ACCESS_KEY_ID=AK" in argv


# --- dk's own one-offs ------------------------------------------------------------------------


def _fake_run(calls: list[dict]):
    def fake(cmd, **kw):
        calls.append({"cmd": list(cmd), "input": kw.get("input"), "env": kw.get("env")})
        return SimpleNamespace(returncode=0, stdout="", stderr=b"" if kw.get("input") is not None else "")

    return fake


def _write_env() -> dict[str, str]:
    return {
        "RESTIC_WRITE_REPOSITORY": "s3:sgp1.example.com/b/p",
        "RESTIC_WRITE_PASSWORD": "pw-SECRET-1",
        "RESTIC_WRITE_S3_ACCESS_KEY_ID": "AKIA-SECRET-2",
        "RESTIC_WRITE_S3_SECRET_ACCESS_KEY": "sk-SECRET-3",
        "RESTIC_WRITE_S3_DEFAULT_REGION": "sgp1",
        "COMPOSE_PROJECT_NAME": "p",
    }


def test_one_off_gets_files_from_a_throwaway_volume_not_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling import restic_files as r

    calls: list[dict] = []
    monkeypatch.setattr(r, "run_cmd", _fake_run(calls))
    assert r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True) == 0
    cmds = [c["cmd"] for c in calls]
    create = next(c for c in cmds if c[:3] == ["docker", "volume", "create"])
    assert create[3:5] == ["--label", "com.catalpa.dk=restic-secrets"]  # labelled, so a leak can be found
    vol = create[-1]
    fill = next(c for c in calls if c["input"] is not None)
    assert fill["cmd"][:5] == ["docker", "run", "--rm", "-i", "-v"] and fill["cmd"][-4:] == ["tar", "x", "-C", "/s"]
    members = {}
    with tarfile.open(fileobj=io.BytesIO(fill["input"])) as tar:
        for m in tar.getmembers():
            members[m.name] = (m.mode, m.uid, tar.extractfile(m).read().decode())
    assert sorted(members) == ["aws_credentials", "restic_password", "restic_repository"]
    assert members["restic_password"] == (0o600, 0, "pw-SECRET-1")
    assert members["aws_credentials"][2] == (
        "[default]\naws_access_key_id = AKIA-SECRET-2\naws_secret_access_key = sk-SECRET-3\n"
    )
    run = next(c for c in cmds if c[:3] == ["docker", "run", "--rm"] and "restic/restic:0.18.1" in c)
    assert f"{vol}:/run/secrets:ro" in run
    assert "RESTIC_PASSWORD_FILE=/run/secrets/restic_password" in run
    assert "RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository" in run
    assert "AWS_SHARED_CREDENTIALS_FILE=/run/secrets/aws_credentials" in run
    # The only variable still passed is the region.
    assert [run[i + 1] for i, a in enumerate(run) if a == "-e" and "=" not in run[i + 1]] == ["AWS_DEFAULT_REGION"]
    argv_text = " ".join(" ".join(c) for c in cmds)
    assert not any(s in argv_text for s in ("pw-SECRET-1", "AKIA-SECRET-2", "sk-SECRET-3", "s3:sgp1.example.com"))
    # removed afterwards: the container first (it may outlive an interrupted client), then the volume
    assert cmds[-2][:3] == ["docker", "rm", "-f"] and cmds[-2][3].startswith("dk-restic-")
    assert cmds[-1] == ["docker", "volume", "rm", vol]
    assert f"--name {cmds[-2][3]}" in " ".join(run)


def test_one_off_removes_its_volume_even_when_restic_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling import restic_files as r

    calls: list[dict] = []

    def fake(cmd, **kw):
        calls.append({"cmd": list(cmd)})
        rc = 1 if "restic/restic:0.18.1" in cmd else 0
        return SimpleNamespace(returncode=rc, stdout="", stderr=b"" if kw.get("input") is not None else "")

    monkeypatch.setattr(r, "run_cmd", fake)
    assert r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True) == 1
    assert calls[-1]["cmd"][:3] == ["docker", "volume", "rm"]


def test_one_off_read_mode_and_a_non_s3_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling import restic_files as r

    calls: list[dict] = []
    monkeypatch.setattr(r, "run_cmd", _fake_run(calls))
    read = {k.replace("WRITE", "READ"): v for k, v in _write_env().items()}
    assert r._docker_run_restic(read, [], ["snapshots"], secret_files=True) == 0
    run = next(c["cmd"] for c in calls if "restic/restic:0.18.1" in c["cmd"])
    assert run[run.index("restic/restic:0.18.1") + 1 :][:2] == ["--no-lock", "snapshots"]
    assert "RESTIC_PASSWORD_FILE=/run/secrets/restic_password" in run
    calls.clear()
    local = {"RESTIC_WRITE_REPOSITORY": "/repo", "RESTIC_WRITE_PASSWORD": "pw", "COMPOSE_PROJECT_NAME": "p"}
    assert r._docker_run_restic(local, [], ["snapshots"], secret_files=True) == 0
    run = next(c["cmd"] for c in calls if "restic/restic:0.18.1" in c["cmd"])
    assert not any("AWS" in a for a in run)
    fill = next(c for c in calls if c["input"] is not None)
    with tarfile.open(fileobj=io.BytesIO(fill["input"])) as tar:
        assert sorted(tar.getnames()) == ["restic_password", "restic_repository"]


def test_one_off_refuses_a_half_set_pair_and_a_line_break_without_running_restic(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from catalpa_tooling import restic_files as r

    calls: list[dict] = []
    monkeypatch.setattr(r, "run_cmd", _fake_run(calls))
    half = {k: v for k, v in _write_env().items() if k != "RESTIC_WRITE_S3_SECRET_ACCESS_KEY"}
    assert r._docker_run_restic(half, [], ["snapshots"], secret_files=True) == 1
    nl = {**_write_env(), "RESTIC_WRITE_PASSWORD": "a\nb"}
    assert r._docker_run_restic(nl, [], ["snapshots"], secret_files=True) == 1
    assert calls == []  # no volume created, nothing run
    err = capsys.readouterr().err
    assert "need both" in err and "RESTIC_PASSWORD: a line break" in err and "pw-SECRET" not in err


def test_without_the_flag_the_variables_are_still_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plain compose env (no `render: true`) is unchanged."""
    from catalpa_tooling import restic_files as r

    calls: list[dict] = []
    monkeypatch.setattr(r, "run_cmd", _fake_run(calls))
    assert r._docker_run_restic(_write_env(), [], ["snapshots"]) == 0
    assert len(calls) == 1 and "RESTIC_PASSWORD" in calls[0]["cmd"] and "AWS_ACCESS_KEY_ID" in calls[0]["cmd"]


def test_every_dk_restic_command_uses_the_files_on_a_rendered_env(monkeypatch: pytest.MonkeyPatch, bero) -> None:  # noqa: F811
    """`files init|backup|snapshots|check|stats` and `files restore` (which `restore` and
    `restore_from` read mode use) all pass secret_files=True when the env has render: true."""
    import argparse

    from catalpa_tooling import compose_backups, restic_files as r

    seen: dict[str, bool] = {}
    for name in ("run_backup", "run_init", "run_snapshots", "run_check", "run_stats"):
        monkeypatch.setattr(r, name, lambda env, _n=name, **kw: seen.setdefault(_n, kw.get("secret_files")) and 0 or 0)
    monkeypatch.setattr(r, "run_restore", lambda env, snap, **kw: seen.setdefault("run_restore", kw.get("secret_files")) and 0 or 0)
    b = SimpleNamespace(env={}, config=bero, env_name="staging")
    for sub in ("backup", "init", "snapshots", "check", "stats"):
        compose_backups.restic(b, sub, argparse.Namespace(), dry_run=False)
    compose_backups.files_restore(b, "latest", yes=True, dry_run=False)
    assert seen == {n: True for n in ("run_backup", "run_init", "run_snapshots", "run_check", "run_stats", "run_restore")}



# --- combined with the Zabbix PSK file (slice 3, #293) ------------------------------------------

from tests.test_compose_render import bero_zabbix  # noqa: E402,F401  (fixture: monitoring + backups [db, files])


def test_combined_render_psk_has_a_group_restic_files_are_root_only(bero_zabbix) -> None:  # noqa: F811
    files = render_compose_env(bero_zabbix, "staging").files
    m = json.loads(files["manifest.json"])
    sf = m["secret_files"]
    psk = next(v for k, v in sf.items() if k.endswith("zabbix-agent2.psk"))
    assert psk["mode"] == "0640" and psk["group"] == 1995
    restic = {k: v for k, v in sf.items() if "/restic-secrets/" in k}
    assert len(restic) == 4 and all(v["mode"] == "0600" and "group" not in v for v in restic.values())
    # Only the agent and its proxy are services; restic's units are timer-started one-shots, which a
    # restart would RUN (a backup), so no restic file is in service_files.
    assert sorted(m["services"]) == ["bero_shape-zabbix-agent2-docker-ro.service", "bero_shape-zabbix-agent2.service"]
    reads = {p for paths in m["service_files"].values() for p in paths}
    assert not any("/restic-secrets/" in p for p in reads)
    assert any(p.endswith("zabbix-agent2.psk") for p in reads)
    # No Zabbix or restic secret in any env file, unit or script text.
    blob = "\n".join(v for k, v in files.items() if k.startswith(("env/", "systemd/", "zabbix/")) and not k.endswith(".sh"))
    assert "RESTIC_PASSWORD=" not in blob and "ZBX_TLSPSK=" not in blob


def test_combined_push_apply_and_blocking(bero_zabbix) -> None:  # noqa: F811
    c = _committed(bero_zabbix)
    creds = {**CREDS, "zbx_tlspsk": "0123456789abcdef0123456789abcdef", "zbx_tlspskidentity": "t"}
    host = _Host()
    assert ch.push_secret_files(host, c, creds, dry_run=False) == 0
    script = host.scripts[-1]
    assert 'chown 0:1995 "$t"' in script and script.count("chown") == 1  # only the PSK; restic stays root
    # An empty host with the agent already running: apply must not restart it before the push.
    empty = ch.parse_state("")
    plan = ch.make_plan(c, empty)
    missing = {m.split(" (", 1)[0] for m in plan.secrets_missing}
    assert any(p.endswith("zabbix-agent2.psk") for p in missing) and f"{DIR}/restic_password" in missing
    # A new restic unit that is not yet running is never blocked: it is not in service_files.
    r = ch.Restarts(timers=[], reload=True, services=["bero_shape-zabbix-agent2.service"])
    blocked = ch.restarts_blocked_by_secrets(c, plan, r)
    assert blocked and all("zabbix-agent2" in b and "restic" not in b for b in blocked)
    r2 = ch.Restarts(timers=["bero_shape-restic-files-backup.timer"], reload=True, services=[])
    assert ch.restarts_blocked_by_secrets(c, plan, r2) == []


# --- cleanup of the throwaway secrets volume (review fix 1) --------------------------------------


class _FakeDocker:
    """A fake `docker` through run_cmd: records every call, answers volume ls/inspect/rm."""

    def __init__(self, *, leaked=(), restic=None, volume_rm_fails=False) -> None:
        self.calls: list[list[str]] = []
        self.leaked = dict(leaked)  # name → CreatedAt
        self.in_use: set[str] = set()
        self.restic = restic  # callable raising or returning a rc
        self.volume_rm_fails = volume_rm_fails

    def __call__(self, cmd, **kw):
        cmd = list(cmd)
        self.calls.append(cmd)
        out, err, rc = "", "", 0
        if cmd[:3] == ["docker", "volume", "ls"]:
            out = "\n".join(self.leaked)
        elif cmd[:3] == ["docker", "volume", "inspect"]:
            out = self.leaked.get(cmd[-1], "")
        elif cmd[:3] == ["docker", "volume", "rm"]:
            name = cmd[-1]
            if self.volume_rm_fails or name in self.in_use:
                rc, err = 1, f"Error response from daemon: remove {name}: volume is in use - [abc]"
            else:
                self.leaked.pop(name, None)
        elif "restic/restic:0.18.1" in cmd and self.restic:
            rc = self.restic()
        stderr = b"" if kw.get("input") is not None else err
        return SimpleNamespace(returncode=rc, stdout=out, stderr=stderr)

    def verbs(self) -> list[str]:
        return [" ".join(c[1:3]) + (" -f" if "-f" in c else "") for c in self.calls]


def _no_sleep(monkeypatch) -> None:
    from catalpa_tooling import restic_files as r

    monkeypatch.setattr(r.time, "sleep", lambda _s: None)
    t = iter(range(0, 1000, 4))  # each monotonic() call advances 4 s: the 10 s retry window ends fast
    monkeypatch.setattr(r.time, "monotonic", lambda: next(t))


def test_interrupt_removes_the_container_before_the_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling import restic_files as r

    def boom():
        raise KeyboardInterrupt

    fake = _FakeDocker(restic=boom)
    monkeypatch.setattr(r, "run_cmd", fake)
    with pytest.raises(KeyboardInterrupt):
        r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True)
    tail = [c for c in fake.calls if c[:3] in (["docker", "rm", "-f"], ["docker", "volume", "rm"])]
    assert tail[0][:3] == ["docker", "rm", "-f"] and tail[0][3].startswith("dk-restic-")
    assert tail[1][:3] == ["docker", "volume", "rm"]
    name = next(c for c in fake.calls if c[:3] == ["docker", "run", "--rm"] and "--name" in c)
    assert name[name.index("--name") + 1] == tail[0][3]  # the container we named is the one removed


def test_a_volume_that_stays_is_reported_loudly_without_secrets(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from catalpa_tooling import restic_files as r

    fake = _FakeDocker(volume_rm_fails=True)
    monkeypatch.setattr(r, "run_cmd", fake)
    _no_sleep(monkeypatch)
    env = {**_write_env(), "DOCKER_HOST": "ssh://deploy@h.example"}
    assert r._docker_run_restic(env, [], ["snapshots"], secret_files=True) == 0
    err = capsys.readouterr().err
    vol = next(c[-1] for c in fake.calls if c[:3] == ["docker", "volume", "create"])
    assert "WARNING" in err and vol in err and "holds restic secrets" in err
    assert f"docker volume rm {vol}" in err and "DOCKER_HOST=ssh://deploy@h.example" in err
    assert not any(v in err for v in ("pw-SECRET-1", "AKIA-SECRET-2", "sk-SECRET-3", "s3:sgp1"))
    assert sum(1 for c in fake.calls if c[:3] == ["docker", "volume", "rm"]) >= 2  # it retried


def test_a_retry_that_succeeds_is_silent(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from catalpa_tooling import restic_files as r

    fake = _FakeDocker()
    state = {"n": 0}
    orig = fake.__call__

    def flaky(cmd, **kw):
        if list(cmd)[:3] == ["docker", "volume", "rm"] and "dk-restic-secrets-" in cmd[-1]:
            state["n"] += 1
            if state["n"] < 3:
                return SimpleNamespace(returncode=1, stdout="", stderr="volume is in use")
        return orig(cmd, **kw)

    monkeypatch.setattr(r, "run_cmd", flaky)
    _no_sleep(monkeypatch)
    assert r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True) == 0
    assert state["n"] == 3 and "WARNING" not in capsys.readouterr().err


def test_the_sweep_removes_only_old_unused_labelled_volumes(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from datetime import datetime, timedelta, timezone

    from catalpa_tooling import restic_files as r

    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = (now - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fake = _FakeDocker(leaked={"dk-restic-secrets-old": old, "dk-restic-secrets-busy": old, "dk-restic-secrets-new": fresh})
    fake.in_use.add("dk-restic-secrets-busy")
    monkeypatch.setattr(r, "run_cmd", fake)
    assert r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True) == 0
    ls = next(c for c in fake.calls if c[:3] == ["docker", "volume", "ls"])
    assert "label=com.catalpa.dk=restic-secrets" in ls
    removed = [c[-1] for c in fake.calls if c[:3] == ["docker", "volume", "rm"] and "-f" not in c]
    assert "dk-restic-secrets-old" in removed
    assert "dk-restic-secrets-new" not in removed  # too young: may be a concurrent run's
    assert not any("-f" in c for c in fake.calls if c[:3] == ["docker", "volume", "rm"])  # never forced
    assert "dk-restic-secrets-busy" in fake.leaked and "dk-restic-secrets-old" not in fake.leaked
    assert "removed a leftover secrets volume" in capsys.readouterr().err


def test_sigterm_is_turned_into_an_exception_so_cleanup_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    import signal as _signal

    from catalpa_tooling import restic_files as r

    def term():
        os.kill(os.getpid(), _signal.SIGTERM)
        return 0

    fake = _FakeDocker(restic=term)
    monkeypatch.setattr(r, "run_cmd", fake)
    with pytest.raises(KeyboardInterrupt):
        r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True)
    assert any(c[:3] == ["docker", "volume", "rm"] for c in fake.calls[-3:])


def test_ambient_aws_variables_are_not_written_to_the_remote_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling import restic_files as r

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AMBIENT-KEY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "AMBIENT-SECRET")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ambient-region")
    calls: list[dict] = []
    monkeypatch.setattr(r, "run_cmd", _fake_run(calls))
    local = {"RESTIC_WRITE_REPOSITORY": "/repo", "RESTIC_WRITE_PASSWORD": "pw", "COMPOSE_PROJECT_NAME": "p"}
    assert r._docker_run_restic(local, [], ["snapshots"], secret_files=True) == 0  # a rest:/local env: no refusal
    fill = next(c for c in calls if c["input"] is not None)
    with tarfile.open(fileobj=io.BytesIO(fill["input"])) as tar:
        assert sorted(tar.getnames()) == ["restic_password", "restic_repository"]
        assert b"AMBIENT" not in fill["input"]
    run = next(c["cmd"] for c in calls if "restic/restic:0.18.1" in c["cmd"])
    assert not any("AWS" in a for a in run)
    # dk's own credentials still win and are used.
    calls.clear()
    assert r._docker_run_restic(_write_env(), [], ["snapshots"], secret_files=True) == 0
    fill = next(c for c in calls if c["input"] is not None)
    assert b"AKIA-SECRET-2" in fill["input"] and b"AMBIENT" not in fill["input"]


# --- review fixes 2 to 5 ----------------------------------------------------------------------


def test_surrounding_whitespace_on_an_s3_key_is_stripped_not_refused() -> None:
    _d, files, _p = restic_secret_files("/etc/x", {k.upper() for k in CREDS})
    spec = next(s for p, s in files.items() if p.endswith("aws_credentials"))
    text, problems = secret_file_text(spec, {**CREDS, "restic_write_s3_access_key_id": "AK\n", "restic_write_s3_secret_access_key": " SK "})
    assert problems == [] and text == "[default]\naws_access_key_id = AK\naws_secret_access_key = SK\n"
    # An embedded line break is still refused, an empty key is "present but empty".
    _t, problems = secret_file_text(spec, {**CREDS, "restic_write_s3_access_key_id": "A\nK"})
    assert "line break" in problems[0] and "A\nK" not in problems[0]
    _t, problems = secret_file_text(spec, {**CREDS, "restic_write_s3_access_key_id": " \n"})
    assert "present but empty" in problems[0]


def test_the_quadlet_and_compose_composers_are_one_function() -> None:
    from catalpa_tooling.fcos.host import compose_secret

    by_key = {k.upper(): v for k, v in CREDS.items()}
    spec = {"format": "aws-credentials", "from": {"aws_access_key_id": "RESTIC_WRITE_S3_ACCESS_KEY_ID", "aws_secret_access_key": "RESTIC_WRITE_S3_SECRET_ACCESS_KEY"}}
    q, _p = compose_secret("restic_write_aws_credentials", spec, {**by_key, "RESTIC_WRITE_S3_ACCESS_KEY_ID": "AK\n"})
    _d, files, _pr = restic_secret_files("/etc/x", set(by_key))
    c, _e = secret_file_text(next(s for p, s in files.items() if p.endswith("aws_credentials")), {**CREDS, "restic_write_s3_access_key_id": "AK\n"})
    assert q == c  # the quadlet strips too now


def test_a_mix_of_write_and_legacy_keys_and_an_unknown_suffix_are_render_errors() -> None:
    mixed = {"RESTIC_WRITE_REPOSITORY", "RESTIC_WRITE_PASSWORD", "RESTIC_S3_ACCESS_KEY_ID", "RESTIC_S3_SECRET_ACCESS_KEY"}
    _d, files, problems = restic_secret_files("/etc/x", mixed)
    assert files == {} and "mutually exclusive" in problems[0]
    _d, _f, problems = restic_secret_files("/etc/x", {"RESTIC_WRITE_REPOSITORY", "RESTIC_WRITE_PASSWORD", "RESTIC_WRITE_VERBOSE"})
    assert problems == ["restic_write_verbose: no restic variable for `VERBOSE`"]


def test_render_refuses_a_mix(bero) -> None:  # noqa: F811
    creds = bero.deploy_envs_dir / "staging" / "credentials.yaml"
    creds.write_text(creds.read_text(encoding="utf-8") + "restic_s3_access_key_id: x\n", encoding="utf-8")
    with pytest.raises(RenderError, match="mutually exclusive"):
        render_compose_env(bero, "staging")


def test_status_command_keeps_restic_mounts_when_the_env_file_is_overridden(bero_zabbix) -> None:  # noqa: F811
    info = bero_zabbix.deploy_envs_dir / "staging" / "info.yaml"
    info.write_text(info.read_text(encoding="utf-8").replace("env:\n", "env:\n  zabbix_restic_docker_env_file: /etc/other.env\n", 1), encoding="utf-8")
    script = render_compose_env(bero_zabbix, "staging").files["zabbix/zabbix-backup-status.sh"]
    line = next(ln for ln in script.splitlines() if "restic/restic" in ln)
    assert "--env-file /etc/other.env -v /etc/bero_shape/restic-secrets:/run/secrets:ro" in line
    assert "RESTIC_PASSWORD_FILE=/run/secrets/restic_password" in line


def test_the_unit_template_header_describes_the_files() -> None:
    t = (SCRIPT.parent / "templates" / "restic-files-backup.service").read_text(encoding="utf-8")
    assert "RESTIC_SECRETS_DIR" in t and "FILES, not variables" in t


def test_placeholders_are_recognisable_and_the_script_refuses_one(bero, tmp_path: Path) -> None:  # noqa: F811
    files = render_compose_env(bero, "staging").files
    for name in ("restic_password", "restic_repository"):
        assert files[f"secrets/{name}.example"].startswith("<replace-me:")
    readme = files["README.md"]
    assert "the value alone, nothing else" in readme and "for the keys" in readme  # value files vs env files
    sd = tmp_path / "restic-secrets"
    sd.mkdir()
    (sd / "restic_repository").write_text("s3:x/y")
    (sd / "restic_password").write_text(files["secrets/restic_password.example"])
    r = _run_script(tmp_path, {"RESTIC_SECRETS_DIR": str(sd)})
    assert r.returncode == 1 and "placeholder" in r.stderr and not (tmp_path / "docker.args").exists()
