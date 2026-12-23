"""#391: dk reads the db image's ``io.catalpa.db.contract`` label where it probes the pgBackRest helper.

Both probe sites (compose and Podman over ssh) run against a fake runtime; nothing contacts Docker.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalpa_tooling import pgbackrest_oneoff as oneoff
from catalpa_tooling import pgbackrest_volume_config as vc
from catalpa_tooling.config import load_project_config
from catalpa_tooling.fcos import backend as fcos_backend
from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env

FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = load_project_config(FIXTURES / "minimal_project")
RESOLVED = json.loads((FIXTURES / "compose_config_pgbackrest_secrets.json").read_text())
LABEL = "io.catalpa.db.contract"
IMAGE = "registry.example/proj-db:v1"


@pytest.fixture(autouse=True)
def _fresh_caches(monkeypatch):
    vc._HELPER_CHECKED.clear()
    monkeypatch.setattr(oneoff, "_WARNED", set(), raising=False)
    yield
    vc._HELPER_CHECKED.clear()


def labels(value: str | None) -> str:
    """``{{json .Config.Labels}}`` of an image with (or without) the contract label."""
    return json.dumps({"maintainer": "x", **({} if value is None else {LABEL: value})}) + "\n"


# --- compose ------------------------------------------------------------------------------------


class Compose:
    """Fake ``run_cmd``: the --version probe, ``compose config`` and ``image inspect``."""

    def __init__(self, inspect=(0, labels("1")), service=None, version=(0, "1\n"), profiled=False) -> None:
        self.profiled = profiled
        self.envs: list[dict[str, str]] = []
        self.inspect = inspect
        self.service = {"image": IMAGE} if service is None else service
        self.version = version
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append(argv)
        self.envs.append(kwargs.get("env") or {})
        if argv[-1] == "--version":
            rc, out = self.version
        elif "config" in argv:
            # Compose leaves a service behind an inactive profile out, unless it is named.
            hidden = self.profiled and argv[-1] != "db"
            rc, out = 0, json.dumps({"name": "proj", "services": {} if hidden else {"db": self.service}})
        elif argv[1:3] == ["image", "inspect"]:
            rc, out = self.inspect
        else:
            raise AssertionError(f"unexpected command: {argv}")
        return subprocess.CompletedProcess(argv, rc, out, "")

    @property
    def inspected(self) -> list[str]:
        return [a[3] for a in self.calls if a[1:3] == ["image", "inspect"]]


def require(monkeypatch, fake: Compose, **env_extra: str) -> None:
    env = {f"PGBR_S3_WRITE_{name}": "x" for name in ("BUCKET", "REGION", "KEY", "SECRET", "REPO_PATH", "STANZA")}
    assert apply_pgbackrest_env(RESOLVED, env, db_service="db")
    env.update(env_extra)
    monkeypatch.setattr(vc, "run_cmd", fake)
    vc.require_pgbackrest_helper(env, compose_file="compose.yaml", config=CONFIG)


def test_a_current_image_passes_silently(monkeypatch, capsys) -> None:
    fake = Compose()
    require(monkeypatch, fake)
    assert fake.inspected == [IMAGE]
    assert fake.calls[0][-1] == "--version"  # the probe stays, and runs first (it builds or pulls)
    assert capsys.readouterr().err == ""


def test_the_lookup_uses_the_one_offs_host_and_files(monkeypatch) -> None:
    fake = Compose()
    require(monkeypatch, fake, DOCKER_HOST="ssh://deploy@h.example")
    probe, config, inspect = fake.calls
    assert config == ["docker", "compose", "-f", "compose.yaml", "config", "--format", "json", "db"]
    assert inspect == ["docker", "image", "inspect", IMAGE, "--format", "{{json .Config.Labels}}"]
    assert probe[:4] == config[:4]
    assert [e.get("DOCKER_HOST") for e in fake.envs] == ["ssh://deploy@h.example"] * 3


def test_a_service_behind_an_inactive_profile_is_still_inspected(monkeypatch) -> None:
    fake = Compose(profiled=True)
    require(monkeypatch, fake)
    assert fake.inspected == [IMAGE]


def test_a_built_service_without_image_is_inspected_under_composes_name(monkeypatch) -> None:
    fake = Compose(service={"build": {"context": "."}})
    require(monkeypatch, fake)
    assert fake.inspected == ["proj-db"]


@pytest.mark.parametrize("out", [labels(None), "null\n"])
def test_an_unlabelled_image_warns_once_per_process_and_passes(monkeypatch, capsys, out) -> None:
    require(monkeypatch, Compose(inspect=(0, out)))
    require(monkeypatch, Compose(inspect=(0, out)), DOCKER_HOST="ssh://other")
    err = capsys.readouterr().err
    assert err.count("warning") == 1 and LABEL in err and "docs/DB_IMAGE_CONTRACT.md" in err


def test_a_too_old_image_is_refused_every_time(monkeypatch) -> None:
    for _ in range(2):  # a refused image is not cached as checked
        with pytest.raises(vc.HELPER_CHECK_ERRORS) as exc:
            require(monkeypatch, Compose(inspect=(0, labels("0"))))
        msg = str(exc.value)
        assert f"{LABEL}=0" in msg and "1 or newer" in msg


@pytest.mark.parametrize("value", ["2", "1.1", "banana", ""])
def test_an_unknown_contract_warns_and_passes(monkeypatch, capsys, value) -> None:
    require(monkeypatch, Compose(inspect=(0, labels(value))))
    err = capsys.readouterr().err
    assert "warning" in err and f"{LABEL}={value!r}" in err


@pytest.mark.parametrize("inspect", [(1, ""), (125, "Cannot connect"), (0, "not json"), (0, "[]")])
def test_an_image_that_cannot_be_inspected_says_nothing(monkeypatch, capsys, inspect) -> None:
    require(monkeypatch, Compose(inspect=inspect))
    assert capsys.readouterr().err == ""


def test_no_label_lookup_when_the_version_probe_fails(monkeypatch) -> None:
    fake = Compose(version=(127, ""))
    with pytest.raises(vc.PgbackrestHelperMissing):
        require(monkeypatch, fake)
    assert len(fake.calls) == 1


# --- quadlet (podman over ssh) ------------------------------------------------------------------


def require_on_host(monkeypatch, inspect=(0, labels("1")), version=(0, b"1\n")) -> list[list[str]]:
    calls: list[list[str]] = []

    def ssh(login, command, **kwargs):
        assert login == "deploy"  # the user that owns the Podman storage
        argv = shlex.split(command)
        calls.append(argv)
        rc, out = version if argv[-1] == "--version" else inspect
        return subprocess.CompletedProcess(argv, rc, out if isinstance(out, bytes) else out.encode(), b"")

    monkeypatch.setattr(fcos_backend, "volume_names", lambda committed: {})
    me = SimpleNamespace(
        host=SimpleNamespace(ssh=ssh), login="deploy", env_name="staging", committed=None,
        _db_quadlet=lambda: f"[Container]\nImage={IMAGE}\n",
    )  # fmt: skip
    fcos_backend.Backend._require_helper(me, "db restore")
    return calls


def test_quadlet_current_image_passes_silently(monkeypatch, capsys) -> None:
    calls = require_on_host(monkeypatch)
    assert calls[-1] == ["podman", "image", "inspect", IMAGE, "--format", "{{json .Config.Labels}}"]
    assert calls[0][-1] == "--version"
    assert capsys.readouterr().err == ""


def test_quadlet_unlabelled_image_warns_once_and_passes(monkeypatch, capsys) -> None:
    require_on_host(monkeypatch, inspect=(0, labels(None)))
    require_on_host(monkeypatch, inspect=(0, labels(None)))
    assert capsys.readouterr().err.count(LABEL) == 1


def test_quadlet_too_old_image_is_refused(monkeypatch) -> None:
    with pytest.raises(fcos_backend.Usage, match=f"staging db restore: .*{LABEL}=0"):
        require_on_host(monkeypatch, inspect=(0, labels("0")))


@pytest.mark.parametrize("rc", [1, 125, 255])
def test_quadlet_image_that_cannot_be_inspected_says_nothing(monkeypatch, capsys, rc) -> None:
    require_on_host(monkeypatch, inspect=(rc, ""))
    assert capsys.readouterr().err == ""
