"""#300: a rendered env's `up` creates a missing pgBackRest stanza, so a fresh `db` stops restarting."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from catalpa_tooling import pgbackrest_db
from catalpa_tooling.compose_backups import stanza_after_up
from catalpa_tooling.env_handlers import _brings_up_db

_CB = "catalpa_tooling.compose_backups"


def _backend() -> MagicMock:
    b = MagicMock()
    b.env = {"COMPOSE_PROJECT_NAME": "p"}
    b.env_name = "dev"
    b.ctx.compose_file = "compose.yml"
    return b


@pytest.mark.parametrize(
    "args, expected",
    [
        (["up", "-d"], True),
        (["up", "-d", "--build"], True),
        (["up", "-d", "db"], True),
        (["up", "-d", "web"], False),
        (["up", "-d", "--timeout", "30"], True),
        (["up", "-d", "-t", "30"], True),
        (["up", "-d", "--timeout=30"], True),
        (["up", "-d", "--scale", "web=2"], True),
        (["up", "-d", "--scale=web=2"], True),
        (["up", "--wait-timeout", "60", "db"], True),
        (["up", "-d", "--scale", "web=2", "web"], False),
        (["down"], False),
        (["logs", "db"], False),
        ([], False),
    ],
)
def test_brings_up_db(args: list[str], expected: bool) -> None:
    config = SimpleNamespace(stack_service=lambda name: "db")
    assert _brings_up_db(args, config) is expected  # type: ignore[arg-type]


@patch("catalpa_tooling.pgbackrest_db.run_bkp_db_stanza_create_flow", return_value=0)
@patch("catalpa_tooling.pgbackrest_volume_config.postgres_image_from_env", return_value="img")
@patch("catalpa_tooling.pgbackrest_volume_config.stanza_create_allowed", return_value=True)
@patch(f"{_CB}.pgbackrest_restore_configured", return_value=True)
def test_creates_stanza_in_write_mode(_cfg, _allowed, _img, flow) -> None:
    stanza_after_up(_backend())
    flow.assert_called_once()
    assert flow.call_args.kwargs["dk_env_name"] == "dev"


@patch("catalpa_tooling.pgbackrest_db.run_bkp_db_stanza_create_flow")
@patch("catalpa_tooling.pgbackrest_volume_config.stanza_create_allowed", return_value=False)
@patch(f"{_CB}.pgbackrest_restore_configured", return_value=True)
def test_read_mode_never_creates(_cfg, _allowed, flow) -> None:
    stanza_after_up(_backend())
    flow.assert_not_called()


@patch("catalpa_tooling.pgbackrest_db.run_bkp_db_stanza_create_flow")
@patch(f"{_CB}.pgbackrest_restore_configured", return_value=False)
def test_no_backup_config_is_a_noop(_cfg, flow) -> None:
    stanza_after_up(_backend())
    flow.assert_not_called()


@pytest.mark.parametrize("failure", [{"return_value": 1}, {"side_effect": RuntimeError("boom")}])
def test_failure_warns_and_names_the_manual_command(failure, capsys) -> None:
    with (
        patch("catalpa_tooling.pgbackrest_db.run_bkp_db_stanza_create_flow", **failure),
        patch("catalpa_tooling.pgbackrest_volume_config.postgres_image_from_env", return_value="img"),
        patch("catalpa_tooling.pgbackrest_volume_config.stanza_create_allowed", return_value=True),
        patch(f"{_CB}.pgbackrest_restore_configured", return_value=True),
    ):
        stanza_after_up(_backend())  # must not raise
    assert "dk dev db configure stanza-create" in capsys.readouterr().err


class _Clock:
    """A fake wall clock: `sleep` advances `monotonic`."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps = 0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.sleeps += 1
        self.now += secs


def _flow(control, state, *, start_db=True, clock=None):
    clock = clock or _Clock()
    with (
        patch("catalpa_tooling.pgbackrest_db.time.sleep", clock.sleep),
        patch("catalpa_tooling.pgbackrest_db.time.monotonic", clock.monotonic),
        patch("catalpa_tooling.pgbackrest_db.run_pgbackrest_stanza_create", return_value=0) as stanza,
        patch("catalpa_tooling.pgbackrest_db.ensure_db_service_running", return_value=0) as ensure,
        patch("catalpa_tooling.pgbackrest_db._pgdata_has_control_file", side_effect=control),
        patch("catalpa_tooling.pgbackrest_db._db_container_state", side_effect=state),
        patch("catalpa_tooling.pgbackrest_db.pgbackrest_stanza_exists_in_repo", return_value=False),
        patch("catalpa_tooling.pgbackrest_db.pgbackrest_managed_conf_materialized", return_value=True),
    ):
        rc = pgbackrest_db.run_bkp_db_stanza_create_flow(
            "c.yml", {"COMPOSE_PROJECT_NAME": "p"}, image="i", start_db=start_db
        )
    return rc, stanza, ensure, clock


