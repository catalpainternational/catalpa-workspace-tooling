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


@patch("catalpa_tooling.pgbackrest_db.time.sleep")
@patch("catalpa_tooling.pgbackrest_db.run_pgbackrest_stanza_create", return_value=0)
@patch("catalpa_tooling.pgbackrest_db.ensure_db_service_running", return_value=0)
@patch("catalpa_tooling.pgbackrest_db._pgdata_has_control_file", side_effect=[False, False, False, True])
@patch("catalpa_tooling.pgbackrest_db.pgbackrest_stanza_exists_in_repo", return_value=False)
@patch("catalpa_tooling.pgbackrest_db.pgbackrest_managed_conf_materialized", return_value=True)
def test_flow_waits_for_initdb_after_starting_db(_m, _e, _pg, _ensure, stanza, sleep) -> None:
    rc = pgbackrest_db.run_bkp_db_stanza_create_flow("c.yml", {"COMPOSE_PROJECT_NAME": "p"}, image="i")
    assert rc == 0
    stanza.assert_called_once()
    assert sleep.call_count == 2


@patch("catalpa_tooling.pgbackrest_db.time.sleep")
@patch("catalpa_tooling.pgbackrest_db.run_pgbackrest_stanza_create")
@patch("catalpa_tooling.pgbackrest_db.ensure_db_service_running", return_value=0)
@patch("catalpa_tooling.pgbackrest_db._pgdata_has_control_file", return_value=False)
@patch("catalpa_tooling.pgbackrest_db.pgbackrest_stanza_exists_in_repo", return_value=False)
@patch("catalpa_tooling.pgbackrest_db.pgbackrest_managed_conf_materialized", return_value=True)
def test_flow_gives_up_when_pgdata_never_appears(_m, _e, _pg, _ensure, stanza, _sleep) -> None:
    assert pgbackrest_db.run_bkp_db_stanza_create_flow("c.yml", {"COMPOSE_PROJECT_NAME": "p"}, image="i") == 1
    stanza.assert_not_called()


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
