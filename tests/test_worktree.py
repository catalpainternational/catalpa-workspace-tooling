"""Tests for worktree overlays and ``dk worktree`` helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from catalpa_tooling.cli.dk_argv import peel_worktree_flag
from catalpa_tooling.config import (
    ProjectConfig as ProjectConfigT,
)
from catalpa_tooling.config import (
    ProjectConfigError,
    load_project_config,
)
from catalpa_tooling.dk_cli import _load_config_for_argv
from catalpa_tooling.managed_deploy_env import load_managed_deploy_context
from catalpa_tooling.media_storage import MediaStorage, MediaStorageKind, StackVolumes
from catalpa_tooling.worktree import (
    AGENTS_LOCAL_NAME,
    _ensure_destination_media_volume,
    ensure_worktree_gitignore,
    media_dir_for_config,
    resolve_worktree_root,
    worktree_context,
    worktree_create,
    worktree_list,
    worktree_remove,
    worktree_seed,
    worktree_stack_status,
    worktree_status,
)
from catalpa_tooling.worktree_overlay import (
    WorktreeOverlayError,
    apply_worktree_overlay_to_info,
    build_worktree_overlay,
    force_worktree_origin_env,
    load_worktree_overlay,
    sanitize_worktree_slug,
    write_worktree_overlay,
)
from tests.helpers import git_init_commit, write_dev_env, write_minimal_tooling_tree


@pytest.fixture(autouse=True)
def _no_real_local_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """`worktree remove` drops proxy routes (#184); never reach the machine's real proxy.

    With no proxy container, ``remove_route`` is a no-op. Tests that check the routes patch
    this back with a fake container and admin API.
    """
    monkeypatch.setattr("catalpa_tooling.local_proxy.proxy_container_id", lambda: "")


def _patch_media_transfer(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[dict],
    *,
    source_has_content: bool | None = True,
    transfer_rc: int = 0,
    stack_volumes: dict[str, str] | None = None,
    web_mounts: tuple[str, ...] = (),
    specs: dict[str, dict] | None = None,
) -> tuple[MediaStorage, MediaStorage]:
    """Stand in for the volume machinery: resolve, probe and transfer.

    Returns the ``(source, destination)`` storages the patched resolver hands out. The
    destination carries the worktree's compose project, which is what the copy has to reach.
    ``stack_volumes`` maps compose volume keys to the suffix after each stack's project name.
    """
    src_media = MediaStorage(MediaStorageKind.VOLUME, "app_compose_dev_django_media")
    dst_media = MediaStorage(MediaStorageKind.VOLUME, "app_compose_dev_feat_a_django_media")

    def fake_resolve(*, compose_file, env, config, repo_root=None):
        project = (env.get("COMPOSE_PROJECT_NAME") or "").strip()
        return dst_media if project.endswith("_feat_a") else src_media

    monkeypatch.setattr("catalpa_tooling.worktree.resolve_media_storage", fake_resolve)

    def fake_stack_volumes(*, compose_file, env, config, repo_root=None):
        project = (env.get("COMPOSE_PROJECT_NAME") or "").strip()
        names = {key: f"{project}_{suffix}" for key, suffix in (stack_volumes or {}).items()}
        return StackVolumes(names=names, web_mounts=web_mounts, specs=dict(specs or {}))

    monkeypatch.setattr("catalpa_tooling.worktree.resolve_stack_volumes", fake_stack_volumes)
    monkeypatch.setattr(
        "catalpa_tooling.worktree.media_storage_has_content",
        lambda storage, env, **k: source_has_content,
    )
    monkeypatch.setattr(
        "catalpa_tooling.worktree._ensure_destination_media_volume",
        lambda *a, **k: None,
    )

    def fake_transfer(src_env, dst_env, **kwargs):
        calls.append({"src_env": src_env, "dst_env": dst_env, **kwargs})
        return transfer_rc

    monkeypatch.setattr("catalpa_tooling.worktree.run_transfer_media", fake_transfer)
    return src_media, dst_media


def _worktree_add_dest(args: tuple[str, ...]) -> Path:
    """DEST from ``worktree add [--no-track] [-b BRANCH] DEST [START]``."""
    rest = [a for a in args[2:] if a != "--no-track"]
    return Path(rest[2] if rest[0] == "-b" else rest[0])


def test_sanitize_worktree_slug() -> None:
    assert sanitize_worktree_slug("My-Feature") == "my_feature"
    assert sanitize_worktree_slug("foo_bar") == "foo_bar"
    with pytest.raises(WorktreeOverlayError):
        sanitize_worktree_slug("!!!")
    with pytest.raises(WorktreeOverlayError):
        sanitize_worktree_slug("123abc")


def test_peel_worktree_flag() -> None:
    slug, rest = peel_worktree_flag(["--worktree", "onboarding", "dev", "up", "-d"])
    assert slug == "onboarding"
    assert rest == ["dev", "up", "-d"]
    slug, rest = peel_worktree_flag(["-W", "foo", "worktree", "list"])
    assert slug == "foo" and rest == ["worktree", "list"]
    slug, rest = peel_worktree_flag(["--worktree=bar", "dev", "ps"])
    assert slug == "bar" and rest == ["dev", "ps"]
    slug, rest = peel_worktree_flag(["dev", "up"])
    assert slug is None and rest == ["dev", "up"]
    with pytest.raises(ValueError, match="requires a worktree slug"):
        peel_worktree_flag(["--worktree"])
    with pytest.raises(ValueError, match="only be given once"):
        peel_worktree_flag(["-W", "a", "--worktree", "b", "dev", "up"])


def test_build_and_apply_overlay(tmp_path: Path, isolated_tooling: None) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    config = load_project_config(tmp_path)
    overlay = build_worktree_overlay(
        config, slug="foo", base_env="dev", parent_repo_root=tmp_path
    )
    assert overlay.compose_project_name == "app_compose_dev_foo"
    assert overlay.site_origin == "https://minimal-dev-foo.localdev.temp.build"

    info = yaml.safe_load((tmp_path / "docker" / "envs" / "dev" / "info.yaml").read_text())
    remapped = apply_worktree_overlay_to_info(info, overlay, env_name="dev")
    assert remapped is not None
    assert remapped["site_origin"] == overlay.site_origin
    assert remapped["env"]["compose_project_name"] == overlay.compose_project_name
    assert "bero_origin" not in remapped["env"]

    info_remote = {**info, "docker_host": "ssh://user@host"}
    assert apply_worktree_overlay_to_info(info_remote, overlay, env_name="dev") is None
    assert apply_worktree_overlay_to_info(info, overlay, env_name="full") is None


def test_force_worktree_origin_env() -> None:
    from catalpa_tooling.worktree_overlay import WorktreeOverlay

    ov = WorktreeOverlay(
        version=1,
        slug="foo",
        base_env="dev",
        compose_project_name="app_compose_dev_foo",
        site_origin="https://minimal-dev-foo.localdev.temp.build",
    )
    env_add: dict[str, str] = {
        "COMPOSE_PROJECT_NAME": "app_compose_dev",
        "SITE_ORIGIN": "https://minimal-dev.localdev.temp.build",
        "DJANGO_ORIGIN": "https://admin.minimal-dev.localdev.temp.build",
    }
    info = {"local_proxy": {"roles": ["admin", "stats"]}}
    force_worktree_origin_env(env_add, overlay=ov, info=info)
    assert env_add["COMPOSE_PROJECT_NAME"] == "app_compose_dev_foo"
    assert env_add["SITE_ORIGIN"] == ov.site_origin
    assert env_add["DJANGO_ORIGIN"] == "https://admin.minimal-dev-foo.localdev.temp.build"
    assert env_add["METABASE_ORIGIN"] == "https://stats.minimal-dev-foo.localdev.temp.build"
    assert env_add["CADDY_SITE_ADDRESS"] == "http://minimal-dev-foo.localdev.temp.build"


@pytest.mark.parametrize(
    "content",
    [b"slug: [unclosed\n", b"\xff\xfe not utf-8\n"],
    ids=["malformed-yaml", "not-utf8"],
)
def test_load_worktree_overlay_unreadable_marker_raises_overlay_error(
    tmp_path: Path, content: bytes
) -> None:
    """Callers catch WorktreeOverlayError; a parse error used to escape as a traceback."""
    from catalpa_tooling.worktree_overlay import (
        WorktreeOverlayError,
        load_worktree_overlay,
    )

    (tmp_path / ".catalpa-worktree.yaml").write_bytes(content)
    with pytest.raises(WorktreeOverlayError, match="cannot read worktree marker"):
        load_worktree_overlay(tmp_path)


def test_load_managed_deploy_applies_overlay(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    config = load_project_config(tmp_path)
    overlay = build_worktree_overlay(config, slug="bar", parent_repo_root=tmp_path)
    write_worktree_overlay(tmp_path, overlay)

    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        lambda *a, **k: 0,
    )

    ctx = load_managed_deploy_context(config, "dev")
    assert ctx is not None
    assert ctx.site_origin == overlay.site_origin
    assert ctx.info["site_origin"] == overlay.site_origin
    assert ctx.info["env"]["compose_project_name"] == overlay.compose_project_name
    assert ctx.env_add["COMPOSE_PROJECT_NAME"] == overlay.compose_project_name
    assert ctx.env_add["BERO_ORIGIN"] == overlay.site_origin
    assert "DJANGO_EXTRA_ORIGINS" not in ctx.env_add
    assert ctx.env_add["DJANGO_EXTRA_CSRF_ORIGINS"] == (
        "https://admin.minimal-dev-bar.localdev.temp.build, "
        "https://stats.minimal-dev-bar.localdev.temp.build"
    )

    from catalpa_tooling.local_proxy import local_proxy_routes, route_id_for_host

    routes = local_proxy_routes(
        ctx.info, config, "dev", ctx.env_add["COMPOSE_PROJECT_NAME"]
    )
    hosts = {r.host for r in routes}
    assert "minimal-dev-bar.localdev.temp.build" in hosts
    assert "admin.minimal-dev-bar.localdev.temp.build" in hosts
    assert "stats.minimal-dev-bar.localdev.temp.build" in hosts
    assert "minimal-dev.localdev.temp.build" not in hosts
    assert all(
        r.upstream_dial.startswith("app_compose_dev_bar-") for r in routes
    )
    main_route_id = route_id_for_host(
        config, "dev", "minimal-dev.localdev.temp.build"
    )
    assert all(r.route_id != main_route_id for r in routes)

    ctx_plain = load_managed_deploy_context(config, "dev", apply_worktree=False)
    assert ctx_plain is not None
    assert ctx_plain.site_origin == "https://minimal-dev.localdev.temp.build"
    assert ctx_plain.info["site_origin"] == "https://minimal-dev.localdev.temp.build"
    assert ctx_plain.env_add.get("COMPOSE_PROJECT_NAME") == "app_compose_dev"


def test_ensure_worktree_gitignore(tmp_path: Path) -> None:
    missing = ensure_worktree_gitignore(tmp_path)
    assert ".worktrees/" in missing
    text = (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert ".worktrees/" in text
    assert ".catalpa-worktree.yaml" in text
    assert AGENTS_LOCAL_NAME in text
    assert ensure_worktree_gitignore(tmp_path) == []


def test_worktree_create_list_remove_git(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `remove` now stops the stack, so without this the test would shell out to a real
    # `docker compose down` and depend on a running daemon.
    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 0),
    )
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)

    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="feat-a", dry_run=False, seed=False) == 0
    wt = tmp_path / ".worktrees" / "feat_a"
    assert wt.is_dir()
    assert load_worktree_overlay(wt) is not None
    assert ".worktrees/" in (tmp_path / ".gitignore").read_text(encoding="utf-8")

    assert worktree_list(config) == 0

    wt_config = load_project_config(wt)
    assert media_dir_for_config(wt_config) == wt / "media"

    # Media is a stack-to-stack copy now; the storages and the transfer are covered in
    # their own tests below, so here just confirm the step wiring runs end to end.
    src_media, dst_media = _patch_media_transfer(monkeypatch, calls := [])
    assert worktree_seed(
        wt_config, do_db=False, do_media=True, dry_run=True, yes=True
    ) == 0
    assert calls == []
    assert worktree_seed(
        wt_config, do_db=False, do_media=True, dry_run=False, yes=True
    ) == 0
    assert len(calls) == 1
    assert calls[0]["src_media"] == src_media
    assert calls[0]["dst_media"] == dst_media

    calls.clear()
    assert worktree_seed(
        config, slug="feat_a", do_db=False, do_media=True, dry_run=False, yes=True
    ) == 0
    assert len(calls) == 1

    from catalpa_tooling.worktree import worktree_remove

    assert worktree_remove(config, slug="feat-a", yes=True) == 0
    assert not wt.exists()


def test_worktree_create_inits_submodules(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    (tmp_path / ".gitmodules").write_text(
        '[submodule "bero"]\n\tpath = bero\n\turl = https://example.com/bero.git\n',
        encoding="utf-8",
    )
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)

    calls: list[tuple[str, ...]] = []

    def fake_git(
        *args: str,
        cwd: Path,
        check: bool = True,
        capture: bool = False,
        dry_run: bool = False,
    ):
        calls.append(args)
        if args[:2] == ("worktree", "add"):
            dest = _worktree_add_dest(args)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / ".gitmodules").write_text(
                (tmp_path / ".gitmodules").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (dest / "tooling.yaml").write_text(
                (tmp_path / "tooling.yaml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.worktree._git", fake_git)
    monkeypatch.setattr("catalpa_tooling.worktree._branch_exists", lambda *a, **k: False)

    # No local bero → remote fetch (no --reference)
    assert worktree_create(config, slug="with-sub", dry_run=False, seed=False) == 0
    remote_calls = [
        c
        for c in calls
        if c[:3] == ("submodule", "update", "--init")
        and "--recursive" in c
        and "--depth" in c
        and "1" in c
    ]
    assert remote_calls
    assert all("--reference" not in c for c in remote_calls)
    assert any(c[-2:] == ("--", "bero") for c in remote_calls)

    # Local bero present → --reference main/bero
    bero = tmp_path / "bero"
    bero.mkdir()
    (bero / ".git").mkdir()

    calls.clear()
    assert worktree_create(config, slug="with-ref", dry_run=False, seed=False) == 0
    ref_calls = [c for c in calls if c[:3] == ("submodule", "update", "--init")]
    assert ref_calls
    assert any(
        "--reference" in c and str(bero.resolve()) in c and c[-2:] == ("--", "bero")
        for c in ref_calls
    )

    calls.clear()
    assert worktree_create(
        config, slug="full-sub", dry_run=False, shallow_submodules=False, seed=False
    ) == 0
    assert any(
        c[:3] == ("submodule", "update", "--init")
        and "--recursive" in c
        and "--depth" not in c
        and "--reference" in c
        for c in calls
    )

    calls.clear()
    assert worktree_create(config, slug="no-sub", dry_run=False, init_submodules=False, seed=False) == 0
    assert not any(c[:2] == ("submodule", "update") for c in calls)


def test_worktree_create_dry_run_mentions_submodules(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    (tmp_path / ".gitmodules").write_text('[submodule "bero"]\npath = bero\n', encoding="utf-8")
    bero = tmp_path / "bero"
    bero.mkdir()
    (bero / ".git").mkdir()
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="dry", dry_run=True, seed=False) == 0
    err = capsys.readouterr().err
    assert "submodule update --init --recursive --depth 1" in err
    assert f"--reference {bero.resolve()}" in err
    assert "-- bero" in err
    assert not (tmp_path / ".worktrees" / "dry").exists()


def test_worktree_create_seeds_by_default(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)

    seed_calls: list[dict] = []

    def fake_seed(*args, **kwargs):
        seed_calls.append(kwargs)
        return 0

    monkeypatch.setattr("catalpa_tooling.worktree.worktree_seed", fake_seed)
    monkeypatch.setattr(
        "catalpa_tooling.worktree._git",
        lambda *a, cwd, check=True, capture=False, dry_run=False: (
            (_worktree_add_dest(a).mkdir(parents=True, exist_ok=True)
            or subprocess.CompletedProcess(list(a), 0, stdout="", stderr=""))
            if a[:2] == ("worktree", "add")
            else subprocess.CompletedProcess(list(a), 0, stdout="", stderr="")
        ),
    )
    monkeypatch.setattr("catalpa_tooling.worktree._branch_exists", lambda *a, **k: False)

    assert worktree_create(config, slug="seeded", dry_run=False, init_submodules=False) == 0
    assert len(seed_calls) == 1
    assert seed_calls[0]["slug"] == "seeded"
    assert seed_calls[0]["yes"] is True
    assert seed_calls[0]["do_db"] is True
    assert seed_calls[0]["do_media"] is True

    seed_calls.clear()
    assert worktree_create(config, slug="no-seed", dry_run=False, init_submodules=False, seed=False) == 0
    assert seed_calls == []


def test_worktree_create_dry_run_prints_seed(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="dry-seed", dry_run=True, init_submodules=False) == 0
    err = capsys.readouterr().err
    assert "dry-run: seed DB + media from main dev → worktree 'dry_seed'" in err


def test_resolve_worktree_root_and_retarget(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="onboarding", dry_run=False, seed=False) == 0
    wt = resolve_worktree_root(tmp_path, "onboarding")
    assert wt == tmp_path / ".worktrees" / "onboarding"
    with pytest.raises(WorktreeOverlayError, match="not found"):
        resolve_worktree_root(tmp_path, "missing")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host",
        lambda *a, **k: 0,
    )
    cfg, rest, slug = _load_config_for_argv(["--worktree", "onboarding", "dev", "ps"])
    assert slug == "onboarding"
    assert rest == ["dev", "ps"]
    assert Path.cwd() == wt.resolve()
    assert cfg.repo_root == wt.resolve()
    ctx = load_managed_deploy_context(cfg, "dev")
    assert ctx is not None
    assert ctx.env_add["COMPOSE_PROJECT_NAME"] == "app_compose_dev_onboarding"

    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        _load_config_for_argv(["-W", "onboarding", "worktree", "create", "x"])
    assert exc.value.code == 2


def test_worktree_create_writes_agents_local(
    tmp_path: Path, isolated_tooling: None
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="agents", dry_run=False, seed=False) == 0
    wt = tmp_path / ".worktrees" / "agents"
    agents_path = wt / AGENTS_LOCAL_NAME
    assert agents_path.is_file()
    text = agents_path.read_text(encoding="utf-8")
    assert "agents" in text
    assert "app_compose_dev_agents" in text
    assert str(wt.resolve()) in text


def test_worktree_create_bring_up_calls_worktree_up(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)

    up_calls: list[dict] = []

    def fake_up(*args, **kwargs):
        up_calls.append(kwargs)
        return 0

    monkeypatch.setattr("catalpa_tooling.worktree.worktree_up", fake_up)
    monkeypatch.setattr(
        "catalpa_tooling.worktree._git",
        lambda *a, cwd, check=True, capture=False, dry_run=False: (
            (_worktree_add_dest(a).mkdir(parents=True, exist_ok=True)
            or subprocess.CompletedProcess(list(a), 0, stdout="", stderr=""))
            if a[:2] == ("worktree", "add")
            else subprocess.CompletedProcess(list(a), 0, stdout="", stderr="")
        ),
    )
    monkeypatch.setattr("catalpa_tooling.worktree._branch_exists", lambda *a, **k: False)
    monkeypatch.setattr("catalpa_tooling.worktree.worktree_seed", lambda *a, **k: 0)

    assert worktree_create(
        config, slug="up-me", dry_run=False, init_submodules=False, bring_up=True
    ) == 0
    assert len(up_calls) == 1
    assert up_calls[0]["slug"] == "up_me"


def test_worktree_context_json_shape(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="ctx", dry_run=False, seed=False) == 0

    monkeypatch.setattr(
        "catalpa_tooling.worktree.worktree_stack_status",
        lambda *a, **k: "running",
    )
    monkeypatch.setattr(
        "catalpa_tooling.worktree._media_seeded",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "catalpa_tooling.worktree._git_head_info",
        lambda *a, **k: ("worktree/ctx", "abc1234"),
    )

    capsys.readouterr()
    assert worktree_context(config, slug="ctx", as_json=True) == 0
    import json

    payload = json.loads(capsys.readouterr().out)
    assert payload["slug"] == "ctx"
    assert payload["status"] == "running"
    assert payload["seeded"] is True
    assert payload["compose_project_name"] == "app_compose_dev_ctx"
    assert payload["base_env"] == "dev"
    assert payload["base_ref"]
    assert payload["base_commit"]
    assert "head_commit" in payload
    assert "worktree" in payload


def test_list_and_status_tolerate_docker_failure(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="nodocker", dry_run=False, seed=False) == 0

    def boom(*args, **kwargs):
        raise OSError("docker unavailable")

    monkeypatch.setattr("catalpa_tooling.worktree._compose", boom)
    wt = tmp_path / ".worktrees" / "nodocker"
    wt_config = load_project_config(wt)
    overlay = load_worktree_overlay(wt)
    assert overlay is not None
    assert worktree_stack_status(wt_config, overlay) == "unknown"

    assert worktree_list(config) == 0
    out = capsys.readouterr().out
    assert "stack=unknown" in out

    capsys.readouterr()
    assert worktree_status(config, slug="nodocker") == 0
    assert "stack: unknown" in capsys.readouterr().out


def test_worktree_cli_subcommands_registered() -> None:
    import argparse

    from catalpa_tooling.worktree_cli import attach_worktree_subcommands

    parser = argparse.ArgumentParser()
    attach_worktree_subcommands(parser)
    for name in ("up", "down", "restart", "logs", "status", "context"):
        with pytest.raises(SystemExit):
            parser.parse_args([name, "--help"])


def test_cmd_worktree_dispatches_up(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import argparse

    from catalpa_tooling.worktree_cli import cmd_worktree

    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    config = load_project_config(tmp_path)

    called: list[str] = []

    def fake_up(config, *, slug=None, dry_run=False):
        called.append(slug or "")
        return 0

    monkeypatch.setattr("catalpa_tooling.worktree_cli.worktree_up", fake_up)
    ns = argparse.Namespace(worktree_command="up", slug="feat", dry_run=False)
    assert cmd_worktree(ns, config) == 0
    assert called == ["feat"]


# --- issue #64: `worktree remove --wipe` must not leave the external: volumes behind ----------


def _wipe_recording_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A worktree plus recorders for the compose call and the volume removals."""
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="ds_180", dry_run=False, seed=False) == 0

    compose_calls: list[tuple] = []

    def fake_compose(*args, **kwargs):
        compose_calls.append(args)
        return subprocess.CompletedProcess(list(args), 0)

    removed: list[str] = []

    def fake_run(cmd, **kwargs):
        if list(cmd[:3]) == ["docker", "volume", "rm"]:
            removed.append(cmd[3])
            return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.worktree._compose", fake_compose)
    monkeypatch.setattr("catalpa_tooling.stack_volumes.run_cmd", fake_run)
    return config, compose_calls, removed


