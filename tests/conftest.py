"""Shared pytest fixtures for catalpa_tooling tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from catalpa_tooling.config import ProjectConfig, load_project_config
from tests.helpers import (
    install_doctl_mocks,
    install_in_memory_sops_mocks,
    write_minimal_tooling_tree,
)

_DOCTL_RESOLUTION_TEST_FILES = frozenset(
    {
        "test_doctl_binary.py",
        "test_doctl_cache.py",
        "test_doctl_missing.py",
        "test_host_create_login_failure.py",
    }
)

# These tests exercise ssh-keyscan / port probing with their own mocks.
_SSH_KNOWN_HOSTS_TEST_FILES = frozenset({"test_ssh_known_hosts.py"})

_MINIMAL_ROOT = Path(__file__).resolve().parent / "fixtures" / "minimal_project"


def _test_file_name(request: pytest.FixtureRequest) -> str | None:
    node_path = getattr(request.node, "path", None) or getattr(request.node, "fspath", None)
    return Path(node_path).name if node_path is not None else None


@pytest.fixture(autouse=True)
def _fresh_doctl_cache() -> None:
    """dk caches doctl lookups for the life of the process; each test starts with none."""
    from catalpa_tooling.doctl_binary import clear_doctl_cache

    clear_doctl_cache()


@pytest.fixture(autouse=True)
def _mock_sops_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Workspace tests do not require a host ``sops`` binary."""
    install_in_memory_sops_mocks(monkeypatch)


@pytest.fixture(autouse=True)
def _mock_doctl_cli(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Workspace tests do not require the official host ``doctl`` binary."""
    if _test_file_name(request) in _DOCTL_RESOLUTION_TEST_FILES:
        return
    install_doctl_mocks(monkeypatch)


@pytest.fixture(autouse=True)
def _block_real_ssh_keyscan(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """Fail fast if a test contacts the network via ssh-keyscan (no 120s wait)."""
    if _test_file_name(request) in _SSH_KNOWN_HOSTS_TEST_FILES:
        return

    def _blocked(*_a: object, **_k: object) -> None:
        raise AssertionError(
            "Real SSH known_hosts probing is blocked in tests. "
            "Monkeypatch ensure_ssh_known_host_for_docker_host / "
            "ensure_ssh_known_host_for_ssh_target (or ensure_known_host)."
        )

    monkeypatch.setattr("catalpa_tooling.ssh_known_hosts._ssh_port_open", _blocked)
    monkeypatch.setattr("catalpa_tooling.ssh_known_hosts._run_ssh_keyscan", _blocked)


@pytest.fixture(autouse=True)
def _no_selinux_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never ask the real engine (``docker info``) whether it enforces SELinux."""
    monkeypatch.delenv("DK_SELINUX_LABEL_DISABLE", raising=False)
    monkeypatch.setattr(
        "catalpa_tooling.docker_selinux.engine_reports_selinux", lambda env=None: False
    )
    monkeypatch.setattr("catalpa_tooling.local_proxy.engine_reports_selinux", lambda env=None: False)
    monkeypatch.setattr("catalpa_tooling.local_proxy.PROXY_SETTLE_SECONDS", 0.0)


@pytest.fixture
def isolated_tooling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset ``TOOLING_CONFIG`` so ``load_project_config(tmp_path)`` uses that tree."""
    monkeypatch.delenv("TOOLING_CONFIG", raising=False)


@pytest.fixture(scope="session")
def minimal_config() -> ProjectConfig:
    """``ProjectConfig`` for the committed minimal_project fixture directory."""
    prev = os.environ.pop("TOOLING_CONFIG", None)
    try:
        return load_project_config(_MINIMAL_ROOT)
    finally:
        if prev is not None:
            os.environ["TOOLING_CONFIG"] = prev


@pytest.fixture
def minimal_project(tmp_path: Path, isolated_tooling: None) -> ProjectConfig:
    """Copy minimal_project fixture tree into ``tmp_path`` and load ``ProjectConfig``."""
    write_minimal_tooling_tree(tmp_path)
    return load_project_config(tmp_path)


@pytest.fixture(autouse=True)
def _no_real_registry_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """dk asks gh, the environment or a terminal for a pull's registry token: tests never reach
    the real gh or the developer's environment."""
    from catalpa_tooling.fcos import registry

    monkeypatch.setattr(registry, "_gh", lambda *a: None)
    monkeypatch.delenv(registry.TOKEN_ENV, raising=False)
    monkeypatch.delenv(registry.USER_ENV, raising=False)
    monkeypatch.delenv("GITHUB_ACTOR", raising=False)


@pytest.fixture(autouse=True)
def _no_ssh_connection_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests see dk's plain ssh argv and never make ~/.ssh/dk-control (test_ssh_reuse turns it on)."""
    monkeypatch.setenv("DK_SSH_REUSE", "0")
