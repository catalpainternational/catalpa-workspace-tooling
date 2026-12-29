"""#149 slice 2a: one-off containers get pgBackRest's S3 credentials through pgbackrest-secret-conf.

The compose config fixture is the real output of ``docker compose config --no-interpolate
--format json`` (Compose 5.6.0) for a db service with one secret at the default target and one with
a relative ``target:`` and a ``mode``: a short-form entry comes back with its target filled in.
"""

from __future__ import annotations

import itertools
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
def _no_image_label_lookup(monkeypatch):
    """These tests count the one-offs; the label lookup has its own, test_db_image_label.py."""
    monkeypatch.setattr(vc, "_compose_service_image", lambda *a: "")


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
    # The check runs in the db service's own container, not in a guess at its image.
    assert version[:2] == ["docker", "compose"] and "run" in version
    assert version[-3:] == [oneoff.HELPER_PATH, "db", "--version"]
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
    assert "slice 6" in err and "`db` service" in err
    assert KEY not in err and SECRET not in err


def require(env=None, **kw):
    return vc.require_pgbackrest_helper(env or opted_in_env(), compose_file="compose.yaml", config=CONFIG, **kw)


@pytest.mark.parametrize("rc", [1, 125, 255])
def test_a_check_that_could_not_run_is_not_a_missing_helper(rc: int) -> None:
    # 1: unreachable daemon or ssh host; 125: image missing or not pullable; 255: ssh.
    rec = Recorder(lambda argv: (rc, "", "Cannot connect to the Docker daemon"))
    p1, p2 = _everything_patched(rec)
    with p1, p2, pytest.raises(vc.PgbackrestProbeUnavailable, match="Cannot connect") as exc:
        require()
    assert "remove the two secrets" not in str(exc.value)


REAL_NO_ENTRYPOINT = (FIXTURES / "compose_run_missing_entrypoint.stderr").read_text()


@pytest.mark.parametrize("rc,out,err", [
    (127, "", ""), (126, "", ""), (0, "2\n", ""), (0, "", ""),
    # `docker compose run` (Compose 5.6.0, captured): exit 1 and the runtime's exec error.
    (1, "", REAL_NO_ENTRYPOINT),
])
def test_only_127_126_other_output_or_the_exec_error_is_a_missing_helper(rc: int, out: str, err: str) -> None:
    rec = Recorder(lambda argv: (rc, out, err))
    p1, p2 = _everything_patched(rec)
    with p1, p2, pytest.raises(vc.PgbackrestHelperMissing):
        require()


def test_helper_is_checked_once_per_service() -> None:
    rec = Recorder(helper_ok)
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        require()
        require()
    assert len(rec.argvs) == 1


@pytest.mark.parametrize("fn", ["verify", "stanza_create", "probe"])
def test_an_unpullable_image_gives_a_message_not_a_traceback(fn: str, capsys) -> None:
    rec = Recorder(lambda argv: (125, "", "pull access denied"))
    p1, p2 = _everything_patched(rec)
    env = opted_in_env()
    with p1, p2, patch.object(vc, "_pgdata_has_control_file", return_value=True):
        if fn == "verify":
            rc = vc.run_pgbackrest_verify(env, image=IMAGE, compose_file="compose.yaml", config=CONFIG)
        elif fn == "stanza_create":
            rc = vc.run_pgbackrest_stanza_create(env, image=IMAGE, config=CONFIG, compose_file="compose.yaml")
        else:
            rc = None
            with pytest.raises(vc.HELPER_CHECK_ERRORS):  # the flow catches this (tested below)
                vc.pgbackrest_stanza_exists_in_repo(env, image=IMAGE, config=CONFIG, compose_file="compose.yaml")
    if rc is not None:
        assert rc == 1 and "pull access denied" in capsys.readouterr().err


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
    # Real pgBackRest 2.60.1 output through the helper (stdout, exit 0), as printed by
    # images/db/tests/dk-one-offs.sh and copied here by hand: a repository it
    # cannot reach is a stanza with status.code 99 (#289).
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


# --- modes: the helper is for write mode only ---------------------------------------------------

