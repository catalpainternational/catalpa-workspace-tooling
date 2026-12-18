"""Shared helpers for catalpa_tooling tests (not collected as tests)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from catalpa_tooling.env_yaml import _credentials_to_env

_FAKE_DOCTL = Path("/doctl")

_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "minimal_project"


def write_minimal_tooling_tree(target: Path) -> None:
    """Lay down ``tooling.yaml``, ``pyproject.toml``, and ``docker/images.yaml`` under ``target``."""
    shutil.copytree(_FIXTURE_ROOT, target, dirs_exist_ok=True)
    (target / "pyproject.toml").write_text('name = "minimal-test"\n', encoding="utf-8")
    (target / "docker").mkdir(parents=True, exist_ok=True)
    (target / "docker" / "images.yaml").write_text(
        "image_registry: ghcr.io/example/app\n",
        encoding="utf-8",
    )


def write_dev_env(repo: Path) -> None:
    """Write a local ``dev`` env with role origins and an explicit compose project."""
    env_dir = repo / "docker" / "envs" / "dev"
    env_dir.mkdir(parents=True, exist_ok=True)
    (repo / "compose.dev.yaml").write_text("services: {}\n", encoding="utf-8")
    info = {
        "compose_file": "compose.dev.yaml",
        "credentials_decrypt_optional": True,
        "site_origin": "https://minimal-dev.localdev.temp.build",
        "local_proxy": {"roles": ["admin", "stats"]},
        "env": {
            "compose_project_name": "app_compose_dev",
            "bero_origin": "https://minimal-dev.localdev.temp.build",
            "django_origin": "https://admin.minimal-dev.localdev.temp.build",
            "metabase_origin": "https://stats.minimal-dev.localdev.temp.build",
            "caddy_site_address": "http://minimal-dev.localdev.temp.build",
            "postgres_password": "dev",
        },
    }
    (env_dir / "info.yaml").write_text(yaml.safe_dump(info), encoding="utf-8")
    tooling = (repo / "tooling.yaml").read_text(encoding="utf-8")
    if "credentials_optional_envs:" in tooling and "- dev" not in tooling:
        tooling = tooling.replace(
            "credentials_optional_envs:\n      - local\n",
            "credentials_optional_envs:\n      - local\n      - dev\n",
        )
        (repo / "tooling.yaml").write_text(tooling, encoding="utf-8")


def git_init_commit(repo: Path) -> None:
    """``git init`` ``repo`` and commit everything in it."""
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def parse_native_for_test(raw: dict | None) -> "NativeConfig":
    """Minimal ``_parse_native`` wrapper for unit tests."""
    from catalpa_tooling.config import DeployPathsConfig, NativeConfig, PathsConfig, _parse_native

    paths = PathsConfig(
        backend="backend",
        frontend=("frontend",),
        prototype=None,
        scripts=("scripts",),
        env_local=".env.local",
        email_backend_dir="email_out",
        media_dir=None,
        fetch_db_dump="docker/dumps/app_db.custom",
        fetch_metabase_db_dump=None,
        deploy_optional=DeployPathsConfig(
            envs_dir="docker/envs",
            images_config="docker/images.yaml",
            default_compose="compose.yml",
            dev_compose="compose.dev.yaml",
            credentials_optional_envs=(),
            env_aliases={},
        ),
    )
    return _parse_native(
        raw,
        paths=paths,
        repo_root=Path("/tmp/test-repo"),
        project_name="test",
    )


def patch_module_attrs(
    monkeypatch: pytest.MonkeyPatch,
    module: str,
    attrs: dict[str, Any],
) -> None:
    """Set attributes on a module (use for functions imported with ``from … import``)."""
    import importlib

    mod = importlib.import_module(module)
    for name, value in attrs.items():
        if hasattr(mod, name):
            monkeypatch.setattr(f"{module}.{name}", value)


def install_in_memory_sops_mocks(
    monkeypatch: pytest.MonkeyPatch,
    *,
    modules: tuple[str, ...] = (
        "catalpa_tooling.sops_credentials",
        "catalpa_tooling.doctl_spaces_provision",
        "catalpa_tooling.dc_backup.provision",
        "catalpa_tooling.dc_backup.offsite",
    ),
    apply_credential_sets: Callable[[Path, dict[str, str]], None] | None = None,
    refresh_env_credentials: Callable[[dict[str, str], Path], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Mock SOPS CLI usage with an in-memory credentials store.

    Patches both ``sops_credentials`` and importing modules (e.g. ``doctl_spaces_provision``)
    because those modules bind imported names at import time.
    """
    store: dict[str, dict[str, Any]] = {}

    def fake_ensure_sops_available() -> None:
        return None

    def fake_decrypt(creds_path: Path) -> dict[str, Any]:
        return dict(store.get(str(creds_path), {}))

    def default_apply(creds_path: Path, values: dict[str, str]) -> None:
        store.setdefault(str(creds_path), {}).update(values)

    def default_refresh(env_add: dict[str, str], creds_path: Path) -> None:
        creds = fake_decrypt(creds_path)
        for key in list(env_add):
            if key.startswith(("PGBR_", "RESTIC_")):
                del env_add[key]
        env_add.update(_credentials_to_env(creds))

    apply_fn = apply_credential_sets or default_apply
    refresh_fn = refresh_env_credentials or default_refresh

    attrs = {
        "ensure_sops_available": fake_ensure_sops_available,
        "apply_credential_sets": apply_fn,
        "refresh_env_credentials": refresh_fn,
        "decrypt_credentials_yaml": fake_decrypt,
        "decrypt_sops_yaml": fake_decrypt,
    }
    for mod in modules:
        patch_module_attrs(monkeypatch, mod, attrs)

    return store