def test_worktree_remove_wipe_removes_external_volumes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#64: `compose down -v` alone left PGDATA and the conf volumes orphaned."""
    config, compose_calls, removed = _wipe_recording_repo(tmp_path, monkeypatch)

    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0

    assert compose_calls, "compose down -v must still run first"
    assert "down" in compose_calls[0] and "-v" in compose_calls[0]

    # Every external: volume for the retired project name, PGDATA included.
    assert removed, "no docker volume rm issued — the external volumes would survive"
    for expected in ("postgres_data", "django_media", "caddy_data", "postgres_conf", "pgbackrest_conf"):
        assert any(name.endswith(expected) for name in removed), f"{expected} left behind: {removed}"


def test_worktree_remove_wipe_attempts_every_volume_and_keeps_the_checkout(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """One stuck volume must not hide the rest, nor silently strand them.

    The checkout is kept on purpose so the command can simply be re-run; removing it would
    leave orphans nobody goes looking for, which is the failure #64 is about.
    """
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="ds_180", dry_run=False, seed=False) == 0

    attempted: list[str] = []

    def fake_run(cmd, **kwargs):
        if list(cmd[:3]) == ["docker", "volume", "rm"]:
            attempted.append(cmd[3])
            if cmd[3].endswith("postgres_data"):  # the first one, and it is stuck
                return subprocess.CompletedProcess(
                    list(cmd), 1, stdout="", stderr="volume is in use - [abc123]"
                )
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 0),
    )
    monkeypatch.setattr("catalpa_tooling.stack_volumes.run_cmd", fake_run)

    wt = tmp_path / ".worktrees" / "ds_180"
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) != 0

    for expected in ("postgres_data", "django_media", "caddy_data", "postgres_conf", "pgbackrest_conf"):
        assert any(n.endswith(expected) for n in attempted), f"{expected} never attempted: {attempted}"
    assert wt.is_dir(), "checkout must survive so the wipe can be re-run"
    err = capsys.readouterr().err
    assert "could not be removed" in err
    assert "re-run" in err


def test_worktree_remove_wipe_dry_run_removes_nothing(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, _, removed = _wipe_recording_repo(tmp_path, monkeypatch)
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True, dry_run=True) == 0
    assert removed == []


def _worktree_branch_tag(worktree: Path) -> str:
    out = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip().replace("/", "-")


def _wipe_image_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    images: tuple[str, ...],
    image_rm_stderr: str = "",
):
    """A worktree whose resolved compose config has services using ``images``.

    ``{project}-<service>`` becomes a build-only service (``build:``, no ``image:``); any other
    ref becomes a service's ``image:``. ``{tag}`` and ``{project}`` become the worktree's branch
    tag and compose project, known only once it exists. Records `docker image rm`.
    Returns ``(config, compose_calls, image_rms, tag)``.
    """
    config, compose_calls, _removed = _wipe_recording_repo(tmp_path, monkeypatch)
    wt = tmp_path / ".worktrees" / "ds_180"
    tag = _worktree_branch_tag(wt)
    overlay = load_worktree_overlay(wt)
    assert overlay is not None
    project = overlay.compose_project_name
    services: dict[str, dict[str, str]] = {}
    for i, raw in enumerate(images):
        ref = raw.format(tag=tag, project=project)
        if raw.startswith("{project}-"):
            services[ref[len(project) + 1 :].split(":", 1)[0]] = {"build": "."}
        else:
            services[f"svc{i}"] = {"image": ref}
    monkeypatch.setattr(
        "catalpa_tooling.worktree.load_compose_config",
        lambda *a, **k: {"services": services},
    )
    image_rms: list[str] = []

    def fake_run(cmd, **kwargs):
        if list(cmd[:3]) == ["docker", "image", "rm"]:
            image_rms.append(cmd[3])
            rc = 1 if image_rm_stderr else 0
            return subprocess.CompletedProcess(list(cmd), rc, stdout="", stderr=image_rm_stderr)
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.stack_volumes.run_cmd", fake_run)
    return config, compose_calls, image_rms, tag