READ = {
    "COMPOSE_PROJECT_NAME": "proj",
    "PGBR_S3_READ_BUCKET": "bkt", "PGBR_S3_READ_REGION": "sgp1", "PGBR_S3_READ_KEY": KEY,
    "PGBR_S3_READ_SECRET": SECRET, "PGBR_S3_READ_REPO_PATH": "/proj/prod", "PGBR_S3_READ_STANZA": "prod",
}


def opted_in_read_env() -> dict[str, str]:
    env = dict(READ)
    assert apply_pgbackrest_env(RESOLVED, env)  # marker set, whatever the credentials
    return env


def opted_in_none_env() -> dict[str, str]:
    env = {"COMPOSE_PROJECT_NAME": "proj", "PGBR_STANZA": "prod"}
    assert apply_pgbackrest_env(RESOLVED, env)
    return env


@pytest.mark.parametrize("env,expected", [
    (lambda: opted_in_env(), True),
    (lambda: opted_in_read_env(), False),
    (lambda: opted_in_none_env(), False),
    (lambda: {**opted_in_env(), **READ}, False),  # WRITE and READ both: a conflict, not write mode
    (lambda: dict(WRITE), False),  # write mode, not opted in
])
def test_uses_helper_is_opted_in_and_write_mode(env, expected: bool) -> None:
    assert oneoff.uses_helper(env()) is expected


def test_read_mode_opted_in_has_no_conf_volume_work() -> None:
    env = opted_in_read_env()
    rec = Recorder()
    with patch.object(vc, "run_cmd", rec):
        assert vc.materialize_configs(env, config=CONFIG, postgres_image=IMAGE) == 0
        assert vc.ensure_pgbackrest_conf_before_restore(env, config=CONFIG) == 0
        status = vc.describe_pgbackrest_conf_status(env, config=CONFIG)
    assert rec.calls == []
    assert "PGBACKREST_* variables" in status and "not through a conf volume" in status


def test_read_mode_not_opted_in_keeps_the_conf_volume_path() -> None:
    env = dict(READ)
    assert not oneoff.uses_read_variables(env)
    rec = Recorder(lambda a: (1, "", ""))
    with patch.object(vc, "run_cmd", rec), patch.object(vc, "_image_platform", return_value="linux/amd64"):
        assert vc.materialize_configs(env, config=CONFIG, postgres_image=IMAGE) == 1
    assert rec.calls, "a project that did not opt in still writes the conf volume"
    assert "/bin/sh" in build_restore_offline_argv(env, compose_file="compose.yaml")