def install_doctl_mocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mock host ``doctl`` resolution and subprocess calls for CI and local pytest.

    Patches ``doctl_binary`` and modules that bind ``from … import`` names at load time.
    """

    def fake_resolve_doctl_binary() -> Path:
        return _FAKE_DOCTL

    def fake_ensure_doctl_available() -> Path:
        return _FAKE_DOCTL

    def fake_try_resolve_doctl_binary() -> Path:
        return _FAKE_DOCTL

    def fake_run_doctl(
        args: Sequence[str],
        *,
        context: str | None = None,
        check: bool = False,
        capture_output: bool = False,
        stdin: int | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def fake_run_doctl_json(
        args: Sequence[str],
        *,
        context: str | None = None,
    ) -> list[object]:
        return []

    attrs = {
        "resolve_doctl_binary": fake_resolve_doctl_binary,
        "ensure_doctl_available": fake_ensure_doctl_available,
        "try_resolve_doctl_binary": fake_try_resolve_doctl_binary,
        "run_doctl": fake_run_doctl,
        "run_doctl_json": fake_run_doctl_json,
    }
    modules = (
        "catalpa_tooling.doctl_binary",
        "catalpa_tooling.doctl_spaces_provision",
        "catalpa_tooling.doctl_cli",
        "catalpa_tooling.doctl_block_storage",
    )
    for mod in modules:
        patch_module_attrs(monkeypatch, mod, attrs)


def spy_compose_backend(monkeypatch: pytest.MonkeyPatch) -> list:
    """Replace ``ComposeBackend``'s db primitives with recorders and return the call log.

    Entries: ``"ensure"``, ``("copy", archive)``, ``"check"`` (``pg_restore -f /dev/null``), ``"drop_create"`` / ``"pg_restore"`` / ``"rm"`` (what a
    ``db_sh`` script does), ``"hooks:<target>"``.
    """
    from catalpa_tooling.stack_backend import ComposeBackend

    calls: list = []

    def db_sh(self, script: str, *, root: bool = False) -> int:
        kind = (
            "check"
            if "pg_restore -f /dev/null" in script
            else "drop_create" if "dropdb" in script else "pg_restore" if "pg_restore" in script else "rm"
        )
        calls.append(kind)
        return 0

    monkeypatch.setattr(ComposeBackend, "ensure_db_running", lambda self: calls.append("ensure") or 0)
    monkeypatch.setattr(ComposeBackend, "copy_into_db", lambda self, archive, path: calls.append(("copy", archive)) or 0)
    monkeypatch.setattr(ComposeBackend, "db_sh", db_sh)
    monkeypatch.setattr(
        ComposeBackend, "run_post_restore_hooks", lambda self, target="app": calls.append(f"hooks:{target}") or 0
    )
    return calls