def test_worktree_remove_wipe_drops_the_images_only_this_worktree_has(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project's own builds (#165) and branch-tagged named images (#177); nothing shared."""
    config, compose_calls, image_rms, tag = _wipe_image_repo(
        tmp_path,
        monkeypatch,
        images=(
            "{project}-frontend_portal",
            "ghcr.io/org/app-postgres:{tag}",
            "ghcr.io/org/app-django:{tag}",
            "ghcr.io/org/app-django:{tag}",
            "caddy:2",
            "app_compose_dev-frontend_portal",  # the main stack's build, not ours
        ),
    )

    project = load_worktree_overlay(tmp_path / ".worktrees" / "ds_180").compose_project_name
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0

    # compose's own `--rmi local` would also remove tagged `image:` refs on Compose v5 (#181).
    down = next(c for c in compose_calls if "down" in c)
    assert "--rmi" not in down
    assert image_rms == [
        f"{project}-frontend_portal",
        f"ghcr.io/org/app-postgres:{tag}",
        f"ghcr.io/org/app-django:{tag}",
    ]


def test_worktree_remove_without_wipe_keeps_images(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, compose_calls, image_rms, _tag = _wipe_image_repo(
        tmp_path, monkeypatch, images=("ghcr.io/org/app-postgres:{tag}",)
    )
    assert worktree_remove(config, slug="ds_180", wipe=False, yes=True) == 0
    assert all("--rmi" not in c for c in compose_calls)
    assert image_rms == []


def test_worktree_remove_wipe_keeps_images_with_a_tag_it_cannot_own(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An `image_tag` from config may be the main checkout's too, so it is never removed.

    The project's own builds still go: their name is the worktree's whatever the tag.
    """
    config, compose_calls, image_rms, _tag = _wipe_image_repo(
        tmp_path,
        monkeypatch,
        images=("ghcr.io/org/app-postgres:v1.2.3", "{project}-frontend_portal:v1.2.3"),
    )
    real_load = load_managed_deploy_context

    def pinned_ctx(*a, **k):
        ctx = real_load(*a, **k)
        if ctx is not None:
            ctx.env_add["STACK_IMAGE_TAG"] = "v1.2.3"
        return ctx

    monkeypatch.setattr("catalpa_tooling.worktree.load_managed_deploy_context", pinned_ctx)
    project = load_worktree_overlay(tmp_path / ".worktrees" / "ds_180").compose_project_name
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0
    assert all("--rmi" not in c for c in compose_calls)
    assert image_rms == [f"{project}-frontend_portal"]


def test_worktree_remove_wipe_image_failure_does_not_fail_the_wipe(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _calls, image_rms, tag = _wipe_image_repo(
        tmp_path,
        monkeypatch,
        images=("ghcr.io/org/app-postgres:{tag}",),
        image_rm_stderr="conflict: image is in use",
    )

    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0
    assert image_rms == [f"ghcr.io/org/app-postgres:{tag}"]
    assert "images were left behind" in capsys.readouterr().err


def test_worktree_remove_wipe_dry_run_lists_images_and_removes_none(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _calls, image_rms, tag = _wipe_image_repo(
        tmp_path, monkeypatch, images=("ghcr.io/org/app-postgres:{tag}",)
    )

    capsys.readouterr()
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True, dry_run=True) == 0
    err = capsys.readouterr().err
    assert "--rmi" not in err
    assert f"dry-run: docker image rm ghcr.io/org/app-postgres:{tag}" in err
    assert image_rms == []


def test_worktree_remove_dry_run_does_not_claim_it_removed_anything(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """#108: `--dry-run` is read as a preview of a real `--wipe`; it must not report a removal."""
    config, _, _ = _wipe_recording_repo(tmp_path, monkeypatch)
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True, dry_run=True) == 0
    err = capsys.readouterr().err
    assert "Would remove worktree" in err
    assert "Removed worktree" not in err


def test_worktree_remove_without_dry_run_still_reports_the_removal(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    config, _, _ = _wipe_recording_repo(tmp_path, monkeypatch)
    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0
    err = capsys.readouterr().err
    assert "Removed worktree" in err
    assert "Would remove worktree" not in err


# --- issues #108 and #165: the dry run lists what the real --wipe removes, images included ----

_WIPE_COMPOSE = """\
services:
  django:
    build: .
    image: ghcr.io/example/app-django:latest
    volumes:
      - django_media:/app/media
      - django_private_uploads:/app/private_uploads
  frontend_portal:
    build: ./frontend
  redis:
    image: redis:8-alpine
volumes:
  django_media:
  django_private_uploads:
  django_static:
  renamed:
    name: custom_static_name
  shared:
    name: shared_with_main_stack
  postgres_data:
    external: true
"""


def _wipe_repo_with_compose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A worktree whose compose file has Compose-owned volumes and a build-only service.

    Records every ``docker volume rm`` / ``docker image rm`` the real run issues. Docker reports
    the project's label on every declared volume except ``shared_with_main_stack`` (a fixed
    ``name:`` the main stack created), plus one labelled volume the compose file no longer
    declares (a renamed key left from an older file).
    """
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    (tmp_path / "compose.dev.yaml").write_text(_WIPE_COMPOSE, encoding="utf-8")
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="ds_180", dry_run=False, seed=False) == 0
    overlay = load_worktree_overlay(tmp_path / ".worktrees" / "ds_180")
    assert overlay is not None
    project = overlay.compose_project_name

    compose_calls: list[tuple] = []
    removed: list[tuple[str, str]] = []

    def fake_run(cmd, **kwargs):
        cmd = list(cmd)
        if cmd[:3] == ["docker", "volume", "ls"]:
            labelled = [
                f"{project}_django_media",
                f"{project}_django_private_uploads",
                f"{project}_django_static",
                "custom_static_name",
                f"{project}_old_key",
            ]
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(labelled) + "\n", stderr="")
        if cmd[:3] in (["docker", "volume", "rm"], ["docker", "image", "rm"]):
            removed.append((cmd[1], cmd[3]))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fake_compose(*args, **kwargs):
        compose_calls.append(args)
        return subprocess.CompletedProcess(list(args), 0)

    # Raw-YAML path: the test must not depend on a Docker CLI being installed.
    monkeypatch.setattr("catalpa_tooling.worktree.load_compose_config", lambda *a, **k: None)
    monkeypatch.setattr("catalpa_tooling.worktree._compose", fake_compose)
    monkeypatch.setattr("catalpa_tooling.stack_volumes.run_cmd", fake_run)
    return config, project, compose_calls, removed


def _dry_run_targets(err: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for line in err.splitlines():
        parts = line.split()
        if parts[:2] == ["dry-run:", "docker"] and parts[3:4] == ["rm"]:
            out.append((parts[2], parts[4]))
    return out


def test_worktree_remove_wipe_dry_run_lists_exactly_what_the_real_run_removes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """#108: the preview named only the external: volumes and missed what `down -v` takes."""
    config, project, _, removed = _wipe_repo_with_compose(tmp_path, monkeypatch)

    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True, dry_run=True) == 0
    assert removed == [], "a dry run must not remove anything"
    previewed = _dry_run_targets(capsys.readouterr().err)

    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0

    assert previewed == removed, "dry run and real run disagree"
    volumes = {name for kind, name in removed if kind == "volume"}
    # Compose-owned volumes `down -v` deletes — the ones the old preview left out.
    assert f"{project}_django_private_uploads" in volumes
    assert f"{project}_django_static" in volumes
    assert "custom_static_name" in volumes, "a volume's `name:` must be honoured"
    # A fixed `name:` labelled with another project (the main stack) is shared: keep it.
    assert "shared_with_main_stack" not in volumes
    # A labelled leftover the file no longer declares.
    assert f"{project}_old_key" in volumes
    # The external: volumes Compose never deletes (#64).
    for suffix in ("postgres_data", "caddy_data", "postgres_conf", "pgbackrest_conf"):
        assert any(v.endswith(suffix) for v in volumes), f"{suffix} missing: {volumes}"
    assert len(volumes) == len([n for k, n in removed if k == "volume"]), "removed twice"


def test_worktree_remove_wipe_removes_only_the_images_the_stack_built(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#165: build-only services get `<project>-<service>` images that nothing else removes.

    A service that names its `image:` shares it with the main stack and sibling worktrees, so
    it must be left alone even though it also has `build:`.
    """
    config, project, compose_calls, removed = _wipe_repo_with_compose(tmp_path, monkeypatch)

    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0

    images = [name for kind, name in removed if kind == "image"]
    assert images == [f"{project}-frontend_portal"]
    assert "down" in compose_calls[0] and "-v" in compose_calls[0]


def test_worktree_remove_wipe_does_not_keep_the_checkout_for_a_stuck_image(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """An image holds no data; failing to remove one warns rather than blocking the remove."""
    config, _, _, _ = _wipe_repo_with_compose(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        cmd = list(cmd)
        if cmd[:3] == ["docker", "image", "rm"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="image is being used")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.stack_volumes.run_cmd", fake_run)

    assert worktree_remove(config, slug="ds_180", wipe=True, yes=True) == 0
    assert not (tmp_path / ".worktrees" / "ds_180").exists()
    assert "images were left behind" in capsys.readouterr().err


def test_worktree_remove_without_wipe_keeps_built_images(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    config, project, _, removed = _wipe_repo_with_compose(tmp_path, monkeypatch)
    assert worktree_remove(config, slug="ds_180", yes=True) == 0
    assert removed == []
    assert f"reference='{project}-*'" in capsys.readouterr().err


# --- `remove` without --wipe must still stop the stack ----------------------------------------


def test_worktree_remove_stops_the_stack_but_keeps_volumes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """Retiring the checkout must not leave containers running for a project nothing can name.

    Volumes are a different question: the user did not ask for the data to go, so it stays —
    but the command says so, and says how to reclaim it.
    """
    config, compose_calls, removed = _wipe_recording_repo(tmp_path, monkeypatch)

    assert worktree_remove(config, slug="ds_180", yes=True) == 0

    assert compose_calls, "no compose call — the stack would be left running"
    assert "down" in compose_calls[0]
    assert "-v" not in compose_calls[0], "plain remove must not destroy volumes"
    assert removed == [], f"plain remove must not delete volumes, removed {removed}"
    assert not (tmp_path / ".worktrees" / "ds_180").exists()

    err = capsys.readouterr().err
    assert "--wipe" in err, "must point at the flag that would have reclaimed the volumes"
    assert "docker volume rm" in err, "must give a reclaim command for the kept volumes"


def test_worktree_remove_keep_stack_preserves_the_old_behaviour(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The escape hatch for anyone who was relying on remove leaving the stack up."""
    config, compose_calls, removed = _wipe_recording_repo(tmp_path, monkeypatch)

    assert worktree_remove(config, slug="ds_180", keep_stack=True, yes=True) == 0

    assert compose_calls == [], f"--keep-stack must not touch the stack, got {compose_calls}"
    assert removed == []
    assert not (tmp_path / ".worktrees" / "ds_180").exists()


def test_worktree_remove_keeps_the_checkout_when_the_stack_will_not_stop(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed `down` must not retire the checkout — that is how orphans are born."""
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="ds_180", dry_run=False, seed=False) == 0

    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 1),
    )

    assert worktree_remove(config, slug="ds_180", yes=True) != 0
    assert (tmp_path / ".worktrees" / "ds_180").is_dir(), "checkout must survive a failed down"


# --- issue #184: `worktree remove` must take the stack's routes out of the shared proxy -------


def _record_proxy_deletes(
    monkeypatch: pytest.MonkeyPatch, *, status: int = 200, running: bool = True
) -> list[str]:
    """A running proxy whose admin API records each request; returns the DELETE paths."""
    deleted: list[str] = []

    def fake_admin(method, path, **kwargs):
        assert method == "DELETE", f"unexpected admin request {method} {path}"
        deleted.append(path)
        return status, "boom" if status >= 400 else ""

    monkeypatch.setattr(
        "catalpa_tooling.local_proxy.proxy_container_id", lambda: "abc123" if running else ""
    )
    monkeypatch.setattr("catalpa_tooling.local_proxy._admin_request", fake_admin)
    return deleted


def _worktree_route_ids(tmp_path: Path, slug: str) -> tuple[set[str], set[str]]:
    """``(worktree route ids, main checkout route ids)`` for the dev env, LAN ones included."""
    from catalpa_tooling.local_proxy import local_proxy_routes

    wt_config = load_project_config(tmp_path / ".worktrees" / slug)
    wt_ctx = load_managed_deploy_context(wt_config, "dev")
    main_ctx = load_managed_deploy_context(
        load_project_config(tmp_path), "dev", apply_worktree=False
    )
    assert wt_ctx is not None and main_ctx is not None
    ids = []
    for cfg, ctx in ((wt_config, wt_ctx), (load_project_config(tmp_path), main_ctx)):
        routes = local_proxy_routes(
            ctx.info, cfg, "dev", ctx.env_add["COMPOSE_PROJECT_NAME"], env_add=ctx.env_add
        )
        ids.append({r.route_id for r in routes})
    return ids[0], ids[1]


@pytest.mark.parametrize("wipe", [False, True], ids=["remove", "wipe"])
def test_worktree_remove_drops_only_its_own_proxy_routes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    wipe: bool,
) -> None:
    """Both modes left every route, local and LAN, answering 502 for a dead upstream."""
    monkeypatch.setattr("catalpa_tooling.local_proxy.lan_access_enabled", lambda info: True)
    monkeypatch.setattr("catalpa_tooling.local_proxy.detect_dev_lan_ipv4", lambda: ["192.168.1.42"])
    config, _calls, _removed = _wipe_recording_repo(tmp_path, monkeypatch)
    wt_ids, main_ids = _worktree_route_ids(tmp_path, "ds_180")
    assert any("-lan-" in rid for rid in wt_ids), "test setup must include LAN routes"
    assert wt_ids.isdisjoint(main_ids)
    deleted = _record_proxy_deletes(monkeypatch)

    assert worktree_remove(config, slug="ds_180", wipe=wipe, yes=True) == 0

    assert set(deleted) == {f"/id/{rid}" for rid in wt_ids}
    assert not any(path.removeprefix("/id/") in main_ids for path in deleted)


def test_worktree_remove_dry_run_removes_no_proxy_routes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _calls, _removed = _wipe_recording_repo(tmp_path, monkeypatch)
    wt_ids, _main_ids = _worktree_route_ids(tmp_path, "ds_180")
    deleted = _record_proxy_deletes(monkeypatch)

    capsys.readouterr()
    assert worktree_remove(config, slug="ds_180", yes=True, dry_run=True) == 0

    assert deleted == []
    err = capsys.readouterr().err
    for rid in wt_ids:
        assert f"dry-run: would DELETE /id/{rid}" in err


def test_worktree_remove_skips_routes_quietly_when_the_proxy_is_not_running(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _calls, _removed = _wipe_recording_repo(tmp_path, monkeypatch)
    deleted = _record_proxy_deletes(monkeypatch, running=False)

    assert worktree_remove(config, slug="ds_180", yes=True) == 0

    assert deleted == []
    assert "proxy" not in capsys.readouterr().err.lower()
    assert not (tmp_path / ".worktrees" / "ds_180").exists()


def test_worktree_remove_route_failure_warns_but_still_removes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The stack is already down; a stuck route must not strand the checkout."""
    config, _calls, _removed = _wipe_recording_repo(tmp_path, monkeypatch)
    deleted = _record_proxy_deletes(monkeypatch, status=500)

    assert worktree_remove(config, slug="ds_180", yes=True) == 0

    assert deleted, "every route must still be attempted"
    err = capsys.readouterr().err
    assert "Failed to remove local proxy route" in err
    assert "local proxy routes were left behind" in err
    assert not (tmp_path / ".worktrees" / "ds_180").exists()


def test_worktree_remove_failed_down_keeps_the_proxy_routes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The routes go with the stack: a re-run after a failed `down` removes both."""
    config, _calls, _removed = _wipe_recording_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 1),
    )
    deleted = _record_proxy_deletes(monkeypatch)

    assert worktree_remove(config, slug="ds_180", yes=True) != 0
    assert deleted == []


# --- issue #62: the worktree stack must run the worktree's code, whatever the cwd -------------


def _worktree_with_stack(tmp_path: Path) -> tuple[object, Path]:
    """A main checkout plus a real worktree checkout, both with a compose file."""
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="mount_probe", dry_run=False, seed=False) == 0
    return config, tmp_path / ".worktrees" / "mount_probe"


@pytest.mark.parametrize("run_from", ["main", "worktree"])
def test_worktree_up_targets_the_worktree_compose_file_from_any_cwd(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    run_from: str,
) -> None:
    """`dk worktree up` must not depend on the process cwd.

    `_compose` never chdirs, so a repo-relative `-f` resolved against the caller's cwd. Driven
    from the main checkout — the documented workflow — the worktree stack picked up the main
    checkout's compose file and, through its relative binds, the main checkout's *source code*,
    while COMPOSE_PROJECT_NAME still said "worktree". Silent, and every cheap identity signal
    looked correct.
    """
    from catalpa_tooling.worktree import worktree_up

    config, wt_root = _worktree_with_stack(tmp_path)
    monkeypatch.chdir(tmp_path if run_from == "main" else wt_root)

    compose_calls: list[str] = []

    def fake_compose(compose_file, *args, **kwargs):
        compose_calls.append(str(compose_file))
        return subprocess.CompletedProcess([str(compose_file), *args], 0)

    monkeypatch.setattr("catalpa_tooling.compose._compose", fake_compose)
    monkeypatch.setattr("catalpa_tooling.env_handlers._compose", fake_compose)
    monkeypatch.setattr("catalpa_tooling.local_proxy.ensure_proxy_running", lambda **_: 0)
    monkeypatch.setattr("catalpa_tooling.worktree.ensure_proxy_running", lambda **_: 0)
    monkeypatch.setattr(
        "catalpa_tooling.env_handlers.ensure_stack_matches_checkout", lambda *a, **k: (0, None)
    )
    monkeypatch.setattr(
        "catalpa_tooling.env_handlers.sync_local_proxy_for_compose_action", lambda *a, **k: 0
    )
    monkeypatch.setattr("catalpa_tooling.env_handlers._ensure_stack_volumes", lambda *a, **k: 0)
    monkeypatch.setattr(
        "catalpa_tooling.env_handlers._ensure_local_stack_images_built", lambda *a, **k: 0
    )
    monkeypatch.setattr("catalpa_tooling.env_handlers.materialize_configs", lambda *a, **k: 0)

    assert worktree_up(config, slug="mount_probe", dry_run=False) == 0

    assert compose_calls, "no compose invocation captured"
    target = Path(compose_calls[0])
    assert target.is_absolute(), f"relative -f resolves against cwd, not the worktree: {target}"
    assert target == (wt_root / "compose.dev.yaml").resolve(), (
        f"worktree stack pointed at {target}, not the worktree's own compose file"
    )


def test_resolve_compose_file_is_absolute_and_rooted_at_its_config(
    tmp_path: Path, isolated_tooling: None
) -> None:
    """The main checkout and a worktree must resolve to their *own* compose files."""
    from catalpa_tooling.managed_deploy_env import resolve_compose_file_from_info

    config, wt_root = _worktree_with_stack(tmp_path)
    info = yaml.safe_load(
        (tmp_path / "docker" / "envs" / "dev" / "info.yaml").read_text(encoding="utf-8")
    )
    wt_config = load_project_config(wt_root)

    main_target = resolve_compose_file_from_info(info, config)
    wt_target = resolve_compose_file_from_info(info, wt_config)

    assert Path(main_target).is_absolute() and Path(wt_target).is_absolute()
    assert Path(main_target) == (tmp_path / "compose.dev.yaml").resolve()
    assert Path(wt_target) == (wt_root / "compose.dev.yaml").resolve()
    assert main_target != wt_target, "both checkouts resolved to the same compose file"


def test_worktree_up_dry_run_reports_the_worktree_identity(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """`--dry-run` is the natural "which stack am I pointed at?" check.

    The early exit skips the context load to avoid a SOPS decrypt, and the overlay is applied in
    there — so it answered with the *main* env's origin while the real run used the worktree's.
    That actively obstructed diagnosing the mount bug above.
    """
    from catalpa_tooling.worktree import worktree_up

    config, wt_root = _worktree_with_stack(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("catalpa_tooling.worktree.ensure_proxy_running", lambda **_: 0)

    assert worktree_up(config, slug="mount_probe", dry_run=True) == 0

    err = capsys.readouterr().err
    assert "worktree overlay:" in err, "no hint that an overlay applies to this stack"
    assert "app_compose_dev_mount_probe" in err
    assert "minimal-dev-mount-probe.localdev.temp.build" in err


def test_worktree_up_dry_run_does_not_write_agents_local(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dry run must not touch the tree; the refreshed content differs when paths have moved."""
    from catalpa_tooling.worktree import worktree_up

    config, wt_root = _worktree_with_stack(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("catalpa_tooling.worktree.ensure_proxy_running", lambda **_: 0)

    agents = wt_root / AGENTS_LOCAL_NAME
    agents.write_text("sentinel\n", encoding="utf-8")
    before = agents.stat().st_mtime_ns

    assert worktree_up(config, slug="mount_probe", dry_run=True) == 0

    assert agents.read_text(encoding="utf-8") == "sentinel\n"
    assert agents.stat().st_mtime_ns == before


def _seedable_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slug: str = "feat-a"
) -> tuple[ProjectConfigT, Path]:
    """Main checkout with one worktree, and `_compose` stubbed out."""
    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 0),
    )
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug=slug, dry_run=False, seed=False) == 0
    return config, tmp_path / ".worktrees" / sanitize_worktree_slug(slug)