def test_read_mode_missing_a_setting_stops_before_db_is_stopped(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    env = opted_in_read_env()
    del env["PGBR_S3_READ_BUCKET"]
    stack, m = _restore_patches(pg, responds=True)
    with stack, patch.object(pg, "ensure_pgbackrest_conf_before_restore", wraps=vc.ensure_pgbackrest_conf_before_restore):
        rc = run_restore_offline(env, compose_file="compose.yaml", env_name="dev", skip_confirm=True, config=CONFIG)
    assert rc == 1 and "BUCKET" in capsys.readouterr().err
    m["stop"].assert_not_called()
    assert m["argv"] == []


READ_NAMES = [
    "PGBACKREST_ARCHIVE_ASYNC", "PGBACKREST_COMPRESS_LEVEL", "PGBACKREST_PG1_PATH", "PGBACKREST_PROCESS_MAX",
    "PGBACKREST_REPO1_BLOCK", "PGBACKREST_REPO1_BUNDLE", "PGBACKREST_REPO1_PATH",
    "PGBACKREST_REPO1_RETENTION_FULL", "PGBACKREST_REPO1_RETENTION_FULL_TYPE", "PGBACKREST_REPO1_S3_BUCKET",
    "PGBACKREST_REPO1_S3_KEY", "PGBACKREST_REPO1_S3_KEY_SECRET", "PGBACKREST_REPO1_S3_REGION",
    "PGBACKREST_REPO1_TYPE", "PGBACKREST_STANZA",
]


def test_read_mode_argv_names_every_variable_bare_and_holds_no_value() -> None:
    from catalpa_tooling.pgbackrest_db import read_one_off_env

    env = opted_in_read_env()
    env["PGBR_LOG_LEVEL_CONSOLE"] = "detail"
    argv = build_restore_offline_argv(
        env, compose_file="compose.yaml", extra_pgbackrest_args=["--type=immediate", "--target-action=promote"],
        config=CONFIG,
    )
    assert argv[:9] == ["docker", "compose", "-f", "compose.yaml", "run", "-T", "--rm", "--no-deps", "-u"]
    assert argv[9] == "postgres"
    es = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
    assert es == READ_NAMES and all("=" not in e for e in es)  # bare NAME only, secrets included
    assert argv[argv.index("--entrypoint") + 1] == "pgbackrest"
    tail = argv[argv.index("pgbackrest") + 1 :]
    assert tail == ["db", "--log-level-console=detail", "--stanza=prod", "restore", "--delta",
                    "--type=immediate", "--target-action=promote"]
    flat = " ".join(argv)
    assert KEY not in flat and SECRET not in flat and "-v " not in flat and "pgbackrest_conf" not in flat
    assert "/bin/sh" not in argv and oneoff.HELPER_PATH not in argv
    # The values are in the environment dict dk gives compose, and the secrets are READ's.
    values = read_one_off_env(env, CONFIG)
    assert sorted(values) == READ_NAMES
    assert values["PGBACKREST_REPO1_S3_KEY"] == KEY and values["PGBACKREST_REPO1_S3_KEY_SECRET"] == SECRET
    assert values["PGBACKREST_STANZA"] == "prod" and values["PGBACKREST_REPO1_TYPE"] == "s3"
    assert values["PGBACKREST_PG1_PATH"] == CONFIG.ops.pgbackrest.pg1_path


def test_read_mode_optional_settings_appear_only_when_set() -> None:
    from catalpa_tooling.pgbackrest_db import read_one_off_env

    env = opted_in_read_env()
    env.update({"PGBR_S3_READ_ENDPOINT": "s3.example:443", "PGBR_S3_READ_URI_STYLE": "path",
                "PGBR_S3_READ_VERIFY_TLS": "n"})
    names = set(read_one_off_env(env))
    assert {"PGBACKREST_REPO1_S3_ENDPOINT", "PGBACKREST_REPO1_S3_URI_STYLE",
            "PGBACKREST_REPO1_STORAGE_VERIFY_TLS"} <= names
    assert "PGBACKREST_REPO1_S3_ENDPOINT" not in read_one_off_env(opted_in_read_env())


def _restore_patches(pg, *, responds=False, restore_rc=0):
    """Everything around ``run_restore_offline`` that would touch docker."""
    from contextlib import ExitStack

    stack = ExitStack()
    m = {}
    m["stop"] = stack.enter_context(patch.object(pg, "_compose_stop_db", return_value=0))
    m["up"] = stack.enter_context(patch.object(pg, "_compose_up_db", return_value=0))
    m["wait"] = stack.enter_context(patch.object(pg, "wait_db_logs_for_recovery_ready", return_value=(True, "")))
    m["responds"] = stack.enter_context(patch.object(pg, "db_service_responds", side_effect=itertools.chain([responds], itertools.repeat(False))))
    m["vol"] = stack.enter_context(patch.object(pg, "ensure_postgres_data_volume", return_value=0))
    m["conf"] = stack.enter_context(patch.object(pg, "ensure_pgbackrest_conf_before_restore", return_value=0))
    m["helper"] = stack.enter_context(patch.object(pg, "require_pgbackrest_helper"))
    m["argv"] = []

    def fake_run(argv, **kw):
        m["argv"].append(list(argv))
        return subprocess.CompletedProcess(argv, restore_rc)

    stack.enter_context(patch.object(pg, "run_interruptible", fake_run))
    stack.enter_context(patch.object(pg, "compose_dash_f_args", return_value=["-f", "compose.yaml"]))
    return stack, m


def test_restore_opted_in_read_mode_passes_variables_not_a_conf_volume(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    stack, m = _restore_patches(pg, responds=True)
    seen_env: list = []
    with stack, patch.object(pg, "ensure_pgbackrest_conf_before_restore", wraps=vc.ensure_pgbackrest_conf_before_restore):
        orig = pg.run_interruptible

        def spy(argv, **kw):
            seen_env.append(kw.get("env"))
            return orig(argv, **kw)

        with patch.object(pg, "run_interruptible", spy):
            rc = run_restore_offline(
                opted_in_read_env(), compose_file="compose.yaml", env_name="dev", skip_confirm=True, config=CONFIG
            )
    assert rc == 0
    m["helper"].assert_not_called()
    argv = m["argv"][0]
    assert "--entrypoint" in argv and argv[argv.index("--entrypoint") + 1] == "pgbackrest"
    env = seen_env[0]
    assert env["PGBACKREST_REPO1_S3_KEY"] == KEY and env["PGBACKREST_REPO1_S3_KEY_SECRET"] == SECRET
    err = capsys.readouterr().err
    assert "PGBACKREST_* variables" in err and KEY not in err and SECRET not in err
    assert m["stop"].call_count == 1  # db was running: stopped once, after the argv was valid


def test_read_mode_dry_run_prints_names_only(minimal_project, capsys) -> None:
    from catalpa_tooling.pgbackrest_db import plan_restore_offline

    rc = plan_restore_offline(
        opted_in_read_env(), compose_file="compose.yaml", env_name="reader", config=minimal_project,
        extra_pgbackrest_args=["--type=immediate"],
    )
    err = capsys.readouterr().err
    assert rc == 0 and "pgBackRest mode: read" in err
    assert "-e PGBACKREST_REPO1_S3_KEY_SECRET " in err  # the name, bare
    assert "by name only" in err and "not through a conf volume" in err
    assert KEY not in err and SECRET not in err and "sync pgBackRest config" not in err


def test_read_mode_conflict_and_mode_none_keep_their_refusals(capsys) -> None:
    both = {**opted_in_env(), **READ}
    assert vc.ensure_pgbackrest_conf_before_restore(both, config=CONFIG) == 1
    assert vc.materialize_configs(both, config=CONFIG, postgres_image=IMAGE) == 1
    assert not oneoff.uses_read_variables(both) and not oneoff.uses_read_variables(opted_in_none_env())


def test_read_mode_verify_runs_version_without_a_volume() -> None:
    rec = Recorder(lambda a: (0, "", ""))
    with patch.object(vc, "run_cmd", rec):
        assert vc.run_pgbackrest_verify(opted_in_read_env(), image=IMAGE, config=CONFIG) == 0
    argv = rec.argvs[0]
    assert argv[:2] == ["docker", "run"] and "-v" not in argv and argv[-1] == "version"


def test_write_mode_and_not_opted_in_are_unchanged_by_the_read_path() -> None:
    assert build_restore_offline_argv(opted_in_env(), compose_file="c.yaml")[-3:-2] != ["pgbackrest"]
    assert oneoff.HELPER_PATH in build_restore_offline_argv(opted_in_env(), compose_file="c.yaml")
    assert "/bin/sh" in build_restore_offline_argv(dict(WRITE), compose_file="c.yaml")


def test_restore_opted_in_mode_none_stops_before_touching_db(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    stack, m = _restore_patches(pg, responds=True)
    with stack, patch.object(pg, "ensure_pgbackrest_conf_before_restore", wraps=vc.ensure_pgbackrest_conf_before_restore):
        rc = run_restore_offline(
            opted_in_none_env(), compose_file="compose.yaml", env_name="dev", skip_confirm=True, config=CONFIG
        )
    assert rc == 1
    assert "pgBackRest config is not on the deploy host" in capsys.readouterr().err
    m["stop"].assert_not_called()
    m["helper"].assert_not_called()
    assert m["argv"] == []


def test_restore_opted_in_write_mode_uses_the_helper_and_the_configured_service() -> None:
    from types import SimpleNamespace

    from catalpa_tooling import pgbackrest_db as pg

    config = SimpleNamespace(
        has_stack=True, stack_service=lambda role: "postgres", has_metabase_fetch=lambda: False
    )
    stack, m = _restore_patches(pg, responds=True)
    with stack, patch.object(pg, "run_post_db_restore_manage_commands", return_value=0), patch(
        "catalpa_tooling.storage_config.volume_bind_kwargs", return_value={}
    ):
        rc = run_restore_offline(
            opted_in_env(), compose_file="compose.yaml", env_name="staging", skip_confirm=True, config=config
        )
    assert rc == 0
    m["helper"].assert_called_once()
    argv = m["argv"][0]
    assert oneoff.HELPER_PATH in argv and "/bin/sh" not in argv
    assert argv[argv.index(oneoff.HELPER_PATH) + 1] == "postgres"  # the real service, not "db"
    # stop, running-check, up and the recovery wait all use the configured service
    assert m["stop"].call_args.args[2] == "postgres"
    assert all(c.args[2] == "postgres" for c in m["responds"].call_args_list)
    assert len(m["responds"].call_args_list) == 2
    assert m["up"].call_args.kwargs["service"] == "postgres"
    assert m["wait"].call_args.kwargs["service"] == "postgres"


def test_a_helper_failure_after_db_was_stopped_says_so(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    stack, m = _restore_patches(pg, responds=True, restore_rc=65)
    with stack:
        rc = run_restore_offline(
            opted_in_env(), compose_file="compose.yaml", env_name="staging", skip_confirm=True, config=CONFIG
        )
    err = capsys.readouterr().err
    assert rc == 65 and "pgBackRest: restore failed." in err
    assert "exited 65" in err and "secret file is missing, empty or unreadable" in err
    assert "still stopped" in err and "docker compose up -d db" in err


def test_restore_checks_for_a_helper_check_that_could_not_run(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    stack, m = _restore_patches(pg, responds=True)
    m["helper"].side_effect = vc.PgbackrestProbeUnavailable("could not check: exit 1")
    with stack:
        rc = run_restore_offline(
            opted_in_env(), compose_file="compose.yaml", env_name="staging", skip_confirm=True, config=CONFIG
        )
    assert rc == 1 and "could not check" in capsys.readouterr().err
    m["stop"].assert_not_called()


def test_one_off_cleanup_follows_the_configured_service() -> None:
    from catalpa_tooling import pgbackrest_db as pg

    assert "label=com.docker.compose.service=postgres" in pg._oneoff_db_container_filters({}, "postgres")
    rec = Recorder(lambda argv: (0, "", ""))
    with patch.object(pg, "run_cmd", rec):
        pg._list_oneoff_db_container_ids({"COMPOSE_PROJECT_NAME": "proj"}, "postgres")
    assert any("name=proj-postgres-run-" in a for a in rec.argvs[-1])


def test_probe_shows_the_helper_stderr_when_it_exits_65(capsys) -> None:
    rec = Recorder(lambda argv: (0, "1\n", "") if argv[-1] == "--version" else (65, "", "secret file /x is missing"))
    p1, p2 = _everything_patched(rec)
    with p1, p2:
        assert not vc.pgbackrest_stanza_exists_in_repo(
            opted_in_env(), image=IMAGE, config=CONFIG, compose_file="compose.yaml")
    err = capsys.readouterr().err
    assert "exited 65" in err and "secret file /x is missing" in err


# --- the compose config could not be read; stale markers --------------------------------------


def test_an_unreadable_compose_config_warns_and_is_not_silent(tmp_path, capsys) -> None:
    from types import SimpleNamespace

    from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env_from_compose

    env = dict(WRITE)
    with patch("catalpa_tooling.run_cmd.run", return_value=subprocess.CompletedProcess([], 1, "", "boom")):
        assert apply_pgbackrest_env_from_compose(SimpleNamespace(repo_root=tmp_path), "c.yaml", env) is False
    assert "NOT opted in" in capsys.readouterr().err


def test_a_stale_marker_from_the_environment_cannot_force_the_helper_path() -> None:
    env = {**WRITE, oneoff.OPT_IN_ENV: "1", oneoff.KEY_FILE_ENV: "/x", oneoff.SECRET_FILE_ENV: "/y"}
    assert apply_pgbackrest_env({"secrets": {}}, env) is False
    assert not any(k.startswith("DK_PGBACKREST_") for k in env)
    assert not oneoff.uses_helper(env)


# --- the dry run writes nothing; the real run adds the TLS override ------------------------------


def test_dry_run_writes_no_tls_override_and_the_real_argv_includes_it(minimal_project, tmp_path, monkeypatch) -> None:
    from catalpa_tooling.dc_backup import hosts as dht

    monkeypatch.setattr(dht, "local_proxy_data_dir", lambda: tmp_path)
    env = opted_in_env(DOCKER_ADD_HOST="s3.backup.internal:203.0.113.28")
    overrides = tmp_path / "overrides"

    dry = build_restore_offline_argv(
        env, compose_file="compose.yaml", config=minimal_project, env_name="prod", dry_run=True)
    assert not overrides.exists()
    assert dry[2:4] == ["-f", "compose.yaml"] and dry[4] == "run"

    real = build_restore_offline_argv(
        env, compose_file="compose.yaml", config=minimal_project, env_name="prod")
    written = list(overrides.glob("*dc-backup-tls.yaml"))
    assert len(written) == 1
    assert ["-f", str(written[0].resolve())] == real[4:6] and real[6] == "run"
    assert "s3.backup.internal:203.0.113.28" in written[0].read_text()


def test_plan_restore_offline_dry_run_writes_nothing(minimal_project, tmp_path, monkeypatch, capsys) -> None:
    from catalpa_tooling.dc_backup import hosts as dht
    from catalpa_tooling.pgbackrest_db import plan_restore_offline

    monkeypatch.setattr(dht, "local_proxy_data_dir", lambda: tmp_path)
    env = opted_in_env(DOCKER_ADD_HOST="s3.backup.internal:203.0.113.28")
    assert plan_restore_offline(env, compose_file="compose.yaml", env_name="prod", config=minimal_project) == 0
    err = capsys.readouterr().err
    assert not (tmp_path / "overrides").exists()
    assert "pgbackrest-secret-conf" in err and "sync pgBackRest config" not in err
    assert KEY not in err and SECRET not in err


def test_probe_error_is_caught_by_the_stanza_flow(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rec = Recorder(lambda argv: (1, "", "Cannot connect to the Docker daemon"))
    with (
        patch.object(vc, "run_cmd", rec),
        patch.object(pg, "materialize_configs"),
    ):
        rc = run_bkp_db_stanza_create_flow("compose.yaml", opted_in_env(), image=IMAGE, config=CONFIG)
    assert rc == 1 and "Cannot connect" in capsys.readouterr().err


# --- read mode: the WAL is replayed in a one-off, so `db` never holds the read settings --------------------


def _run_read_restore(pg, *, replay_rc=0, restore_rc=0, extras=None, wait=(True, "")):
    """Run a read-mode restore with docker patched out; return (rc, mocks, calls) where calls is the
    ordered list of ('run', argv, env) / ('up', env) / ('wait',)."""
    stack, m = _restore_patches(pg, responds=True)
    calls: list = []
    rcs = iter([restore_rc, replay_rc])

    def fake_run(argv, **kw):
        calls.append(("run", list(argv), kw.get("env")))
        return subprocess.CompletedProcess(argv, next(rcs))

    def fake_up(compose_file, env, **kw):
        calls.append(("up", pg._merged_process_env(env), kw))
        return 0

    with stack, patch.object(pg, "ensure_pgbackrest_conf_before_restore", return_value=0), \
         patch.object(pg, "run_interruptible", fake_run), patch.object(pg, "_compose_up_db", fake_up), \
         patch.object(pg, "wait_db_logs_for_recovery_ready", lambda *a, **k: calls.append(("wait",)) or wait):
        rc = run_restore_offline(
            opted_in_read_env(), compose_file="compose.yaml", env_name="reader", skip_confirm=True,
            config=CONFIG, extra_pgbackrest_args=extras or [],
        )
    return rc, m, calls


def test_replay_argv_is_bare_names_with_sh_and_no_value(minimal_project) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    argv = pg.build_restore_replay_argv(opted_in_read_env(), compose_file="compose.yaml", config=minimal_project, dry_run=True)
    assert argv[:2] == ["docker", "compose"] and "-u" in argv and argv[argv.index("-u") + 1] == "postgres"
    assert argv[argv.index("--entrypoint") + 1] == "sh" and "-c" in argv
    names = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
    assert "PGBACKREST_REPO1_S3_KEY" in names and "PGBACKREST_PG1_PATH" in names
    assert all("=" not in n for n in names)
    assert KEY not in " ".join(argv) and SECRET not in " ".join(argv)
    script = argv[-1]
    assert "pg_ctl" in script and "pg_is_in_recovery()" in script and "archive_mode=off" in script
    # not read mode / not opted in: no replay
    assert pg.build_restore_replay_argv(opted_in_env(), compose_file="c.yaml") is None


def test_replay_script_is_shared_with_the_quadlet_restore() -> None:
    import inspect

    from catalpa_tooling.fcos import backend

    assert "oneoff.replay_wal_script" in inspect.getsource(backend)


def test_read_restore_order_is_restore_replay_then_one_normal_recreate(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rc, m, calls = _run_read_restore(pg, extras=["--type=immediate"])
    assert rc == 0
    kinds = [c[0] for c in calls]
    assert kinds == ["run", "run", "up", "wait"]  # db is only started after the replay succeeded
    restore, replay = calls[0][1], calls[1][1]
    assert restore[restore.index("--entrypoint") + 1] == "pgbackrest" and "restore" in restore
    assert replay[replay.index("--entrypoint") + 1] == "sh"
    assert "--target-action=promote" in restore  # added for a --type without a target action
    up_env = calls[2][1]
    assert calls[2][2].get("force_recreate") and "extra_env" not in calls[2][2]
    # the recreate holds no read settings as db variables, and the write secret sources stay empty
    assert not [k for k in up_env if k.startswith("PGBACKREST_REPO1_S3_KEY")]
    assert up_env.get("PGBR_S3_WRITE_KEY", "") == "" and up_env.get("PGBR_S3_WRITE_SECRET", "") == ""
    err = capsys.readouterr().err
    assert KEY not in err and SECRET not in err


def test_read_restore_both_runs_get_values_in_env_only() -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rc, m, calls = _run_read_restore(pg)
    for kind, argv, env in calls[:2]:
        assert KEY not in " ".join(argv) and SECRET not in " ".join(argv)
        assert env["PGBACKREST_REPO1_S3_KEY"] == KEY and env["PGBACKREST_REPO1_S3_KEY_SECRET"] == SECRET


def test_read_restore_replay_failure_does_not_start_db_and_says_the_state(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rc, m, calls = _run_read_restore(pg, replay_rc=1)
    err = capsys.readouterr().err
    assert rc == 1 and [c[0] for c in calls] == ["run", "run"]
    assert "restored but not recovered" in err and "was not started" in err and "No credentials were left" in err
    assert "dk reader db restore" in err and KEY not in err and SECRET not in err


def test_read_restore_ctrl_c_during_replay_leaves_db_stopped(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    rc, m, calls = _run_read_restore(pg, replay_rc=130)
    assert rc == 130 and "up" not in [c[0] for c in calls]
    assert "cancelled" in capsys.readouterr().err


def test_read_restore_target_action_pause_and_type_none_are_refused_before_db_stops(capsys) -> None:
    from catalpa_tooling import pgbackrest_db as pg

    for bad in ("--target-action=pause", "--target-action=shutdown", "--type=none"):
        rc, m, calls = _run_read_restore(pg, extras=[bad])
        assert rc == 1 and not calls and m["stop"].call_count == 0
        assert bad in capsys.readouterr().err


def test_read_restore_keeps_an_explicit_promote_and_adds_none_without_type() -> None:
    from catalpa_tooling.pgbackrest_db import read_restore_extras

    assert read_restore_extras(["--type=immediate", "--target-action=promote"]) == ["--type=immediate", "--target-action=promote"]
    assert read_restore_extras([]) == []
    assert read_restore_extras(["--type=time", "--target=2026-01-01"])[-1] == "--target-action=promote"


def test_write_mode_restore_has_no_replay_and_one_recreate() -> None:
    from catalpa_tooling import pgbackrest_db as pg

    stack, m = _restore_patches(pg)
    with stack, patch.object(pg, "ensure_pgbackrest_conf_before_restore", return_value=0):
        rc = run_restore_offline(opted_in_env(), compose_file="compose.yaml", env_name="dev", skip_confirm=True, config=CONFIG)
    assert rc == 0 and m["up"].call_count == 1 and len(m["argv"]) == 1


def test_read_dry_run_prints_the_replay_without_values(minimal_project, capsys) -> None:
    from catalpa_tooling.pgbackrest_db import plan_restore_offline

    plan_restore_offline(opted_in_read_env(), compose_file="compose.yaml", env_name="reader", config=minimal_project)
    err = capsys.readouterr().err
    assert "WAL replay" in err and "--entrypoint sh" in err and KEY not in err and SECRET not in err