def test_flow_waits_for_initdb_after_starting_db() -> None:
    rc, stanza, _ensure, clock = _flow([False, False, False, True], lambda *a: "running")
    assert rc == 0
    stanza.assert_called_once()
    assert clock.sleeps == 2


def test_flow_gives_up_early_when_db_has_exited(capsys) -> None:
    rc, stanza, _ensure, clock = _flow(lambda *a, **k: False, lambda *a: "exited")
    assert rc == 1
    stanza.assert_not_called()
    assert clock.sleeps == 0
    assert "has exited" in capsys.readouterr().err


def test_flow_wait_is_bounded_by_the_wall_clock(capsys) -> None:
    rc, stanza, _ensure, clock = _flow(lambda *a, **k: False, lambda *a: "restarting")
    assert rc == 1
    stanza.assert_not_called()
    assert 60 <= clock.now < 70
    assert "60 s" in capsys.readouterr().err


def test_after_up_flow_never_runs_up_d_db_wait() -> None:
    _rc, _stanza, ensure, _clock = _flow([False, True], lambda *a: "running", start_db=False)
    ensure.assert_not_called()


@patch("catalpa_tooling.pgbackrest_db.run_bkp_db_stanza_create_flow", return_value=0)
@patch("catalpa_tooling.pgbackrest_volume_config.postgres_image_from_env", return_value="img")
def test_after_up_passes_start_db_false(_img, flow) -> None:
    b = _backend()
    b.env = {**_WRITE}
    stanza_after_up(b)
    assert flow.call_args.kwargs["start_db"] is False


_WRITE = {f"PGBR_S3_WRITE_{k}": "x" for k in ("BUCKET", "REGION", "KEY", "SECRET", "REPO_PATH", "STANZA")}
_READ = {k.replace("WRITE", "READ"): v for k, v in _WRITE.items()}


@pytest.mark.parametrize("env", [_READ, {**_READ, **_WRITE}], ids=["read-only", "read+write"])
@patch("catalpa_tooling.pgbackrest_db.run_bkp_db_stanza_create_flow")
def test_real_mode_resolution_read_and_both_do_nothing(flow, env) -> None:
    b = _backend()
    b.env = dict(env)
    stanza_after_up(b)
    flow.assert_not_called()


@pytest.fixture
def deploy(minimal_project):
    """``dk dev <argv…>`` through the real parser with `_run_compose_path` stubbed; returns how
    often the stanza step ran."""
    from catalpa_tooling.dk_cli import _parse_dk
    from catalpa_tooling.dk_parser import build_dk_parser
    from catalpa_tooling.env_handlers import handle_env_command

    env_dir = minimal_project.deploy_envs_dir / "dev"
    env_dir.mkdir(parents=True, exist_ok=True)

    def go(info: str, *argv: str, compose_rc: int = 0) -> int:
        (env_dir / "info.yaml").write_text(f"name: dev\ncredentials_decrypt_optional: true\n{info}")
        (env_dir / "credentials.yaml").write_text("{}\n")
        with (
            patch("catalpa_tooling.env_handlers._run_compose_path", return_value=compose_rc),
            patch(f"{_CB}.stanza_after_up") as step,
        ):
            ns = _parse_dk(minimal_project, ["dev", *argv], build_dk_parser(minimal_project))
            handle_env_command(ns, minimal_project)
        return step.call_count

    return go


def test_a_rendered_deploy_runs_the_stanza_step(deploy) -> None:
    assert deploy("render: true\n") == 1


def test_an_unrendered_deploy_does_not(deploy) -> None:
    assert deploy("") == 0


def test_a_failed_up_does_not(deploy) -> None:
    assert deploy("render: true\n", compose_rc=1) == 0


def test_a_rendered_dry_run_does_not(deploy) -> None:
    assert deploy("render: true\n", "--dry-run") == 0