def test_worktree_seed_media_copies_between_volumes(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy reaches the stack's named volume, not a host directory (#88)."""
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    calls: list[dict] = []
    src_media, dst_media = _patch_media_transfer(monkeypatch, calls)

    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0

    assert len(calls) == 1
    call = calls[0]
    assert call["src_media"] == src_media
    assert call["dst_media"] == dst_media
    # The destination env must name the worktree's compose project, or the copy lands
    # in the main checkout's volume.
    assert call["dst_env"]["COMPOSE_PROJECT_NAME"] == "app_compose_dev_feat_a"
    assert call["src_env"]["COMPOSE_PROJECT_NAME"] != "app_compose_dev_feat_a"
    # The staging directory lives under the session tmpdir and is cleaned up afterwards.
    assert call["media_dir"].name == "media"
    assert not call["media_dir"].exists()


def test_worktree_seed_skips_an_empty_source_without_failing(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A project with no media is legitimate: skip, say so, exit 0 (#88)."""
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    calls: list[dict] = []
    _patch_media_transfer(monkeypatch, calls, source_has_content=False)

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0

    assert calls == []
    err = capsys.readouterr().err
    assert "skipped" in err
    assert "app_compose_dev_django_media" in err
    assert "media copy done" not in err


def test_worktree_seed_summary_reports_each_step(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The final line is built from the outcomes, not asserted (#88)."""
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [], source_has_content=False)

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0
    err = capsys.readouterr().err
    assert "worktree seed: complete (db: not requested; media: skipped" in err

    _patch_media_transfer(monkeypatch, [], source_has_content=True)
    monkeypatch.setattr(
        "catalpa_tooling.worktree._seed_database",
        lambda *a, **k: (0, "restored"),
    )
    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=True, yes=True) == 0
    err = capsys.readouterr().err
    assert "worktree seed: complete (db: restored; media: copied volume " in err


def test_worktree_seed_dry_run_prints_both_storages(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    calls: list[dict] = []
    _patch_media_transfer(monkeypatch, calls)

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, dry_run=True, yes=True) == 0
    err = capsys.readouterr().err
    assert "volume app_compose_dev_django_media" in err
    assert "volume app_compose_dev_feat_a_django_media" in err
    assert calls == []


def test_worktree_seed_media_failure_is_fatal(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [], transfer_rc=3)
    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 3


def _with_seed_volumes(config: ProjectConfigT, wt: Path, keys: list[str]) -> None:
    """Add ``worktree.seed_volumes`` to the worktree's tooling.yaml (the seed reads that one)."""
    del config
    tooling = wt / "tooling.yaml"
    tooling.write_text(
        tooling.read_text(encoding="utf-8")
        + yaml.safe_dump({"worktree": {"seed_volumes": keys}}),
        encoding="utf-8",
    )


def test_worktree_seed_volumes_config_parses_and_dedupes(tmp_path: Path) -> None:
    write_minimal_tooling_tree(tmp_path)
    assert load_project_config(tmp_path).worktree.seed_volumes == ()
    _with_seed_volumes(load_project_config(tmp_path), tmp_path, ["private_uploads", "docs", "docs"])
    assert load_project_config(tmp_path).worktree.seed_volumes == ("private_uploads", "docs")


def test_worktree_seed_volumes_config_rejects_bad_key(tmp_path: Path) -> None:
    write_minimal_tooling_tree(tmp_path)
    _with_seed_volumes(load_project_config(tmp_path), tmp_path, ["not a volume"])
    with pytest.raises(ProjectConfigError, match="worktree.seed_volumes"):
        load_project_config(tmp_path)


def test_worktree_seed_copies_every_listed_volume(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Files outside the media volume reach the worktree too, each with its own line (#103)."""
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _with_seed_volumes(config, wt, ["django_media", "private_uploads", "public_documents"])
    calls: list[dict] = []
    _patch_media_transfer(
        monkeypatch,
        calls,
        stack_volumes={
            "django_media": "django_media",
            "private_uploads": "private_uploads",
            "public_documents": "public_documents",
        },
    )

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0

    pairs = [(c["src_media"].location, c["dst_media"].location) for c in calls]
    assert pairs == [
        ("app_compose_dev_django_media", "app_compose_dev_feat_a_django_media"),
        ("app_compose_dev_private_uploads", "app_compose_dev_feat_a_private_uploads"),
        ("app_compose_dev_public_documents", "app_compose_dev_feat_a_public_documents"),
    ]
    assert len({c["media_dir"] for c in calls}) == 3
    err = capsys.readouterr().err
    assert "worktree seed: volume private_uploads copied volume " in err
    assert "; volume public_documents: copied volume app_compose_dev_public_documents" in err


def test_worktree_seed_includes_restic_data_volumes(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What restic backs up holds files the database refers to, so it is seeded by default."""
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    tooling = wt / "tooling.yaml"
    text = tooling.read_text(encoding="utf-8")
    assert "  zabbix:" in text
    tooling.write_text(
        text.replace(
            "  zabbix:",
            "  restic:\n    data_volumes: [django_media, private_uploads]\n  zabbix:",
        ),
        encoding="utf-8",
    )
    _with_seed_volumes(config, wt, ["private_uploads", "scratch"])
    calls: list[dict] = []
    _patch_media_transfer(
        monkeypatch,
        calls,
        stack_volumes={"private_uploads": "private_uploads", "scratch": "scratch"},
    )

    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0
    assert [c["dst_media"].location for c in calls] == [
        "app_compose_dev_feat_a_django_media",
        "app_compose_dev_feat_a_private_uploads",
        "app_compose_dev_feat_a_scratch",
    ]


def test_worktree_seed_reports_a_listed_volume_the_stack_lacks(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _with_seed_volumes(config, wt, ["gone"])
    calls: list[dict] = []
    _patch_media_transfer(monkeypatch, calls)

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0
    assert len(calls) == 1
    err = capsys.readouterr().err
    assert "volume gone: skipped, not declared" in err


def test_worktree_seed_names_web_volumes_it_does_not_copy(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Without the setting, an unseeded file volume is named, not passed over silently (#103)."""
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(
        monkeypatch,
        [],
        stack_volumes={"django_media": "django_media", "private_uploads": "private_uploads"},
        web_mounts=("django_media", "private_uploads"),
    )

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, dry_run=True, yes=True) == 0
    err = capsys.readouterr().err
    assert "volume private_uploads is mounted by the web service but not seeded" in err
    assert "volume django_media is mounted" not in err


def test_worktree_seed_dry_run_lists_extra_volumes(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _with_seed_volumes(config, wt, ["private_uploads"])
    calls: list[dict] = []
    _patch_media_transfer(
        monkeypatch,
        calls,
        stack_volumes={"private_uploads": "private_uploads"},
        web_mounts=("private_uploads",),
    )

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=False, dry_run=True, yes=True) == 0
    err = capsys.readouterr().err
    assert (
        "dry-run: volume private_uploads volume app_compose_dev_private_uploads → "
        "volume app_compose_dev_feat_a_private_uploads"
    ) in err
    assert "not seeded" not in err
    assert calls == []


def _record_volume_docker(
    monkeypatch: pytest.MonkeyPatch, *, existing: frozenset[str] | set[str] = frozenset()
) -> tuple[list[list[str]], list[str]]:
    """Run the real destination ensure against a fake Docker.

    Returns ``(docker_cmds, stack_ensures)``: the argv of every ``docker volume`` call
    ``_ensure_volume`` made, and the volume each stack-wide ensure was asked to cover.
    """
    # Undo `_patch_media_transfer`'s stub: this is the code under test.
    monkeypatch.setattr(
        "catalpa_tooling.worktree._ensure_destination_media_volume",
        _ensure_destination_media_volume,
    )
    monkeypatch.setattr(
        "catalpa_tooling.dk_transfer._docker_volume_exists",
        lambda name, env: name in existing,
    )
    stack_ensures: list[str] = []
    monkeypatch.setattr(
        "catalpa_tooling.env_handlers._ensure_stack_volumes",
        lambda *a, **k: stack_ensures.append("stack") or 0,
    )
    docker_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        docker_cmds.append(list(cmd))
        rc = 0 if cmd[:3] == ["docker", "volume", "create"] else 1
        return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.stack_volumes.run_cmd", fake_run)
    return docker_cmds, stack_ensures


def test_worktree_seed_creates_a_seed_volume_a_never_upd_stack_lacks(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new worktree has no volume a compose `up` would make; the seed makes it, labelled (#177)."""
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _with_seed_volumes(config, wt, ["private_uploads"])
    calls: list[dict] = []
    _patch_media_transfer(
        monkeypatch, calls, stack_volumes={"private_uploads": "private_uploads"}
    )
    docker_cmds, stack_ensures = _record_volume_docker(monkeypatch)

    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0

    creates = [c for c in docker_cmds if c[:3] == ["docker", "volume", "create"]]
    assert creates == [
        [
            "docker",
            "volume",
            "create",
            "--label",
            "com.docker.compose.project=app_compose_dev_feat_a",
            "--label",
            "com.docker.compose.volume=private_uploads",
            "app_compose_dev_feat_a_private_uploads",
        ]
    ]
    # The media volume still goes through the stack-wide ensure, and only it does.
    assert stack_ensures == ["stack"]
    assert [c["dst_media"].location for c in calls] == [
        "app_compose_dev_feat_a_django_media",
        "app_compose_dev_feat_a_private_uploads",
    ]


def test_worktree_seed_leaves_an_existing_seed_volume_alone(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _with_seed_volumes(config, wt, ["private_uploads"])
    _patch_media_transfer(monkeypatch, [], stack_volumes={"private_uploads": "private_uploads"})
    docker_cmds, stack_ensures = _record_volume_docker(
        monkeypatch,
        existing={"app_compose_dev_feat_a_django_media", "app_compose_dev_feat_a_private_uploads"},
    )

    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0
    assert docker_cmds == []
    assert stack_ensures == []


def test_worktree_seed_creates_a_seed_volume_as_compose_declares_it(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Driver, options and labels carry over, so compose sees the volume it declared."""
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _with_seed_volumes(config, wt, ["scratch"])
    _patch_media_transfer(
        monkeypatch,
        [],
        stack_volumes={"scratch": "scratch"},
        specs={
            "scratch": {
                "driver": "local",
                "driver_opts": {"type": "tmpfs", "device": "tmpfs"},
                "labels": {"tier": "files"},
            }
        },
    )
    docker_cmds, _ = _record_volume_docker(
        monkeypatch, existing={"app_compose_dev_feat_a_django_media"}
    )

    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0
    (create,) = [c for c in docker_cmds if c[:3] == ["docker", "volume", "create"]]
    assert create[3:-1] == [
        "--driver",
        "local",
        "--opt",
        "type=tmpfs",
        "--opt",
        "device=tmpfs",
        "--label",
        "tier=files",
        "--label",
        "com.docker.compose.project=app_compose_dev_feat_a",
        "--label",
        "com.docker.compose.volume=scratch",
    ]


def test_resolve_stack_volumes_keeps_each_volume_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalpa_tooling.media_storage import resolve_stack_volumes

    write_minimal_tooling_tree(tmp_path)
    config = load_project_config(tmp_path)
    compose = tmp_path / "compose.probe.yaml"
    compose.write_text(
        yaml.safe_dump(
            {
                "services": {"web": {"volumes": ["scratch:/scratch"]}},
                "volumes": {"scratch": {"driver_opts": {"type": "tmpfs"}}, "plain": None},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "catalpa_tooling.media_storage.load_compose_config", lambda *a, **k: None
    )

    vols = resolve_stack_volumes(
        compose_file=str(compose), env={"COMPOSE_PROJECT_NAME": "probe"}, config=config
    )
    assert vols.specs == {"scratch": {"driver_opts": {"type": "tmpfs"}}, "plain": {}}
    assert vols.names["scratch"] == "probe_scratch"


def test_worktree_seed_from_a_worktree_says_it_reads_the_main_stack(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    assert worktree_create(config, slug="other", dry_run=False, seed=False) == 0
    other = tmp_path / ".worktrees" / "other"
    _patch_media_transfer(monkeypatch, [])

    capsys.readouterr()
    assert (
        worktree_seed(
            config, slug="feat_a", do_db=False, from_path=other, dry_run=True, yes=True
        )
        == 0
    )
    err = capsys.readouterr().err
    assert f"--from {other.resolve()} is worktree 'other'" in err
    assert "reads the main checkout's `dev` stack" in err

    capsys.readouterr()
    assert (
        worktree_seed(
            config, slug="feat_a", do_db=False, from_path=tmp_path, dry_run=True, yes=True
        )
        == 0
    )
    assert "is worktree" not in capsys.readouterr().err


def test_media_seeded_reads_the_stack_volume(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`seeded` used to read the host tree, so a volume project always reported false."""
    from catalpa_tooling.worktree import _media_seeded

    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    del config
    wt_config = load_project_config(wt)
    overlay = load_worktree_overlay(wt)
    assert overlay is not None

    storage = MediaStorage(MediaStorageKind.VOLUME, "app_compose_dev_feat_a_django_media")
    monkeypatch.setattr(
        "catalpa_tooling.worktree._worktree_media_storage",
        lambda *a, **k: (storage, {"COMPOSE_PROJECT_NAME": "app_compose_dev_feat_a"}),
    )

    # The host tree is empty either way; only the volume decides.
    for has_content, expected in ((True, True), (False, False), (None, False)):
        monkeypatch.setattr(
            "catalpa_tooling.worktree.media_storage_has_content",
            lambda s, e, **k: has_content,
        )
        assert _media_seeded(wt_config, overlay) is expected


def _rev_parse(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "rev-parse", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_worktree_create_records_base_ref_and_commit(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    main_branch = _rev_parse(tmp_path, "--abbrev-ref", "HEAD")
    subprocess.run(["git", "branch", "release-x"], cwd=tmp_path, check=True)
    config = load_project_config(tmp_path)

    assert worktree_create(config, slug="from-head", dry_run=False, seed=False) == 0
    assert worktree_create(
        config, slug="from-rel", base_branch="release-x", dry_run=False, seed=False
    ) == 0

    head = load_worktree_overlay(tmp_path / ".worktrees" / "from_head")
    assert head is not None
    assert head.base_ref == main_branch  # HEAD resolves to the checked-out branch
    assert head.base_commit == _rev_parse(tmp_path, "HEAD")
    rel = load_worktree_overlay(tmp_path / ".worktrees" / "from_rel")
    assert rel is not None
    assert rel.base_ref == "release-x"
    assert rel.base_commit == _rev_parse(tmp_path, "release-x")


def _plain_git_worktree(main: Path, name: str, branch: str) -> Path:
    """A checkout under ``.worktrees/`` made with plain git (no dk overlay), e.g. an agent's."""
    path = main / ".worktrees" / name
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", branch, str(path)], cwd=main, check=True
    )
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "on branch"], cwd=path, check=True
    )
    return path


def test_worktree_create_from_a_plain_git_worktree_lands_under_main(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 0),
    )
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    agent = _plain_git_worktree(tmp_path, "agent", "chore/agent")
    config = load_project_config(agent)

    assert worktree_create(config, slug="s", dry_run=False, seed=False) == 0

    assert not (agent / ".worktrees" / "s").exists()  # not nested
    overlay = load_worktree_overlay(tmp_path / ".worktrees" / "s")
    assert overlay is not None
    assert overlay.base_ref == "chore/agent"  # the branch the agent checkout is on
    assert overlay.base_commit == _rev_parse(agent, "HEAD")

    from catalpa_tooling.worktree import worktree_remove

    assert worktree_remove(config, slug="s", yes=True) == 0
    assert not (tmp_path / ".worktrees" / "s").exists()


def test_worktree_remove_finds_one_nested_by_an_older_create(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose",
        lambda *a, **k: subprocess.CompletedProcess(list(a), 0),
    )
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    agent = _plain_git_worktree(tmp_path, "agent", "chore/agent")
    config = load_project_config(agent)
    import catalpa_tooling.worktree as wt_mod

    real_parent = wt_mod.resolve_parent_repo_root
    # Before 2.0, create used the current checkout as the parent.
    monkeypatch.setattr(wt_mod, "resolve_parent_repo_root", lambda c: c.repo_root.resolve())
    assert worktree_create(config, slug="old", dry_run=False, seed=False) == 0
    nested = agent / ".worktrees" / "old"
    assert nested.is_dir()
    monkeypatch.setattr(wt_mod, "resolve_parent_repo_root", real_parent)

    from catalpa_tooling.worktree import worktree_remove

    assert worktree_remove(config, slug="old", yes=True) == 0
    assert not nested.exists()


def test_worktree_create_detached_base_records_commit_only(
    tmp_path: Path, isolated_tooling: None
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    sha = _rev_parse(tmp_path, "HEAD")
    subprocess.run(["git", "checkout", "-q", "--detach"], cwd=tmp_path, check=True)

    assert worktree_create(
        load_project_config(tmp_path), slug="det", dry_run=False, seed=False
    ) == 0
    overlay = load_worktree_overlay(tmp_path / ".worktrees" / "det")
    assert overlay is not None
    assert overlay.base_ref is None
    assert overlay.base_commit == sha


def test_worktree_create_existing_branch_records_no_base(
    tmp_path: Path, isolated_tooling: None
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    subprocess.run(["git", "branch", "worktree/old"], cwd=tmp_path, check=True)

    assert worktree_create(
        load_project_config(tmp_path), slug="old", dry_run=False, seed=False
    ) == 0
    raw = yaml.safe_load((tmp_path / ".worktrees" / "old" / ".catalpa-worktree.yaml").read_text())
    assert "base_ref" not in raw and "base_commit" not in raw


def test_marker_without_base_fields_still_loads(tmp_path: Path) -> None:
    (tmp_path / ".catalpa-worktree.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "slug": "legacy",
                "base_env": "dev",
                "compose_project_name": "app_compose_dev_legacy",
                "site_origin": "https://minimal-dev-legacy.localdev.temp.build",
            }
        ),
        encoding="utf-8",
    )
    overlay = load_worktree_overlay(tmp_path)
    assert overlay is not None
    assert overlay.base_ref is None and overlay.base_commit is None


def test_worktree_context_json_stdout_is_only_json(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="ctx", dry_run=False, seed=False) == 0
    monkeypatch.setattr("catalpa_tooling.worktree.worktree_stack_status", lambda *a, **k: "stopped")
    monkeypatch.setattr("catalpa_tooling.worktree._media_seeded", lambda *a, **k: False)
    capsys.readouterr()

    # real _git_head_info: its ``$ git rev-parse …`` echoes must not reach stdout
    assert worktree_context(config, slug="ctx", as_json=True) == 0
    out = capsys.readouterr()
    import json

    assert json.loads(out.out)["branch"] == "worktree/ctx"
    assert "$ git rev-parse" in out.err


def _patch_post_db_restore(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[dict],
    *,
    applies: bool = True,
    rc: int = 0,
) -> None:
    monkeypatch.setattr(
        "catalpa_tooling.worktree._seed_database",
        lambda *a, **k: (calls.append({"step": "seed_database"}), (0, "restored"))[1],
    )
    monkeypatch.setattr(
        "catalpa_tooling.worktree.post_db_restore_applies", lambda config, env_name: applies
    )

    def fake_hooks(config, **kwargs):
        calls.append({"step": "hooks", "config": config, **kwargs})
        return rc

    monkeypatch.setattr("catalpa_tooling.worktree.run_post_db_restore_manage_commands", fake_hooks)


def test_worktree_seed_runs_post_db_restore_hooks_against_the_worktree(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Copied rows still name the main checkout's hosts until the hooks rewrite them (#140)."""
    config, wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [])
    calls: list[dict] = []
    _patch_post_db_restore(monkeypatch, calls)
    overlay = load_worktree_overlay(wt)
    assert overlay is not None

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=True, do_media=False, yes=True) == 0

    assert [c["step"] for c in calls] == ["seed_database", "hooks"]
    hook = calls[1]
    assert hook["config"].repo_root.resolve() == wt.resolve()
    assert hook["env_name"] == "dev"
    assert hook["env_add"]["COMPOSE_PROJECT_NAME"] == "app_compose_dev_feat_a"
    assert hook["env_add"]["SITE_ORIGIN"] == overlay.site_origin
    assert Path(hook["compose_file"]).is_relative_to(wt.resolve())
    assert "db: restored, post_db_restore hooks ran" in capsys.readouterr().err


def test_worktree_seed_skips_hooks_that_do_not_apply(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [])
    calls: list[dict] = []
    _patch_post_db_restore(monkeypatch, calls, applies=False)

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=True, do_media=False, yes=True) == 0
    assert [c["step"] for c in calls] == ["seed_database"]
    assert "worktree seed: complete (db: restored;" in capsys.readouterr().err


def test_worktree_seed_media_only_runs_no_hooks(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [])
    calls: list[dict] = []
    _patch_post_db_restore(monkeypatch, calls)

    assert worktree_seed(config, slug="feat_a", do_db=False, yes=True) == 0
    assert calls == []


def test_worktree_seed_hook_failure_is_fatal_with_a_retry_hint(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [])
    _patch_post_db_restore(monkeypatch, [], rc=4)

    capsys.readouterr()
    assert worktree_seed(config, slug="feat_a", do_db=True, do_media=False, yes=True) == 4
    err = capsys.readouterr().err
    assert "db: restored, post_db_restore hooks failed" in err
    assert "Retry: uv run dk worktree seed feat_a --db -y" in err
    assert "worktree seed: complete" not in err


def test_worktree_seed_dry_run_plans_the_hooks(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _wt = _seedable_worktree(tmp_path, monkeypatch)
    _patch_media_transfer(monkeypatch, [])
    calls: list[dict] = []
    _patch_post_db_restore(monkeypatch, calls)

    assert worktree_seed(config, slug="feat_a", do_media=False, dry_run=True, yes=True) == 0
    assert [c["step"] for c in calls] == ["hooks"]
    assert calls[0]["dry_run"] is True


# --- #107: create fetches and cuts from origin/<branch> ----------------------------------


@pytest.fixture
def behind_repo(tmp_path: Path, isolated_tooling: None) -> Path:
    """A main checkout on ``trunk`` whose ``origin`` is two commits ahead (not yet fetched)."""
    main = tmp_path / "main"
    main.mkdir()
    write_minimal_tooling_tree(main)
    write_dev_env(main)
    git_init_commit(main)
    _g = lambda *a: subprocess.run(
        ["git", *a], cwd=main, check=True, capture_output=True, text=True
    )
    _g("branch", "-M", "trunk")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    _g("remote", "add", "origin", str(origin))
    for n in (1, 2):
        (main / f"later{n}.txt").write_text("on origin only\n", encoding="utf-8")
        _g("add", f"later{n}.txt")
        _g("commit", "-q", "-m", f"later {n}")
    _g("push", "-q", "origin", "trunk", "trunk:refs/heads/feat")
    _g("reset", "-q", "--hard", "HEAD~2")  # the human's checkout is behind
    _g("update-ref", "-d", "refs/remotes/origin/trunk")
    _g("update-ref", "-d", "refs/remotes/origin/feat")
    _g("config", "branch.trunk.remote", "origin")  # as after a clone / push -u
    _g("config", "branch.trunk.merge", "refs/heads/trunk")
    return main


def _origin_tip(repo: Path, branch: str) -> str:
    out = subprocess.run(
        ["git", "ls-remote", "origin", f"refs/heads/{branch}"],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout
    return out.split()[0]


@pytest.mark.parametrize("base_branch", [None, "trunk", "origin/trunk"])
def test_worktree_create_cuts_from_fetched_origin(
    behind_repo: Path, base_branch: str | None
) -> None:
    local_before = _rev_parse(behind_repo, "trunk")
    assert worktree_create(
        load_project_config(behind_repo), slug="fresh", base_branch=base_branch, seed=False
    ) == 0
    wt = behind_repo / ".worktrees" / "fresh"
    assert _rev_parse(wt, "HEAD") == _origin_tip(behind_repo, "trunk")
    assert _rev_parse(behind_repo, "trunk") == local_before, "local branch must not move"
    overlay = load_worktree_overlay(wt)
    assert overlay is not None
    assert overlay.base_ref == "origin/trunk"
    assert overlay.branch == "worktree/fresh"


def test_worktree_create_local_base_warns_when_behind(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "fetch", "-q", "origin"], cwd=behind_repo, check=True)
    assert worktree_create(
        load_project_config(behind_repo), slug="stale", local_base=True, seed=False
    ) == 0
    wt = behind_repo / ".worktrees" / "stale"
    assert _rev_parse(wt, "HEAD") == _rev_parse(behind_repo, "trunk")
    err = capfd.readouterr().err
    assert "git fetch" not in err
    assert "worktree is 2 commits behind origin/trunk" in err


def test_worktree_create_fetch_failure_uses_last_fetched_origin(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "fetch", "-q", "origin"], cwd=behind_repo, check=True)
    subprocess.run(
        ["git", "remote", "set-url", "origin", str(behind_repo.parent / "gone.git")],
        cwd=behind_repo, check=True,
    )
    assert worktree_create(load_project_config(behind_repo), slug="offline", seed=False) == 0
    wt = behind_repo / ".worktrees" / "offline"
    assert _rev_parse(wt, "HEAD") == _rev_parse(behind_repo, "origin/trunk")
    err = capfd.readouterr().err
    assert "fetch of origin/trunk failed; cutting from the last-fetched origin/trunk" in err


def test_worktree_create_fetch_failure_never_fetched_falls_back_to_local(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(
        ["git", "remote", "set-url", "origin", str(behind_repo.parent / "gone.git")],
        cwd=behind_repo, check=True,
    )
    assert worktree_create(load_project_config(behind_repo), slug="offline", seed=False) == 0
    wt = behind_repo / ".worktrees" / "offline"
    assert _rev_parse(wt, "HEAD") == _rev_parse(behind_repo, "trunk")
    assert "fetch of origin/trunk failed; cutting from local trunk" in capfd.readouterr().err


def test_worktree_create_keeps_unpushed_local_commits(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (behind_repo / "mine.txt").write_text("unpushed\n", encoding="utf-8")
    subprocess.run(["git", "add", "mine.txt"], cwd=behind_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "mine"], cwd=behind_repo, check=True)
    assert worktree_create(load_project_config(behind_repo), slug="mine", seed=False) == 0
    wt = behind_repo / ".worktrees" / "mine"
    assert _rev_parse(wt, "HEAD") == _rev_parse(behind_repo, "trunk")
    err = capfd.readouterr().err
    assert "local trunk has 1 commit(s) not on origin/trunk" in err
    assert "worktree is 2 commits behind origin/trunk" in err


def test_worktree_create_new_branch_has_no_upstream(behind_repo: Path) -> None:
    assert worktree_create(load_project_config(behind_repo), slug="nt", seed=False) == 0
    wt = behind_repo / ".worktrees" / "nt"
    upstream = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "@{upstream}"],
        cwd=wt, capture_output=True, text=True,
    )
    assert upstream.returncode != 0, upstream.stdout


def test_worktree_create_local_only_branch_is_not_fetched(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "checkout", "-q", "-b", "fix/local"], cwd=behind_repo, check=True)
    assert worktree_create(load_project_config(behind_repo), slug="lo", seed=False) == 0
    assert _rev_parse(behind_repo / ".worktrees" / "lo", "HEAD") == _rev_parse(
        behind_repo, "fix/local"
    )
    err = capfd.readouterr().err
    assert "git fetch" not in err
    assert "failed" not in err


def test_worktree_create_follows_configured_upstream_name(behind_repo: Path) -> None:
    subprocess.run(["git", "branch", "dev", "trunk"], cwd=behind_repo, check=True)
    subprocess.run(["git", "config", "branch.dev.remote", "origin"], cwd=behind_repo, check=True)
    subprocess.run(
        ["git", "config", "branch.dev.merge", "refs/heads/feat"], cwd=behind_repo, check=True
    )
    assert worktree_create(
        load_project_config(behind_repo), slug="d", base_branch="dev", seed=False
    ) == 0
    wt = behind_repo / ".worktrees" / "d"
    assert _rev_parse(wt, "HEAD") == _origin_tip(behind_repo, "feat")
    overlay = load_worktree_overlay(wt)
    assert overlay is not None and overlay.base_ref == "origin/feat"


def test_worktree_create_fetch_writes_tracking_ref_with_narrow_refspec(behind_repo: Path) -> None:
    subprocess.run(
        ["git", "config", "remote.origin.fetch", "+refs/heads/trunk:refs/remotes/origin/trunk"],
        cwd=behind_repo, check=True,
    )
    assert worktree_create(
        load_project_config(behind_repo), slug="n", base_branch="feat", seed=False
    ) == 0
    assert _rev_parse(behind_repo / ".worktrees" / "n", "HEAD") == _origin_tip(behind_repo, "feat")


def test_worktree_create_full_ref_spelling_is_fetched(behind_repo: Path) -> None:
    assert worktree_create(
        load_project_config(behind_repo), slug="r", base_branch="refs/heads/trunk", seed=False
    ) == 0
    wt = behind_repo / ".worktrees" / "r"
    assert _rev_parse(wt, "HEAD") == _origin_tip(behind_repo, "trunk")


def test_worktree_create_local_base_with_remote_ref_says_not_fetched(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "fetch", "-q", "origin"], cwd=behind_repo, check=True)
    assert worktree_create(
        load_project_config(behind_repo),
        slug="lr",
        base_branch="origin/trunk",
        local_base=True,
        seed=False,
    ) == 0
    err = capfd.readouterr().err
    assert "git fetch" not in err
    assert "cutting from origin/trunk as last fetched" in err


def test_worktree_create_remote_only_base_gets_a_new_branch(behind_repo: Path) -> None:
    assert worktree_create(
        load_project_config(behind_repo), slug="f", base_branch="feat", seed=False
    ) == 0
    wt = behind_repo / ".worktrees" / "f"
    assert _rev_parse(wt, "--abbrev-ref", "HEAD") == "worktree/f"
    assert _rev_parse(wt, "HEAD") == _origin_tip(behind_repo, "feat")


def test_worktree_create_tag_or_sha_base_is_not_fetched(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    sha = _rev_parse(behind_repo, "HEAD")
    subprocess.run(["git", "tag", "v1"], cwd=behind_repo, check=True)
    config = load_project_config(behind_repo)
    assert worktree_create(config, slug="t", base_branch="v1", seed=False) == 0
    assert worktree_create(config, slug="s", base_branch=sha, seed=False) == 0
    assert "git fetch" not in capfd.readouterr().err
    assert _rev_parse(behind_repo / ".worktrees" / "t", "HEAD") == sha
    assert _rev_parse(behind_repo / ".worktrees" / "s", "HEAD") == sha


def _dry_run_start(err: str) -> str:
    line = next(ln for ln in err.splitlines() if "dry-run: git worktree add" in ln)
    return line.split(" (cwd=")[0].rsplit(" ", 1)[1]


def test_worktree_create_dry_run_previews_origin(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert worktree_create(
        load_project_config(behind_repo), slug="dr", dry_run=True, seed=False
    ) == 0
    err = capfd.readouterr().err
    assert "dry-run: git fetch origin" in err
    assert _dry_run_start(err) == "origin/trunk"


def test_worktree_create_dry_run_previews_local_when_ahead(
    behind_repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "fetch", "-q", "origin"], cwd=behind_repo, check=True)
    (behind_repo / "mine.txt").write_text("unpushed\n", encoding="utf-8")
    subprocess.run(["git", "add", "mine.txt"], cwd=behind_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "mine"], cwd=behind_repo, check=True)
    assert worktree_create(
        load_project_config(behind_repo), slug="dr", dry_run=True, seed=False
    ) == 0
    err = capfd.readouterr().err
    assert _dry_run_start(err) == "trunk", "dry run must match the real run's local cut"
    assert "local trunk has 1 commit(s) not on origin/trunk" in err
    assert not (behind_repo / ".worktrees" / "dr").exists()


# --- issue #163: a seeded PostGIS database must be owned by the app role ----------------------


def test_worktree_seed_restore_gives_postgis_objects_to_the_app_role(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#163: with `postgis: true` the seed restored as postgres and left every table postgres's.

    pas_indmo's next `ALTER TABLE` migration then failed with "must be owner of table". The
    seed's restore must still run `--role postgres` (PostGIS needs it) and then hand the
    restored objects to `$APP_USER`.
    """
    from catalpa_tooling.worktree import _seed_database
    from tests.test_fetch_config import _write_minimal_tooling

    _write_minimal_tooling(tmp_path, extra="native:\n  reset_db:\n    postgis: true\n")
    config = load_project_config(tmp_path)
    assert config.native.reset_db.postgis

    dump = tmp_path / "pg.dump"

    def fake_dump(compose_file, env, path):
        Path(path).write_bytes(b"PGDMP-test-archive")
        return 0

    drop_create: list[bool] = []
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        cmd = list(cmd)
        if "sh" in cmd and "pg_restore -h" in cmd[-1]:
            scripts.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("catalpa_tooling.worktree.ensure_db_service_running", lambda *a, **k: 0)
    monkeypatch.setattr("catalpa_tooling.worktree.run_pg_dump_to_file", fake_dump)
    monkeypatch.setattr(
        "catalpa_tooling.worktree.run_drop_create_app_database",
        lambda *a, postgis=False, **k: drop_create.append(postgis) or 0,
    )
    monkeypatch.setattr("catalpa_tooling.pgbackrest_db.run_cmd", fake_run)

    rc, outcome = _seed_database(
        "src.yml",
        {},
        "dst.yml",
        {},
        src_config=config,
        dest_config=config,
        base_env="dev",
        dump_path=dump,
    )

    assert (rc, outcome) == (0, "restored")
    assert drop_create == [True], "PostGIS must be pre-created in the fresh database"
    assert len(scripts) == 1
    script = scripts[0]
    assert "--role postgres" in script
    assert script.index("pg_restore -h") < script.index('-v app_user="$APP_USER"')
    assert "ALTER %s %s OWNER TO %I" in script


def _patch_seed_db_steps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    src_running: bool,
    dump_rc: int = 0,
    dst_ensure_rc: int = 0,
) -> list[str]:
    """Fake the seed's db steps; return the compose files ``_compose_stop_db`` was called with."""
    stopped: list[str] = []

    def fake_responds(compose_file, env):
        return src_running if compose_file == "src.yml" else True

    def fake_ensure(compose_file, env, **kwargs):
        return dst_ensure_rc if compose_file == "dst.yml" else 0

    monkeypatch.setattr("catalpa_tooling.worktree.db_service_responds", fake_responds)
    monkeypatch.setattr("catalpa_tooling.worktree.ensure_db_service_running", fake_ensure)
    monkeypatch.setattr(
        "catalpa_tooling.worktree.run_pg_dump_to_file", lambda *a, **k: dump_rc
    )
    monkeypatch.setattr(
        "catalpa_tooling.worktree.run_drop_create_app_database", lambda *a, **k: 0
    )
    monkeypatch.setattr("catalpa_tooling.worktree.run_pg_restore", lambda *a, **k: 0)
    monkeypatch.setattr(
        "catalpa_tooling.worktree._compose_stop_db",
        lambda compose_file, env: stopped.append(compose_file) or 0,
    )
    return stopped


def _run_seed_database(tmp_path: Path) -> tuple[int, str]:
    from catalpa_tooling.worktree import _seed_database
    from tests.test_fetch_config import _write_minimal_tooling

    _write_minimal_tooling(tmp_path)
    config = load_project_config(tmp_path)
    return _seed_database(
        "src.yml",
        {},
        "dst.yml",
        {},
        src_config=config,
        dest_config=config,
        base_env="dev",
        dump_path=tmp_path / "pg.dump",
    )


def test_worktree_seed_stops_source_db_it_started(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#195: a stopped main-checkout db is started for the dump, then stopped again."""
    stopped = _patch_seed_db_steps(monkeypatch, src_running=False)

    assert _run_seed_database(tmp_path) == (0, "restored")
    assert stopped == ["src.yml"], "only the source db is stopped, the destination keeps running"
    assert "started source dev db for the dump; stopped it again" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("dump_rc", "dst_ensure_rc", "outcome"),
    [
        (1, 0, "failed during pg_dump"),
        (0, 1, "failed, destination db would not start"),
    ],
)
def test_worktree_seed_stops_source_db_it_started_when_seed_fails(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    dump_rc: int,
    dst_ensure_rc: int,
    outcome: str,
) -> None:
    """#195: a failed dump (or destination start) still stops the source db the seed started."""
    stopped = _patch_seed_db_steps(
        monkeypatch, src_running=False, dump_rc=dump_rc, dst_ensure_rc=dst_ensure_rc
    )

    assert _run_seed_database(tmp_path) == (1, outcome)
    assert stopped == ["src.yml"]


def test_worktree_seed_leaves_running_source_db_running(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#195: a source db that was already running is never stopped."""
    stopped = _patch_seed_db_steps(monkeypatch, src_running=True)

    assert _run_seed_database(tmp_path) == (0, "restored")
    assert stopped == []
    assert "stopped it again" not in capsys.readouterr().err


def test_worktree_seed_leaves_running_source_db_running_when_dump_fails(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = _patch_seed_db_steps(monkeypatch, src_running=True, dump_rc=1)

    assert _run_seed_database(tmp_path) == (1, "failed during pg_dump")
    assert stopped == []


# --- #133: every origin of the base env gets its own worktree origin -----------------------------

_MULTI = [
    "https://minimal-dev.localdev.temp.build",
    "https://other-dev.localdev.temp.build",
    "https://third-dev.localdev.temp.build",
]


def _write_multi_site_dev(repo: Path, origins: list[str]) -> dict:
    write_dev_env(repo)
    path = repo / "docker" / "envs" / "dev" / "info.yaml"
    info = yaml.safe_load(path.read_text())
    info["site_origin"] = origins
    path.write_text(yaml.safe_dump(info))
    return info


def test_multi_origin_overlay_maps_every_origin(tmp_path: Path, isolated_tooling: None) -> None:
    write_minimal_tooling_tree(tmp_path)
    info = _write_multi_site_dev(tmp_path, _MULTI)
    config = load_project_config(tmp_path)
    ov = build_worktree_overlay(config, slug="demo", base_info=info)
    assert ov.all_site_origins == (
        "https://minimal-dev-demo.localdev.temp.build",
        "https://other-dev-demo.localdev.temp.build",
        "https://third-dev-demo.localdev.temp.build",
    )
    assert ov.site_origin == ov.all_site_origins[0]

    remapped = apply_worktree_overlay_to_info(info, ov, env_name="dev")
    assert remapped is not None
    assert remapped["site_origin"] == list(ov.all_site_origins)

    env_add: dict[str, str] = {}
    force_worktree_origin_env(env_add, overlay=ov, info=remapped)
    assert env_add["CADDY_SITE_ADDRESS"] == ", ".join(
        f"http://{h}" for h in (
            "minimal-dev-demo.localdev.temp.build",
            "other-dev-demo.localdev.temp.build",
            "third-dev-demo.localdev.temp.build",
        )
    )
    assert env_add["DK_PROXY_EXTRA_HOSTS"] == env_add["DJANGO_EXTRA_CSRF_ORIGINS"]
    assert "DJANGO_EXTRA_ORIGINS" not in env_add
    extra = env_add["DJANGO_EXTRA_CSRF_ORIGINS"].split(", ")
    assert extra == [
        "https://other-dev-demo.localdev.temp.build",
        "https://third-dev-demo.localdev.temp.build",
        # Role origins still hang off the primary only.
        "https://admin.minimal-dev-demo.localdev.temp.build",
        "https://stats.minimal-dev-demo.localdev.temp.build",
    ]
    assert env_add["DOMAIN"].split(", ") == [
        "minimal-dev-demo.localdev.temp.build",
        "other-dev-demo.localdev.temp.build",
        "third-dev-demo.localdev.temp.build",
        "admin.minimal-dev-demo.localdev.temp.build",
        "stats.minimal-dev-demo.localdev.temp.build",
    ]


def test_multi_origin_marker_roundtrip_and_old_marker(tmp_path: Path, isolated_tooling: None) -> None:
    write_minimal_tooling_tree(tmp_path)
    info = _write_multi_site_dev(tmp_path, _MULTI)
    config = load_project_config(tmp_path)
    ov = build_worktree_overlay(config, slug="demo", base_info=info)
    write_worktree_overlay(tmp_path, ov)
    assert load_worktree_overlay(tmp_path) == ov

    # A marker written before #133 has no site_origins and still loads, with one origin.
    (tmp_path / ".catalpa-worktree.yaml").write_text(
        "version: 1\nslug: demo\nbase_env: dev\ncompose_project_name: app_compose_dev_demo\n"
        "site_origin: https://minimal-dev-demo.localdev.temp.build\n"
    )
    old = load_worktree_overlay(tmp_path)
    assert old is not None
    assert old.all_site_origins == ("https://minimal-dev-demo.localdev.temp.build",)
    # ...and picks up the other origins from the live info.yaml, with no re-create.
    remapped = apply_worktree_overlay_to_info(info, old, env_name="dev")
    assert remapped is not None
    assert len(remapped["site_origin"]) == 3


def test_single_origin_overlay_output_unchanged(tmp_path: Path, isolated_tooling: None) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    config = load_project_config(tmp_path)
    info = yaml.safe_load((tmp_path / "docker" / "envs" / "dev" / "info.yaml").read_text())
    ov = build_worktree_overlay(config, slug="foo")
    # Passing the base info must not change a single-origin overlay at all.
    assert build_worktree_overlay(config, slug="foo", base_info=info) == ov
    assert ov.to_dict() == {
        "version": 1,
        "slug": "foo",
        "base_env": "dev",
        "compose_project_name": "app_compose_dev_foo",
        "site_origin": "https://minimal-dev-foo.localdev.temp.build",
    }
    remapped = apply_worktree_overlay_to_info(info, ov, env_name="dev")
    assert remapped is not None
    assert remapped["site_origin"] == "https://minimal-dev-foo.localdev.temp.build"
    env_add: dict[str, str] = {}
    force_worktree_origin_env(env_add, overlay=ov, info=remapped)
    assert env_add == {
        "COMPOSE_PROJECT_NAME": "app_compose_dev_foo",
        "SITE_ORIGIN": ov.site_origin,
        "BERO_ORIGIN": ov.site_origin,
        "WAGTAILADMIN_BASE_URL": ov.site_origin,
        "DOMAIN": "minimal-dev-foo.localdev.temp.build, admin.minimal-dev-foo.localdev.temp.build,"
        " stats.minimal-dev-foo.localdev.temp.build",
        "CADDY_SITE_ADDRESS": "http://minimal-dev-foo.localdev.temp.build",
        "DJANGO_ORIGIN": "https://admin.minimal-dev-foo.localdev.temp.build",
        "CADDY_DJANGO_SITE_ADDRESS": "http://admin.minimal-dev-foo.localdev.temp.build",
        "METABASE_ORIGIN": "https://stats.minimal-dev-foo.localdev.temp.build",
        "METABASE_SITE_ORIGIN": "https://stats.minimal-dev-foo.localdev.temp.build",
        "CADDY_METABASE_SITE_ADDRESS": "http://stats.minimal-dev-foo.localdev.temp.build",
        "BERO_EXTRA_ALLOWED_HOSTS": "admin.minimal-dev-foo.localdev.temp.build,"
        " stats.minimal-dev-foo.localdev.temp.build",
        "DJANGO_EXTRA_ALLOWED_HOSTS": "admin.minimal-dev-foo.localdev.temp.build,"
        " stats.minimal-dev-foo.localdev.temp.build",
        "DJANGO_EXTRA_CSRF_ORIGINS": "https://admin.minimal-dev-foo.localdev.temp.build,"
        " https://stats.minimal-dev-foo.localdev.temp.build",
        "DK_PROXY_EXTRA_HOSTS": "https://admin.minimal-dev-foo.localdev.temp.build,"
        " https://stats.minimal-dev-foo.localdev.temp.build",
    }


def test_worktree_create_collision_checks_every_host(
    tmp_path: Path, isolated_tooling: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_minimal_tooling_tree(tmp_path)
    _write_multi_site_dev(tmp_path, _MULTI)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    (tmp_path / ".worktrees" / "other").mkdir(parents=True)
    # An existing worktree whose *secondary* origin equals the candidate's secondary origin
    # but whose primary and compose project differ.
    (tmp_path / ".worktrees" / "other" / ".catalpa-worktree.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "slug": "other",
                "base_env": "dev",
                "compose_project_name": "app_compose_dev_other",
                "site_origin": "https://minimal-dev-other.localdev.temp.build",
                "site_origins": [
                    "https://minimal-dev-other.localdev.temp.build",
                    "https://other-dev-demo.localdev.temp.build",
                ],
            }
        )
    )
    assert worktree_create(config, slug="demo", dry_run=True, seed=False) == 1


def test_context_lists_every_worktree_origin(tmp_path: Path, isolated_tooling: None) -> None:
    from catalpa_tooling.context_cli import _env_context

    write_minimal_tooling_tree(tmp_path)
    info = _write_multi_site_dev(tmp_path, _MULTI)
    config = load_project_config(tmp_path)
    write_worktree_overlay(tmp_path, build_worktree_overlay(config, slug="demo", base_info=info))
    origins = _env_context(config, "dev", status=False)["origins"]
    assert origins[:3] == [
        "https://minimal-dev-demo.localdev.temp.build",
        "https://other-dev-demo.localdev.temp.build",
        "https://third-dev-demo.localdev.temp.build",
    ]


def _slugged(origins: list[str], slug: str = "demo", primary_base: str = "minimal-dev") -> list[str]:
    from catalpa_tooling.worktree_overlay import WorktreeOverlay, extra_worktree_origins

    primary = f"https://{primary_base}-{slug}.localdev.temp.build"
    ov = WorktreeOverlay(1, slug, "dev", "p", primary)
    return [primary, *extra_worktree_origins({"site_origin": origins}, slug=slug, primary=ov.site_origin)]


def test_primary_not_first_in_base_list() -> None:
    # The derived primary stands for ``minimal-dev``, wherever it sits in the list.
    got = _slugged(["https://other-dev.localdev.temp.build", "https://minimal-dev.localdev.temp.build"])
    assert got == [
        "https://minimal-dev-demo.localdev.temp.build",
        "https://other-dev-demo.localdev.temp.build",
    ]


def test_base_origin_already_ending_in_slug_is_still_suffixed() -> None:
    # Mapping it to itself would serve the main stack's own host.
    got = _slugged(["https://minimal-dev.localdev.temp.build", "https://minimal-dev-demo.localdev.temp.build"])
    assert got[1] == "https://minimal-dev-demo-demo.localdev.temp.build"


def test_duplicate_and_empty_and_two_domains() -> None:
    assert _slugged(["https://a-dev.x.test", "https://A-dev.x.test"], primary_base="minimal-dev") == [
        "https://minimal-dev-demo.localdev.temp.build",
        "https://a-dev-demo.x.test",
    ]
    assert _slugged([]) == ["https://minimal-dev-demo.localdev.temp.build"]
    two = _slugged(["https://minimal-dev.localdev.temp.build", "https://b-dev.other.test"])
    assert two[1] == "https://b-dev-demo.other.test"


def test_ports_and_ips_are_left_out_with_a_warning(capsys: pytest.CaptureFixture[str]) -> None:
    got = _slugged(
        ["https://minimal-dev.localdev.temp.build", "https://localhost:8000", "https://127.0.0.1"]
    )
    assert got == ["https://minimal-dev-demo.localdev.temp.build"]
    assert capsys.readouterr().err.count("leaving") == 2


def test_overlong_label_and_malformed_origin_raise_overlay_error() -> None:
    from catalpa_tooling.worktree_overlay import WorktreeOverlay, extra_worktree_origins

    ov = WorktreeOverlay(1, "demo", "dev", "p", "https://minimal-dev-demo.localdev.temp.build")
    long_label = "x" * 60
    with pytest.raises(WorktreeOverlayError, match="63"):
        extra_worktree_origins(
            {"site_origin": ["https://minimal-dev.localdev.temp.build", f"https://{long_label}.test"]},
            slug="demo",
            primary=ov.site_origin,
        )
    with pytest.raises(WorktreeOverlayError, match="site_origin"):
        extra_worktree_origins({"site_origin": {"not": "a list"}}, slug="demo", primary=ov.site_origin)


def test_info_env_pins_are_replaced_in_multi_origin_worktree(
    tmp_path: Path, isolated_tooling: None
) -> None:
    write_minimal_tooling_tree(tmp_path)
    info = _write_multi_site_dev(tmp_path, _MULTI)
    info["env"]["caddy_site_address"] = "http://minimal-dev.localdev.temp.build, http://other-dev.localdev.temp.build"
    info["env"]["django_extra_origins"] = "https://other-dev.localdev.temp.build"
    config = load_project_config(tmp_path)
    ov = build_worktree_overlay(config, slug="demo", base_info=info)
    remapped = apply_worktree_overlay_to_info(info, ov, env_name="dev")
    assert remapped is not None
    assert "caddy_site_address" not in remapped["env"]
    env_add: dict[str, str] = {"CADDY_SITE_ADDRESS": info["env"]["caddy_site_address"]}
    force_worktree_origin_env(env_add, overlay=ov, info=remapped)
    assert env_add["CADDY_SITE_ADDRESS"].split(", ") == [
        "http://minimal-dev-demo.localdev.temp.build",
        "http://other-dev-demo.localdev.temp.build",
        "http://third-dev-demo.localdev.temp.build",
    ]


def test_primary_not_first_end_to_end(tmp_path: Path, isolated_tooling: None) -> None:
    """The reviewer's case: the project-derived host is listed second."""
    write_minimal_tooling_tree(tmp_path)
    info = _write_multi_site_dev(
        tmp_path,
        ["https://other-dev.localdev.temp.build", "https://minimal-dev.localdev.temp.build"],
    )
    config = load_project_config(tmp_path)
    ov = build_worktree_overlay(config, slug="demo", base_info=info)
    remapped = apply_worktree_overlay_to_info(info, ov, env_name="dev")
    assert remapped is not None
    assert sorted(remapped["site_origin"]) == [
        "https://minimal-dev-demo.localdev.temp.build",
        "https://other-dev-demo.localdev.temp.build",
    ]
    assert remapped["site_origin"][0] == ov.site_origin


# --- #105: a worktree refuses stack commands for a local env it does not isolate -----------------


def _worktree_with_envs(tmp_path: Path) -> ProjectConfigT:
    """A worktree whose base env is ``dev``, next to a local ``full`` and a remote ``staging``."""
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    base = yaml.safe_load((tmp_path / "docker" / "envs" / "dev" / "info.yaml").read_text())
    for name, extra in (
        ("full", {"env": {"compose_project_name": "app_local", "postgres_password": "x"}}),
        ("staging", {"docker_host": "ssh://deploy@staging.example.test"}),
    ):
        info = {**base, **extra}
        (tmp_path / "docker" / "envs" / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / "docker" / "envs" / name / "info.yaml").write_text(yaml.safe_dump(info))
    config = load_project_config(tmp_path)
    write_worktree_overlay(
        tmp_path,
        build_worktree_overlay(
            config, slug="demo", parent_repo_root=tmp_path, base_info=base
        ),
    )
    return config


def _parse(config: ProjectConfigT, *argv: str):
    """Namespace from the real ``dk`` parser, so a renamed dest breaks these tests."""
    from catalpa_tooling.dk_cli import _parse_dk
    from catalpa_tooling.dk_parser import build_dk_parser

    return _parse_dk(config, list(argv), build_dk_parser(config))


_ACTING = [
    ["full"],
    ["full", "restart"],
    ["full", "exec", "web", "sh"],
    ["full", "stop"],
    ["full", "compose", "up", "-d"],
    ["full", "compose", "down", "-v"],
    ["full", "compose", "ls"],
    ["full", "compose", "images"],
    ["full", "compose", "version"],
    ["full", "compose", "-f", "x.yml", "config"],
    ["full", "wipe"],
    ["full", "manage", "check"],
    ["full", "restore"],
    ["full", "db", "restore"],
    ["full", "bkp_db", "backup"],
    ["full", "files", "restore"],
    ["full", "bkp_files", "backup"],
    ["full", "pull_media"],
    ["full", "ensure_volumes"],
    ["full", "storage", "ensure"],
    ["full", "trust-caddy-cert"],
    ["full", "docker", "ps"],
]


@pytest.mark.parametrize("argv", _ACTING, ids=[" ".join(a) for a in _ACTING])
@pytest.mark.parametrize("dry_run", [False, True])
def test_worktree_refuses_stack_commands_for_a_non_base_local_env(
    tmp_path: Path,
    isolated_tooling: None,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    dry_run: bool,
) -> None:
    from catalpa_tooling.env_handlers import handle_env_command

    config = _worktree_with_envs(tmp_path)
    try:
        ns = _parse(config, *argv)
    except SystemExit as exc:  # a renamed or removed subcommand must be fixed in _ACTING
        raise AssertionError(f"the dk parser rejects {argv}") from exc
    ns.dry_run = dry_run
    assert handle_env_command(ns, config) == 2
    err = capsys.readouterr().err
    assert "isolates only its 'dev' stack" in err
    assert "dk worktree create <name> --base-env full" in err
    assert "one base env" in err


_READ_ONLY = [
    ["full", "ps"],
    ["full", "logs"],
    ["full", "compose", "config"],
    ["full", "compose", "ps", "-a"],
    ["full", "compose", "logs", "web"],
]


@pytest.mark.parametrize("argv", _READ_ONLY, ids=[" ".join(a) for a in _READ_ONLY])
def test_worktree_read_only_commands_never_reach_the_stale_stack_hook(
    tmp_path: Path,
    isolated_tooling: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    """Allowed here means the stale-stack hook (rebuild + `up -d`) must not run either."""
    from catalpa_tooling import env_handlers

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("stale-stack hook reached for a read-only command")

    monkeypatch.setattr(env_handlers, "ensure_stack_matches_checkout", boom)
    monkeypatch.setattr(env_handlers, "_run_compose_path", lambda *a, **k: 0)
    monkeypatch.setattr(env_handlers, "sync_local_proxy_for_compose_action", lambda *a, **k: None)
    config = _worktree_with_envs(tmp_path)
    monkeypatch.setattr(type(config), "credentials_optional_for_env", lambda self, env: True)
    assert env_handlers.handle_env_command(_parse(config, *argv), config) == 0
    assert "runs against the main checkout's 'full' stack" in capsys.readouterr().err


def test_worktree_info_for_another_env_runs_without_a_note(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling.env_handlers import _refuse_worktree_other_env

    config = _worktree_with_envs(tmp_path)
    info = yaml.safe_load((tmp_path / "docker" / "envs" / "full" / "info.yaml").read_text())
    assert _refuse_worktree_other_env(_parse(config, "full", "info"), config, "full", info) is None
    assert capsys.readouterr().err == ""


def test_worktree_check_ignores_the_base_env_remote_envs_and_main_checkout(
    tmp_path: Path, isolated_tooling: None
) -> None:
    from catalpa_tooling.env_handlers import _refuse_worktree_other_env

    config = _worktree_with_envs(tmp_path)
    for env in ("dev", "staging"):
        info = yaml.safe_load((tmp_path / "docker" / "envs" / env / "info.yaml").read_text())
        ns = _parse(config, env, "compose", "up", "-d")
        assert _refuse_worktree_other_env(ns, config, env, info) is None
    # No marker: the main checkout is never refused.
    (tmp_path / ".catalpa-worktree.yaml").unlink()
    info = yaml.safe_load((tmp_path / "docker" / "envs" / "full" / "info.yaml").read_text())
    ns = _parse(config, "full", "compose", "up", "-d")
    assert _refuse_worktree_other_env(ns, config, "full", info) is None


def test_worktree_transfer_refuses_a_local_env_it_does_not_isolate(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    from catalpa_tooling.dk_transfer import cmd_transfer

    config = _worktree_with_envs(tmp_path)
    for src, dst in (("dev", "full"), ("full", "dev")):
        ns = _parse(config, "transfer", src, dst, "--dry-run")
        assert cmd_transfer(ns, config) == 2
        assert "isolates only its 'dev' stack" in capsys.readouterr().err


def test_worktree_create_refuses_a_missing_or_remote_base_env(
    tmp_path: Path, isolated_tooling: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    remote = {"compose_file": "compose.dev.yaml", "docker_host": "ssh://deploy@h.example.test"}
    (tmp_path / "docker" / "envs" / "staging").mkdir(parents=True)
    (tmp_path / "docker" / "envs" / "staging" / "info.yaml").write_text(yaml.safe_dump(remote))
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="x", base_env="nope", dry_run=True, seed=False) == 1
    assert "no readable" in capsys.readouterr().err
    assert worktree_create(config, slug="x", base_env="staging", dry_run=True, seed=False) == 1
    assert "remote Docker host" in capsys.readouterr().err
    assert worktree_create(config, slug="x", base_env="dev", dry_run=True, seed=False) == 0


def test_worktree_create_refusal_leaves_no_worktree_or_branch(
    tmp_path: Path, isolated_tooling: None
) -> None:
    write_minimal_tooling_tree(tmp_path)
    write_dev_env(tmp_path)
    git_init_commit(tmp_path)
    config = load_project_config(tmp_path)
    assert worktree_create(config, slug="x", base_env="nope", dry_run=False, seed=False) == 1
    assert not (tmp_path / ".worktrees" / "x").exists()
    branches = subprocess.run(
        ["git", "branch", "--list"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    assert "worktree/x" not in branches and "x" not in branches.split()
