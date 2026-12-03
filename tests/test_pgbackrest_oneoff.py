"""#149 slice 2a: one-off containers get pgBackRest's S3 credentials through pgbackrest-secret-conf.

The compose config fixture is the real output of ``docker compose config --no-interpolate
--format json`` (Compose 5.6.0) for a db service with one secret at the default target and one with
a relative ``target:`` and a ``mode``: a short-form entry comes back with its target filled in.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from catalpa_tooling import pgbackrest_oneoff as oneoff
from catalpa_tooling import pgbackrest_volume_config as vc
from catalpa_tooling.config import load_project_config
from catalpa_tooling.pgbackrest_db import (
    build_restore_offline_argv,
    run_bkp_db_stanza_create_flow,
    run_restore_offline,
)
from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env

FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = load_project_config(FIXTURES / "minimal_project")
RESOLVED = json.loads((FIXTURES / "compose_config_pgbackrest_secrets.json").read_text())
IMAGE = "registry.example/proj-db:v1"
KEY, SECRET = "AKIAEXAMPLEKEYVALUE", "example-secret-value-do-not-print"

WRITE = {
    "COMPOSE_PROJECT_NAME": "proj",
    "PGBR_S3_WRITE_BUCKET": "bkt",
    "PGBR_S3_WRITE_REGION": "sgp1",
    "PGBR_S3_WRITE_KEY": KEY,
    "PGBR_S3_WRITE_SECRET": SECRET,
    "PGBR_S3_WRITE_REPO_PATH": "/proj/prod",
    "PGBR_S3_WRITE_STANZA": "prod",
}


def opted_in_env(**extra: str) -> dict[str, str]:
    env = dict(WRITE)
    assert apply_pgbackrest_env(RESOLVED, env, db_service="db")
    env.update(extra)
    return env


class Recorder:
    """Stands in for ``run_cmd``: records argv and env, answers by a rule."""

    def __init__(self, answer=None) -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.answer = answer or (lambda argv: (0, "1\n", ""))

    def __call__(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append((argv, kwargs))
        rc, out, err = self.answer(argv)
        return subprocess.CompletedProcess(argv, rc, out, err)

    @property
    def argvs(self) -> list[list[str]]:
        return [a for a, _ in self.calls]


def helper_ok(argv):
    return (0, "1\n", "") if argv[-1] == "--version" else (0, "[]", "")


# --- the opt-in marker and the secret targets ---------------------------------------------------


def test_targets_come_from_the_resolved_compose_secrets() -> None:
    assert oneoff.compose_secret_targets(RESOLVED, "db") == (
        "/run/secrets/pgbackrest_s3_key",
        "/run/secrets/sec_secret",  # `target: sec_secret` is a name under /run/secrets
    )


def test_marker_carries_only_non_default_targets() -> None:
    env = opted_in_env()
    assert env[oneoff.OPT_IN_ENV] == "1"
    assert oneoff.KEY_FILE_ENV not in env
    assert env[oneoff.SECRET_FILE_ENV] == "/run/secrets/sec_secret"
    assert oneoff.env_file_flags(env) == ["--secret-file", "/run/secrets/sec_secret"]


def test_a_project_that_did_not_opt_in_has_no_marker() -> None:
    env = dict(WRITE)
    before = dict(env)
    assert apply_pgbackrest_env({"secrets": {}}, env) is False
    assert env == before and not oneoff.opted_in(env)


def test_targets_default_when_the_service_lists_nothing() -> None:
    resolved = {"secrets": RESOLVED["secrets"], "services": {"db": {}}}
    assert oneoff.compose_secret_targets(resolved, "db") == (
        oneoff.DEFAULT_KEY_FILE, oneoff.DEFAULT_SECRET_FILE)


# --- argv builders ------------------------------------------------------------------------------


def test_compose_run_argv_shape() -> None:
    argv = oneoff.compose_run_argv(["-f", "c.yaml"], "db", ["--secret-file", "/s"], ["pgbackrest", "info"])
    assert argv == [
        "docker", "compose", "-f", "c.yaml", "run", "--rm", "--no-deps", "-T", "--user", "root",
        "--entrypoint", oneoff.HELPER_PATH, "db",
        "--secret-file", "/s", "--user", "postgres", "--", "pgbackrest", "info",
    ]


def test_podman_run_argv_puts_root_after_the_unit_options_and_before_the_image() -> None:
    run_args = ["--user", "postgres", "--secret", "k,type=mount", "img:1"]
    argv = oneoff.podman_run_argv(run_args, [], ["pgbackrest", "info"])
    assert argv[:3] == ["podman", "run", "--rm"]
    assert argv.index("root") > argv.index("postgres")
    i = argv.index("img:1")
    assert argv[i - 4 : i + 1] == ["--user", "root", "--entrypoint", oneoff.HELPER_PATH, "img:1"]
    assert argv[argv.index("img:1") + 1 :] == ["--user", "postgres", "--", "pgbackrest", "info"]


@pytest.mark.parametrize("rc,out,ok", [(0, "1\n", True), (0, "2\n", False), (127, "", False), (0, "", False)])
def test_version_check(rc: int, out: str, ok: bool) -> None:
    assert oneoff.version_is_supported(rc, out) is ok
    assert oneoff.version_is_supported(rc, out.encode()) is ok


# --- the compose one-offs -----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_helper_cache():
    vc._HELPER_CHECKED.clear()
    yield
    vc._HELPER_CHECKED.clear()


def _everything_patched(rec: Recorder):
    return (
        patch.object(vc, "run_cmd", rec),
        patch.object(vc, "_image_platform", return_value="linux/amd64"),
    )


def assert_no_secret(rec: Recorder) -> None:
    for argv, kwargs in rec.calls:
        flat = " ".join(argv)
        assert KEY not in flat and SECRET not in flat
        env = kwargs.get("env") or {}
        # Process env may hold the secret *sources* (that is how compose reads them), but never
        # as a pgBackRest option variable, and never through argv.
        assert "PGBACKREST_REPO1_S3_KEY" not in env and "PGBACKREST_REPO1_S3_KEY_SECRET" not in env
        assert "pgbackrest_conf" not in flat  # no conf volume


def test_stanza_create_runs_through_the_helper_without_a_conf_volume() -> None:
    rec = Recorder(helper_ok)
    p1, p2 = _everything_patched(rec)
    with p1, p2, patch.object(vc, "_pgdata_has_control_file", return_value=True):
        rc = vc.run_pgbackrest_stanza_create(
            opted_in_env(), image=IMAGE, config=CONFIG, compose_file="compose.yaml"
        )
    assert rc == 0
    version, stanza = rec.argvs
    assert version[-4:] == ["--entrypoint", oneoff.HELPER_PATH, IMAGE, "--version"]
    assert stanza[:2] == ["docker", "compose"] and "run" in stanza
    assert stanza[stanza.index("--entrypoint") + 1] == oneoff.HELPER_PATH
    assert stanza[stanza.index("--") + 1 :] == ["pgbackrest", "--stanza=prod", "--no-online", "stanza-create"]
    assert ["--user", "postgres"] == stanza[stanza.index("--") - 2 : stanza.index("--")]
    assert ["--secret-file", "/run/secrets/sec_secret"] == stanza[stanza.index("--") - 4 : stanza.index("--") - 2]
    assert "--user" in stanza and stanza[stanza.index("--user") + 1] == "root"
    assert_no_secret(rec)


def test_stanza_create_for_a_project_that_did_not_opt_in_is_the_conf_volume_run() -> None:
    rec = Recorder(lambda argv: (0, "", ""))
    p1, p2 = _everything_patched(rec)
    with p1, p2, patch.object(vc, "_pgdata_has_control_file", return_value=True):
        assert vc.run_pgbackrest_stanza_create(dict(WRITE), image=IMAGE, config=CONFIG) == 0
    (argv,) = rec.argvs
    assert argv[:2] == ["docker", "run"] and "proj_pgbackrest_conf:/etc/pgbackrest/conf.d" in argv
    assert oneoff.HELPER_PATH not in argv


def test_stanza_create_stops_with_the_message_when_the_image_has_no_helper(capsys) -> None:
    rec = Recorder(lambda argv: (127, "", "exec: not found"))
    p1, p2 = _everything_patched(rec)
    with p1, p2, patch.object(vc, "_pgdata_has_control_file", return_value=True):
        rc = vc.run_pgbackrest_stanza_create(
            opted_in_env(), image=IMAGE, config=CONFIG, compose_file="compose.yaml"
        )
    err = capsys.readouterr().err
    assert rc == 1 and len(rec.argvs) == 1  # only the --version probe ran
    assert "docs/PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1" in err
    assert "slice 6" in err and IMAGE in err
    assert KEY not in err and SECRET not in err


def test_a_docker_failure_is_not_reported_as_a_missing_helper() -> None:
    rec = Recorder(lambda argv: (125, "", "Unable to find image"))
    p1, p2 = _everything_patched(rec)
    with p1, p2, pytest.raises(vc.PgbackrestProbeUnavailable):
        vc.require_pgbackrest_helper(opted_in_env(), image=IMAGE)


def test_helper_is_checked_once_per_image() -> None:
    rec = Recorder(helper_ok)
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        vc.require_pgbackrest_helper(opted_in_env(), image=IMAGE)
        vc.require_pgbackrest_helper(opted_in_env(), image=IMAGE)
    assert len(rec.argvs) == 1


def test_probe_uses_the_helper_and_parses_real_info_json() -> None:
    ok = '[{"backup": [], "name": "prod", "status": {"code": 0, "message": "ok"}}]'
    rec = Recorder(lambda argv: (0, "1\n", "") if argv[-1] == "--version" else (0, ok, ""))
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        assert vc.pgbackrest_stanza_exists_in_repo(
            opted_in_env(), image=IMAGE, config=CONFIG, compose_file="compose.yaml"
        )
    probe = rec.argvs[1]
    assert probe[probe.index("--") + 1 :] == ["pgbackrest", "--stanza=prod", "--output=json", "info"]
    assert rec.calls[1][1]["capture_output"] is True
    assert_no_secret(rec)


def test_probe_reads_an_error_status_as_not_healthy() -> None:
    # Captured from pgBackRest 2.60.1 by docs/pgbackrest-secret-conf/test-dk-one-offs.sh through the
    # helper (stdout, exit 0): a repository it cannot reach is a stanza with status.code 99 (#289).
    real = (FIXTURES / "pgbackrest_info_unreachable_repo.json").read_text()
    rec = Recorder(lambda argv: (0, "1\n", "") if argv[-1] == "--version" else (0, real, ""))
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        assert not vc.pgbackrest_stanza_exists_in_repo(
            opted_in_env(PGBR_S3_WRITE_STANZA="x"), image=IMAGE, config=CONFIG, compose_file="compose.yaml"
        )
    assert len(rec.argvs) == 2  # JSON answered: no text retry


def test_verify_runs_pgbackrest_version_through_the_helper() -> None:
    rec = Recorder(helper_ok)
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        rc = vc.run_pgbackrest_verify(opted_in_env(), image=IMAGE, compose_file="compose.yaml", config=CONFIG)
    assert rc == 0
    argv = rec.argvs[1]
    assert argv[argv.index("--") + 1 :] == ["pgbackrest", "version"]
    assert_no_secret(rec)


def test_verify_fails_when_the_helper_cannot_read_a_secret_file() -> None:
    # The helper exits 65 for a missing, empty or unreadable secret file.
    rec = Recorder(lambda argv: (0, "1\n", "") if argv[-1] == "--version" else (65, "", "missing"))
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        assert vc.run_pgbackrest_verify(
            opted_in_env(), image=IMAGE, compose_file="compose.yaml", config=CONFIG) == 65


def test_restore_argv_opted_in_and_not() -> None:
    env = opted_in_env(PGBR_LOG_LEVEL_CONSOLE="info")
    argv = build_restore_offline_argv(
        env, compose_file="compose.yaml", extra_pgbackrest_args=["--type=time", "--target=2026-01-01 00:00:00"]
    )
    assert argv[:8] == ["docker", "compose", "-f", "compose.yaml", "run", "--rm", "--no-deps", "-T"]
    assert argv[argv.index("--entrypoint") + 1] == oneoff.HELPER_PATH
    assert argv[argv.index("--") + 1 :] == [
        "pgbackrest", "--log-level-console=info", "--stanza=prod", "restore", "--delta",
        "--type=time", "--target=2026-01-01 00:00:00",
    ]  # no shell: each extra is one argument
    assert "/bin/sh" not in argv and KEY not in " ".join(argv)

    plain = build_restore_offline_argv(dict(WRITE), compose_file="compose.yaml")
    assert "/bin/sh" in plain and oneoff.HELPER_PATH not in plain  # unchanged


def test_restore_checks_the_helper_before_stopping_anything(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rec = Recorder(lambda argv: (127, "", ""))
    with (
        patch.object(vc, "run_cmd", rec),
        patch.object(vc, "_image_platform", return_value="linux/amd64"),
        patch.object(pg, "ensure_postgres_data_volume", return_value=0),
        patch.object(pg, "_compose_stop_db") as stop,
        patch.object(pg, "postgres_image_from_env", return_value=IMAGE),
    ):
        rc = run_restore_offline(
            opted_in_env(), compose_file="compose.yaml", env_name="staging", skip_confirm=True, config=CONFIG
        )
    assert rc == 1
    stop.assert_not_called()
    assert "pgbackrest-secret-conf" in capsys.readouterr().err


# --- no conf volume work for an opted-in project ------------------------------------------------


def test_materialize_configs_does_nothing_and_says_so(capsys) -> None:
    rec = Recorder()
    with patch.object(vc, "run_cmd", rec):
        assert vc.materialize_configs(opted_in_env(), config=CONFIG, postgres_image=IMAGE) == 0
    assert rec.calls == []
    assert "not used" in capsys.readouterr().err


def test_materialize_configs_still_reports_a_credential_conflict(capsys) -> None:
    env = opted_in_env(PGBR_S3_READ_BUCKET="b")
    env.update({"PGBR_S3_READ_KEY": "x", "PGBR_S3_READ_SECRET": "y", "PGBR_S3_READ_REGION": "r",
                "PGBR_S3_READ_REPO_PATH": "/p", "PGBR_S3_READ_STANZA": "s"})
    with patch.object(vc, "run_cmd", Recorder()):
        assert vc.materialize_configs(env, config=CONFIG, postgres_image=IMAGE) == 1


def test_ensure_conf_before_restore_and_status_skip_the_volume(capsys) -> None:
    rec = Recorder()
    with patch.object(vc, "run_cmd", rec):
        assert vc.ensure_pgbackrest_conf_before_restore(opted_in_env(), config=CONFIG) == 0
        assert "not used" in vc.describe_pgbackrest_conf_status(opted_in_env(), config=CONFIG)
    assert rec.calls == []


def test_stanza_create_flow_materializes_nothing_and_goes_through_the_helper() -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rec = Recorder(lambda argv: (0, "1\n", "") if argv[-1] == "--version" else (0, "[]", ""))
    with (
        patch.object(vc, "run_cmd", rec),
        patch.object(vc, "_image_platform", return_value="linux/amd64"),
        patch.object(vc, "_pgdata_has_control_file", return_value=True),
        patch.object(pg, "_pgdata_has_control_file", return_value=True),
        patch.object(pg, "materialize_configs") as mat,
        patch.object(pg, "pgbackrest_managed_conf_materialized") as managed,
    ):
        rc = run_bkp_db_stanza_create_flow("compose.yaml", opted_in_env(), image=IMAGE, config=CONFIG)
    assert rc == 0
    mat.assert_not_called()
    managed.assert_not_called()
    stanza_calls = [a for a in rec.argvs if a[-1] == "stanza-create"]
    assert len(stanza_calls) == 1 and oneoff.HELPER_PATH in stanza_calls[0]
    assert_no_secret(rec)


def test_stanza_create_flow_for_a_missing_helper_stops_with_1(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rec = Recorder(lambda argv: (127, "", ""))
    with (
        patch.object(vc, "run_cmd", rec),
        patch.object(vc, "_image_platform", return_value="linux/amd64"),
        patch.object(pg, "materialize_configs"),
    ):
        rc = run_bkp_db_stanza_create_flow("compose.yaml", opted_in_env(), image=IMAGE, config=CONFIG)
    assert rc == 1 and "pgbackrest-secret-conf" in capsys.readouterr().err
