"""Tooling 2.0 M7, slice 1: ``render: true`` on a compose env, and its storage-only render."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from catalpa_tooling.compose_render.cli import handle
from catalpa_tooling.compose_render.render import generated_dir, render_compose_env
from catalpa_tooling.compose_render.settings import RenderSettingError, render_enabled
from catalpa_tooling.config import load_project_config
from tests.helpers import write_minimal_tooling_tree

INFO = """name: prod
render: true
storage:
  volumes:
    caddy_data:
      path: /srv/caddy
      digitalocean:
        size_gib: 5
        filesystem: ext4
"""


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    write_minimal_tooling_tree(tmp_path)
    d = tmp_path / "docker" / "envs" / "prod"
    d.mkdir(parents=True)
    (d / "info.yaml").write_text(INFO, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return load_project_config(tmp_path)


def ns(command: str, **kw) -> argparse.Namespace:
    return argparse.Namespace(env_command=command, **kw)


def test_render_enabled() -> None:
    assert render_enabled({}) is False
    assert render_enabled({"render": False}) is False
    assert render_enabled({"render": True}) is True
    with pytest.raises(RenderSettingError, match="true or false"):
        render_enabled({"render": "yes"})
    with pytest.raises(RenderSettingError, match="always rendered"):
        render_enabled({"render": True, "runtime": "quadlet"})


def test_manifest_holds_the_storage_section(config) -> None:
    files = render_compose_env(config, "prod").files
    manifest = json.loads(files["manifest.json"])
    assert manifest["runtime"] == "compose" and manifest["install"] == []
    vol = manifest["storage"]["volumes"]["caddy_data"]
    assert vol == {"path": "/srv/caddy", "digitalocean": {"size_gib": 5, "filesystem": "ext4"}}


def test_render_then_check(config, capsys) -> None:
    assert handle(ns("check"), config, "prod") == 1  # nothing committed yet
    assert handle(ns("render", dry_run=True), config, "prod") == 0
    assert not generated_dir(config, "prod").exists()
    assert handle(ns("render"), config, "prod") == 0
    assert (generated_dir(config, "prod") / "manifest.json").is_file()
    assert handle(ns("check"), config, "prod") == 0
    # info.yaml changes: the committed render is stale.
    info = config.deploy_envs_dir / "prod" / "info.yaml"
    info.write_text(INFO.replace("/srv/caddy", "/srv/caddy2"), encoding="utf-8")
    assert handle(ns("check"), config, "prod") == 1
    assert "differs from a fresh render" in capsys.readouterr().err


def test_diff_and_apply_say_they_are_not_built(config, capsys) -> None:
    for command in ("diff", "apply"):
        assert handle(ns(command), config, "prod") == 2
    assert "isn't built yet" in capsys.readouterr().err


def test_routed_from_the_env_command(config, capsys) -> None:
    from catalpa_tooling.cli.dk_argv import normalize_dk_env_argv
    from catalpa_tooling.dk_parser import build_dk_parser
    from catalpa_tooling.env_handlers import handle_env_command

    def run(*argv: str) -> int:
        return handle_env_command(build_dk_parser(config).parse_args(normalize_dk_env_argv(list(argv))), config)

    assert run("prod", "render") == 0
    assert run("prod", "check") == 0
    assert run("prod", "apply") == 2
    assert "isn't built yet" in capsys.readouterr().err
    info = config.deploy_envs_dir / "prod" / "info.yaml"
    info.write_text("name: prod\nrender: maybe\n", encoding="utf-8")
    assert run("prod", "check") == 1
    assert "true or false" in capsys.readouterr().err
