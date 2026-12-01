"""#185: every ``ops.restic.data_volumes`` entry is a stack volume on compose hosts.

``ensure_volumes``, ``dk <env> wipe`` and the worktree wipe used to know only the primary
media volume.
"""

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from catalpa_tooling import remote_deploy
from catalpa_tooling.config import load_project_config
from catalpa_tooling.pgbackrest_volume_config import (
    _stack_volumes_with_compose_keys,
    ensure_external_stack_volumes,
    external_stack_volume_names,
    remove_all_external_stack_volumes,
    remove_wipe_data_volumes,
    wipe_data_volume_names,
)

_ENV = {"COMPOSE_PROJECT_NAME": "app_x"}
_BASE = load_project_config(Path(__file__).resolve().parent / "fixtures" / "minimal_project")


def _config(extras: tuple[str, ...] = (), seeds: tuple[str, ...] = ()):
    restic = replace(_BASE.ops.restic, extra_volumes=extras)
    return replace(
        _BASE,
        ops_optional=replace(_BASE.ops, restic=restic),
        worktree=replace(_BASE.worktree, seed_volumes=seeds),
    )


def _run_cmds(monkeypatch, *, exists: bool = False) -> list[list[str]]:
    cmds: list[list[str]] = []

    def fake(cmd, **_kw):
        cmds.append(list(cmd))
        # `docker volume inspect` fails when absent; everything else succeeds.
        rc = 0 if exists or cmd[:3] != ["docker", "volume", "inspect"] else 1
        return MagicMock(returncode=rc, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.pgbackrest_volume_config.run_cmd", fake)
    return cmds


def test_one_volume_is_unchanged() -> None:
    cfg = _config()
    assert [n for n, _ in _stack_volumes_with_compose_keys(_ENV, config=cfg)] == [
        "app_x_postgres_data",
        "app_x_django_media",
        "app_x_caddy_data",
        "app_x_postgres_conf",
        "app_x_pgbackrest_conf",
    ]
    assert wipe_data_volume_names(_ENV, config=cfg) == (
        "app_x_postgres_data",
        "app_x_django_media",
    )
    assert len(external_stack_volume_names(_ENV, config=cfg)) == 5


def test_ensure_lists_every_data_volume_with_its_compose_key() -> None:
    cfg = _config(extras=("django_private_uploads", "django_public_documents"))
    pairs = _stack_volumes_with_compose_keys(_ENV, config=cfg)
    assert ("app_x_django_private_uploads", "django_private_uploads") in pairs
    assert ("app_x_django_public_documents", "django_public_documents") in pairs
    assert len(pairs) == 7


def test_ensure_creates_the_extra_volumes(monkeypatch) -> None:
    cmds = _run_cmds(monkeypatch)
    cfg = _config(extras=("django_private_uploads",))
    assert ensure_external_stack_volumes(_ENV, config=cfg) == 0
    created = [c[-1] for c in cmds if c[:3] == ["docker", "volume", "create"]]
    assert "app_x_django_private_uploads" in created
    label = "com.docker.compose.volume=django_private_uploads"
    assert any(label in c for c in cmds if c[:3] == ["docker", "volume", "create"])


def test_ensure_dry_run_names_the_extra_volumes(capsys) -> None:
    cfg = _config(extras=("django_private_uploads",))
    assert ensure_external_stack_volumes(_ENV, config=cfg, dry_run=True) == 0
    assert "app_x_django_private_uploads" in capsys.readouterr().err


def test_wipe_removes_every_data_volume_and_keeps_the_rest(monkeypatch) -> None:
    cmds = _run_cmds(monkeypatch)
    cfg = _config(extras=("django_private_uploads", "django_public_documents"), seeds=("scratch",))
    assert remove_wipe_data_volumes(_ENV, config=cfg) == 0
    removed = [c[3] for c in cmds if c[:3] == ["docker", "volume", "rm"]]
    assert removed == [
        "app_x_postgres_data",
        "app_x_django_media",
        "app_x_django_private_uploads",
        "app_x_django_public_documents",
    ]


def test_worktree_wipe_removes_extras_and_seed_volumes(monkeypatch) -> None:
    cmds = _run_cmds(monkeypatch)
    cfg = _config(extras=("django_private_uploads",), seeds=("scratch", "django_private_uploads"))
    assert remove_all_external_stack_volumes(_ENV, config=cfg) == 0
    removed = [c[3] for c in cmds if c[:3] == ["docker", "volume", "rm"]]
    assert "app_x_django_private_uploads" in removed
    assert "app_x_scratch" in removed
    assert "app_x_postgres_conf" in removed
    assert len(removed) == len(set(removed)) == 7  # five stack + extra + one seed, no duplicates


def test_seed_volumes_are_not_part_of_a_deploy_wipe() -> None:
    cfg = _config(seeds=("scratch",))
    assert "app_x_scratch" not in wipe_data_volume_names(_ENV, config=cfg)
    assert "app_x_scratch" not in [n for n, _ in _stack_volumes_with_compose_keys(_ENV, config=cfg)]


@pytest.mark.parametrize("volumes", [(), ("app_x_postgres_data", "app_x_django_private_uploads")])
def test_wipe_confirmation_names_the_volumes(monkeypatch, capsys, volumes) -> None:
    monkeypatch.setattr(remote_deploy, "confirm_by_typing_env_name", lambda _n: True)
    assert remote_deploy._confirm_deploy_wipe("qad", "https://example.test", "", volumes)
    err = capsys.readouterr().err
    for v in volumes:
        assert v in err
    if not volumes:
        assert "Volumes removed" not in err


def test_deploy_wipe_hands_the_volume_names_to_the_confirmation(monkeypatch) -> None:
    import argparse

    from catalpa_tooling import env_handlers

    seen: list[tuple] = []

    def refuse(env_name, site_origin, docker_host, volumes=()):
        seen.append(tuple(volumes))
        return False

    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr(env_handlers, "_confirm_deploy_wipe", refuse)
    monkeypatch.setattr(env_handlers, "_ensure_stack_volumes", lambda *a, **k: 0)
    rc = env_handlers._run_compose_path(
        argparse.Namespace(yes=False, dry_run=False),
        _config(extras=("django_private_uploads",)),
        info={},
        compose_file="compose.yml",
        env_add=dict(_ENV),
        env_name="qad",
        compose_args=["wipe"],
        use_prepulled_registry=False,
        site_origin="https://example.test",
        docker_host="",
        storage_volumes={},
    )
    assert rc == 1
    assert seen == [("app_x_postgres_data", "app_x_django_media", "app_x_django_private_uploads")]
