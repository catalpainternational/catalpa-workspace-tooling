"""Stale local stack detection: image labels vs the current checkout."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from catalpa_tooling import stale_stack
from catalpa_tooling.config import load_project_config
from catalpa_tooling.stale_stack import (
    LABEL_GIT_SHA,
    LABEL_IMAGE_TAG,
    SKIP_ENV_VAR,
    _co_builders,
    compose_args_after_stale_check,
    drop_no_build_when_stale,
    label_override_yaml,
    label_target_services,
    should_ensure_stack_checkout,
    stack_images_match_checkout,
    up_after_rebuild,
    write_label_override,
)
from tests.helpers import write_minimal_tooling_tree

TAG = "my-branch"
SHA = "abc1234"


@pytest.fixture
def config(tmp_path: Path):
    write_minimal_tooling_tree(tmp_path)
    return load_project_config(tmp_path)


def _env(tag: str = TAG, sha: str = SHA) -> dict[str, str]:
    return {"STACK_IMAGE_TAG": tag, "VITE_GIT_SHA": sha}


def _fake_docker(
    monkeypatch: pytest.MonkeyPatch,
    *,
    services: dict,
    running: dict[str, str] | None = None,
    labels: dict[str, dict | None],
) -> list[list[str]]:
    """Fake every docker call stale_stack makes; returns the captured argv list.

    ``labels`` maps a container id or image ref to its labels dict, or None when docker has no
    such object locally.
    """
    calls: list[list[str]] = []
    running = running or {}

    class _Proc:
        def __init__(self, returncode: int = 0, stdout: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = ""

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["docker", "compose", "-f"] and "config" in cmd:
            return _Proc(stdout=json.dumps({"services": services}))
        if cmd[:3] == ["docker", "compose", "-f"] and "ps" in cmd:
            service = cmd[-1]
            return _Proc(stdout=running.get(service, ""))
        if cmd[:2] == ["docker", "container"] or cmd[:2] == ["docker", "image"]:
            ref = cmd[3]
            if ref not in labels or labels[ref] is None:
                return _Proc(returncode=1)
            return _Proc(stdout=json.dumps(labels[ref]))
        raise AssertionError(f"unexpected docker call: {cmd}")

    monkeypatch.setattr(stale_stack, "run_cmd", fake_run)
    return calls


def _build_service(image: str) -> dict:
    return {"image": image, "build": {"context": "."}}


def _matching_labels() -> dict[str, str]:
    return {LABEL_GIT_SHA: SHA, LABEL_IMAGE_TAG: TAG}


# --- should_ensure_stack_checkout -------------------------------------------------------


@pytest.mark.parametrize(
    "env_command,compose_args,expected",
    [
        ("db", None, True),
        ("manage", None, True),
        ("files", None, True),
        (None, [], True),
        (None, ["up", "-d"], True),
        (None, ["ps"], False),
        (None, ["logs", "-f"], False),
        (None, ["down"], False),
        (None, ["config"], False),
        # Stopping or removing containers must not rebuild and recreate them first.
        (None, ["stop"], False),
        (None, ["kill"], False),
        (None, ["rm", "-f"], False),
        (None, ["pause"], False),
        ("compose", ["stop", "web"], False),
        (None, ["restart"], True),  # restarting runs code, so it still checks
        (None, ["exec", "web", "sh"], True),
        ("compose", ["down", "-v"], False),
        ("wipe", [], False),
        ("info", None, True),  # returns before the hook; never actually reached
        ("docker", None, False),
        ("zabbix", None, False),
    ],
)
def test_should_ensure_stack_checkout(env_command, compose_args, expected) -> None:
    assert (
        should_ensure_stack_checkout(
            env_command, compose_args, use_prepulled_registry=False
        )
        is expected
    )


def test_prepulled_registry_skips_the_check() -> None:
    """Pinned remote envs are unchanged by this feature."""
    assert not should_ensure_stack_checkout("db", None, use_prepulled_registry=True)


def test_skip_env_var_opts_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SKIP_ENV_VAR, "1")
    assert not should_ensure_stack_checkout("db", None, use_prepulled_registry=False)


def test_skip_env_var_only_honours_exactly_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SKIP_ENV_VAR, "0")
    assert should_ensure_stack_checkout("db", None, use_prepulled_registry=False)


# --- label override ---------------------------------------------------------------------


def test_label_override_covers_every_stack_build_service(config) -> None:
    """Service names are per-project, so the override is generated rather than shipped."""
    text = label_override_yaml(config)
    for service in ("db", "web", "proxy"):
        assert f"  {config.stack_service(service)}:" in text
    assert text.count("build:") == 3
    assert f'{LABEL_GIT_SHA}: "${{VITE_GIT_SHA}}"' in text
    assert f'{LABEL_IMAGE_TAG}: "${{STACK_IMAGE_TAG}}"' in text


def test_only_web_gets_the_commit_label(config) -> None:
    """vk-2626: a commit label on db gives it a new image every commit, and up recreates it."""
    text = label_override_yaml(config)
    assert text.count(LABEL_GIT_SHA) == 1
    assert text.count(LABEL_IMAGE_TAG) == 3
    web_block = text.split(f"  {config.stack_service('web')}:")[1].split(f"  {config.stack_service('proxy')}:")[0]
    assert LABEL_GIT_SHA in web_block


def test_a_second_builder_of_the_web_tag_gets_the_commit_too(config) -> None:
    """Both builders of one tag need the same labels, or the last build strips the commit (#99)."""
    web = config.stack_service("web")
    resolved = {
        "services": {
            web: _build_service(f"reg/web:{TAG}"),
            "worker": _build_service(f"reg/web:{TAG}"),
            config.stack_service("db"): _build_service(f"reg/db:{TAG}"),
        }
    }
    assert set(stale_stack.commit_label_services(config, resolved)) == {web, "worker"}


def test_up_after_rebuild_does_not_build_again() -> None:
    assert up_after_rebuild(["up", "-d", "--build", "django"]) == ["up", "--no-build", "-d", "django"]
    assert up_after_rebuild(["up", "-d", "--no-build"]) == ["up", "-d", "--no-build"]
    assert up_after_rebuild(["exec", "web", "sh"]) == ["exec", "web", "sh"]


def test_write_label_override_is_outside_the_repo(config, tmp_path: Path) -> None:
    """Nothing to commit and nothing to gitignore, so projects need no repo changes."""
    path = Path(write_label_override(config))
    try:
        assert path.is_file()
        assert tmp_path not in path.parents
        assert "services:" in path.read_text(encoding="utf-8")
    finally:
        path.unlink(missing_ok=True)


# --- second builders of a stack image tag (#99) -------------------------------------------


@pytest.fixture(autouse=True)
def _reset_builder_warnings():
    """The warning is deduplicated per process, which would make test order significant."""
    stale_stack._warned_images.clear()


def _stack_services(config, *, web_image: str = f"reg/web:{TAG}") -> dict:
    out = {
        config.stack_service(r): _build_service(f"reg/{r}:{TAG}")
        for r in ("db", "proxy")
    }
    out[config.stack_service("web")] = _build_service(web_image)
    return out


def test_one_builder_per_tag_finds_nothing(config) -> None:
    """The premise of every test below: a normal stack has no co-builders to report.

    Without this, a `_co_builders` that returned everything would pass the tests that follow.
    """
    resolved = {"services": _stack_services(config)}
    assert _co_builders(resolved, ("db", "web", "proxy")) == {}
    assert _co_builders(resolved, stale_stack.stack_build_services(config)) == {}


def test_a_second_building_service_on_the_web_tag_is_found(config) -> None:
    """The swlt_ws2 shape: a one-shot `migrate` sharing the app image."""
    web = config.stack_service("web")
    services = _stack_services(config)
    services["migrate"] = _build_service(f"reg/web:{TAG}")
    found = _co_builders({"services": services}, stale_stack.stack_build_services(config))
    assert found == {f"reg/web:{TAG}": sorted([web, "migrate"])}


def test_an_image_only_second_service_is_not_a_co_builder(config) -> None:
    """It runs the tag, it does not produce it — so it cannot strip the labels."""
    services = _stack_services(config)
    services["migrate"] = {"image": f"reg/web:{TAG}"}  # no build section
    assert _co_builders({"services": services}, stale_stack.stack_build_services(config)) == {}


def test_a_builder_of_an_unrelated_tag_is_not_a_co_builder(config) -> None:
    """Only services building a *stack* image matter; `node` and friends are untouched."""
    services = _stack_services(config)
    services["node"] = _build_service("reg/node:dev")
    assert _co_builders({"services": services}, stale_stack.stack_build_services(config)) == {}


def test_label_targets_fall_back_to_the_stack_roles(config) -> None:
    """No compose file to resolve means exactly the previous behaviour, not an error."""
    assert label_target_services(config) == stale_stack.stack_build_services(config)


def test_label_targets_fall_back_when_compose_config_fails(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A docker that is down or a compose file that will not resolve must not break the build."""

    class _Proc:
        returncode = 1
        stdout = ""
        stderr = "boom"

    monkeypatch.setattr(stale_stack, "run_cmd", lambda *_a, **_k: _Proc())
    assert label_target_services(config, "compose.yml", _env()) == (
        stale_stack.stack_build_services(config)
    )


def test_label_targets_include_the_second_builder(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = _stack_services(config)
    services["migrate"] = _build_service(f"reg/web:{TAG}")
    _fake_docker(monkeypatch, services=services, labels={})
    targets = label_target_services(config, "compose.yml", _env())
    assert set(targets) == set(stale_stack.stack_build_services(config)) | {"migrate"}


def test_the_override_stamps_the_second_builder_too(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The point of the whole change: migrate's build carries the labels, so whichever
    build lands last on that tag, the image keeps them."""
    services = _stack_services(config)
    services["migrate"] = _build_service(f"reg/web:{TAG}")
    _fake_docker(monkeypatch, services=services, labels={})
    text = label_override_yaml(config, label_target_services(config, "compose.yml", _env()))
    assert "  migrate:\n    build:\n      labels:\n" in text
    assert text.count("build:") == 4


def test_multiple_builders_are_reported_once(
    config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """`platform:` is the key this does not fix — tooling does not own it — so say so.

    Once per process, not once per compose invocation: a single `dk dev up` resolves twice.
    """
    services = _stack_services(config)
    services["migrate"] = _build_service(f"reg/web:{TAG}")
    _fake_docker(monkeypatch, services=services, labels={})
    label_target_services(config, "compose.yml", _env())
    label_target_services(config, "compose.yml", _env())
    err = capsys.readouterr().err
    assert err.count(f"reg/web:{TAG}") == 1
    assert "migrate" in err and "platform:" in err


def test_nothing_is_reported_for_a_single_builder(
    config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Otherwise the note would be background noise on every project, every run."""
    _fake_docker(monkeypatch, services=_stack_services(config), labels={})
    label_target_services(config, "compose.yml", _env())
    assert capsys.readouterr().err == ""


# --- detection --------------------------------------------------------------------------


def test_matching_labels_are_not_stale(config, monkeypatch: pytest.MonkeyPatch) -> None:
    services = {
        config.stack_service(r): _build_service(f"reg/{r}:{TAG}")
        for r in ("db", "web", "proxy")
    }
    _fake_docker(
        monkeypatch,
        services=services,
        labels={f"reg/{r}:{TAG}": _matching_labels() for r in ("db", "web", "proxy")},
    )
    assert stack_images_match_checkout(config, "compose.yml", _env()) is None


def test_tag_mismatch_is_stale(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """The branch-switch case: containers still running last branch's images."""
    db = config.stack_service("db")
    _fake_docker(
        monkeypatch,
        services={db: _build_service(f"reg/db:{TAG}")},
        running={db: "container1"},
        labels={"container1": {LABEL_GIT_SHA: SHA, LABEL_IMAGE_TAG: "other-branch"}},
    )
    reason = stack_images_match_checkout(config, "compose.yml", _env())
    assert reason is not None
    assert reason.containers_running
    assert "other-branch" in reason.detail


def test_sha_mismatch_is_stale(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """Same branch, HEAD moved — the tag alone cannot catch this."""
    web = config.stack_service("web")
    _fake_docker(
        monkeypatch,
        services={web: _build_service(f"reg/web:{TAG}")},
        labels={f"reg/web:{TAG}": {LABEL_GIT_SHA: "0000000", LABEL_IMAGE_TAG: TAG}},
    )
    reason = stack_images_match_checkout(config, "compose.yml", _env())
    assert reason is not None
    assert reason.service == web
    assert "0000000" in reason.detail


def test_db_is_checked_on_the_branch_alone(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """vk-2626: the db image carries no commit, so an old commit on it is not a reason to rebuild."""
    db = config.stack_service("db")
    web = config.stack_service("web")
    _fake_docker(
        monkeypatch,
        services={
            db: _build_service(f"reg/db:{TAG}"),
            web: _build_service(f"reg/web:{TAG}"),
        },
        labels={
            f"reg/db:{TAG}": {LABEL_IMAGE_TAG: TAG},
            f"reg/web:{TAG}": _matching_labels(),
        },
    )
    assert stack_images_match_checkout(config, "compose.yml", _env()) is None


def test_db_on_another_branch_is_still_stale(config, monkeypatch: pytest.MonkeyPatch) -> None:
    db = config.stack_service("db")
    _fake_docker(
        monkeypatch,
        services={db: _build_service(f"reg/db:{TAG}")},
        labels={f"reg/db:{TAG}": {LABEL_IMAGE_TAG: "other-branch"}},
    )
    reason = stack_images_match_checkout(config, "compose.yml", _env())
    assert reason is not None
    assert reason.service == db


def test_missing_labels_are_stale(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """First command after upgrading: images predate the labels, so rebuild once."""
    db = config.stack_service("db")
    _fake_docker(
        monkeypatch,
        services={db: _build_service(f"reg/db:{TAG}")},
        labels={f"reg/db:{TAG}": {"com.docker.compose.project": "x"}},
    )
    reason = stack_images_match_checkout(config, "compose.yml", _env())
    assert reason is not None
    assert "no catalpa.* build labels" in reason.detail


def test_no_container_and_no_local_image_is_stale(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The NCD repro: stack down, branch tag never built.

    The issue's original rule 4 called this "not stale", which is exactly what let
    `dk dev db restore` proceed to `manifest unknown`. Nothing to compare against means build.
    """
    db = config.stack_service("db")
    _fake_docker(
        monkeypatch,
        services={db: _build_service(f"reg/db:{TAG}")},
        labels={},
    )
    reason = stack_images_match_checkout(config, "compose.yml", _env())
    assert reason is not None
    assert not reason.containers_running
    assert "no running container and no local image" in reason.detail


def test_image_only_service_is_never_stale(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service with no `build:` can never carry the labels.

    Reporting it stale would rebuild on every single command, forever, with no way to converge.
    """
    db = config.stack_service("db")
    _fake_docker(
        monkeypatch,
        services={db: {"image": "postgres:17"}},  # no build section
        labels={},
    )
    assert stack_images_match_checkout(config, "compose.yml", _env()) is None


def test_missing_expected_values_skips_the_check(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed `git rev-parse` must not make everything look stale."""
    calls = _fake_docker(monkeypatch, services={}, labels={})
    assert stack_images_match_checkout(config, "compose.yml", _env(sha="")) is None
    assert stack_images_match_checkout(config, "compose.yml", _env(tag="")) is None
    assert calls == []  # no inspect tax when there is nothing to compare


# --- rebuild behaviour ------------------------------------------------------------------


def _patch_rebuild(monkeypatch: pytest.MonkeyPatch, reason) -> list[str]:
    actions: list[str] = []
    monkeypatch.setattr(
        stale_stack, "stack_images_match_checkout", lambda *_a, **_k: reason
    )
    import catalpa_tooling.compose as compose_mod
    import catalpa_tooling.remote_deploy as remote_deploy_mod

    monkeypatch.setattr(
        remote_deploy_mod,
        "_ensure_local_stack_images_built",
        lambda *_a, **_k: actions.append("build") or 0,
    )

    class _Proc:
        returncode = 0

    def fake_compose(_compose_file, *args, **kwargs):
        extra = kwargs.get("extra_compose_files") or []
        actions.append(f"compose {' '.join(args)}" + (f" +{','.join(extra)}" if extra else ""))
        return _Proc()

    monkeypatch.setattr(compose_mod, "_compose", fake_compose)
    return actions


def test_stopped_stack_builds_only(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not surprise-start a stack the user deliberately left down."""
    reason = stale_stack.StaleReason("db", "no local image", containers_running=False)
    actions = _patch_rebuild(monkeypatch, reason)
    rc, got = stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False
    )
    assert rc == 0
    assert got is reason
    assert actions == ["build"]


def test_running_stack_is_recreated(config, monkeypatch: pytest.MonkeyPatch) -> None:
    reason = stale_stack.StaleReason("db", "tag drift", containers_running=True)
    actions = _patch_rebuild(monkeypatch, reason)
    rc, _ = stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False
    )
    assert rc == 0
    assert actions == ["build", "compose up -d"]


def test_recreate_keeps_the_env_overrides(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recreating without the local proxy override publishes caddy's own ports 80/443, which the
    machine-wide proxy already holds, so the stack fails to come back.
    """
    reason = stale_stack.StaleReason("db", "tag drift", containers_running=True)
    actions = _patch_rebuild(monkeypatch, reason)
    rc, _ = stale_stack.ensure_stack_matches_checkout(
        config,
        "compose.yml",
        _env(),
        use_prepulled_registry=False,
        extra_compose_files=["/tmp/proxy-override.yaml"],
    )
    assert rc == 0
    assert actions == ["build", "compose up -d +/tmp/proxy-override.yaml"]


def test_recreate_false_leaves_the_up_to_the_caller(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`dk dev up` runs its own `up` moments later; recreating twice is pure waste."""
    reason = stale_stack.StaleReason("db", "tag drift", containers_running=True)
    actions = _patch_rebuild(monkeypatch, reason)
    rc, _ = stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False, recreate=False
    )
    assert rc == 0
    assert actions == ["build"]


@pytest.mark.parametrize("recreate,every_service", [(False, True), (True, False)])
def test_the_caller_s_up_gets_every_image_built_here(
    config, monkeypatch: pytest.MonkeyPatch, recreate: bool, every_service: bool
) -> None:
    """vk-2626: when the caller runs `up` next, build everything now so its `up` builds nothing.

    Other commands (`db restore`, `manage`) keep building only the stack roles.
    """
    reason = stale_stack.StaleReason("web", "HEAD moved", containers_running=True)
    _patch_rebuild(monkeypatch, reason)
    import catalpa_tooling.remote_deploy as remote_deploy_mod

    seen: dict[str, object] = {}
    monkeypatch.setattr(
        remote_deploy_mod,
        "_ensure_local_stack_images_built",
        lambda *_a, **kw: seen.update(kw) or 0,
    )
    stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False, recreate=recreate
    )
    assert seen["every_service"] is every_service


def test_failed_build_aborts(config, monkeypatch: pytest.MonkeyPatch) -> None:
    reason = stale_stack.StaleReason("db", "tag drift", containers_running=True)
    _patch_rebuild(monkeypatch, reason)
    import catalpa_tooling.remote_deploy as remote_deploy_mod

    monkeypatch.setattr(
        remote_deploy_mod, "_ensure_local_stack_images_built", lambda *_a, **_k: 3
    )
    rc, _ = stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False
    )
    assert rc == 3


def test_rebuild_builds_the_env_compose_file(config, monkeypatch: pytest.MonkeyPatch) -> None:
    """The check reads images from the env's compose file, so the rebuild must build from it too.

    Building the production file instead leaves the dev images stale and costs a full production
    build on every new commit.
    """
    reason = stale_stack.StaleReason("db", "tag drift", containers_running=False)
    _patch_rebuild(monkeypatch, reason)
    import catalpa_tooling.remote_deploy as remote_deploy_mod

    seen: dict[str, object] = {}

    def fake_build(*_a, **kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(remote_deploy_mod, "_ensure_local_stack_images_built", fake_build)
    stale_stack.ensure_stack_matches_checkout(
        config, "compose.dev.yml", _env(), use_prepulled_registry=False
    )
    assert seen["compose_file"] == "compose.dev.yml"


def test_dry_run_reports_without_rebuilding(
    config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A central hook that can burn fifteen minutes on a dry run is its own footgun."""
    reason = stale_stack.StaleReason("db", "tag drift", containers_running=True)
    actions = _patch_rebuild(monkeypatch, reason)
    rc, _ = stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False, dry_run=True
    )
    assert rc == 0
    assert actions == []
    assert "would rebuild" in capsys.readouterr().err


def test_not_stale_does_nothing(config, monkeypatch: pytest.MonkeyPatch) -> None:
    actions = _patch_rebuild(monkeypatch, None)
    rc, got = stale_stack.ensure_stack_matches_checkout(
        config, "compose.yml", _env(), use_prepulled_registry=False
    )
    assert (rc, got) == (0, None)
    assert actions == []


# --- the override actually reaches the build ---------------------------------------------


def test_compose_yml_build_passes_the_label_override(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without this the images never get labelled and every command would look stale."""
    import catalpa_tooling.dk_stack as dk_stack

    seen: dict[str, object] = {}

    class _Proc:
        returncode = 0

    def fake_run(cmd, **_kwargs):
        seen["cmd"] = list(cmd)
        # The file must still exist while compose runs, and be cleaned up afterwards.
        override = cmd[cmd.index("-f", 4) + 1]
        seen["override_text"] = Path(override).read_text(encoding="utf-8")
        seen["override_path"] = override
        return _Proc()

    monkeypatch.setattr(dk_stack, "run_cmd", fake_run)
    monkeypatch.setattr(dk_stack, "restore_controlling_tty", lambda: None)

    assert dk_stack.compose_yml_build(config, env_add={}) == 0

    cmd = seen["cmd"]
    assert cmd[:2] == ["docker", "compose"]
    assert cmd.count("-f") == 2
    assert LABEL_GIT_SHA in str(seen["override_text"])
    assert not Path(str(seen["override_path"])).exists()  # temp file cleaned up


@pytest.mark.parametrize(
    ("compose_file", "expected"), [(None, "compose.yml"), ("compose.dev.yml", "compose.dev.yml")]
)
def test_compose_yml_build_uses_the_given_compose_file(
    config, monkeypatch: pytest.MonkeyPatch, compose_file, expected
) -> None:
    """`dk build` keeps building the production file; local envs build their own."""
    import catalpa_tooling.dk_stack as dk_stack

    seen: dict[str, list[str]] = {}

    class _Proc:
        returncode = 0

    def fake_run(cmd, **_kwargs):
        seen["cmd"] = list(cmd)
        return _Proc()

    monkeypatch.setattr(dk_stack, "run_cmd", fake_run)
    monkeypatch.setattr(dk_stack, "restore_controlling_tty", lambda: None)

    assert dk_stack.compose_yml_build(config, env_add={}, compose_file=compose_file) == 0
    cmd = seen["cmd"]
    assert cmd[cmd.index("-f") + 1] == expected


@pytest.mark.parametrize("every_service", [False, True])
def test_compose_yml_build_every_service_names_none(
    config, monkeypatch: pytest.MonkeyPatch, every_service: bool
) -> None:
    """`build` with no names builds every service, gis's frontend and tiles included (vk-2626)."""
    import catalpa_tooling.dk_stack as dk_stack

    seen: dict[str, list[str]] = {}

    class _Proc:
        returncode = 0

    monkeypatch.setattr(dk_stack, "run_cmd", lambda cmd, **_k: seen.update(cmd=list(cmd)) or _Proc())
    monkeypatch.setattr(dk_stack, "restore_controlling_tty", lambda: None)

    dk_stack.compose_yml_build(config, env_add={}, every_service=every_service)
    after_build = seen["cmd"][seen["cmd"].index("build") + 1 :]
    assert (after_build == []) is every_service


def test_compose_path_stamps_labels_only_when_it_may_build() -> None:
    from catalpa_tooling.env_handlers import _compose_args_may_build

    assert _compose_args_may_build([]) is True  # defaults to `up -d`
    assert _compose_args_may_build(["up", "-d"]) is True
    assert _compose_args_may_build(["up", "-d", "--build"]) is True
    assert _compose_args_may_build(["build"]) is True
    assert _compose_args_may_build(["up", "--no-build"]) is False
    assert _compose_args_may_build(["ps"]) is False
    assert _compose_args_may_build(["down"]) is False


# --- up --no-build ----------------------------------------------------------------------


def test_no_build_is_dropped_when_stale() -> None:
    assert drop_no_build_when_stale(["up", "-d", "--no-build"]) == ["up", "-d"]


def test_no_build_untouched_for_other_verbs() -> None:
    assert drop_no_build_when_stale(["down"]) == ["down"]
    assert drop_no_build_when_stale(["up", "-d"]) == ["up", "-d"]
    assert drop_no_build_when_stale([]) == []


# --- vk-2626 wiring --------------------------------------------------------------------


def test_after_a_stale_rebuild_the_up_does_not_build() -> None:
    """The second build was the 297 s; the `up` that follows the hook's build must not repeat it."""
    reason = stale_stack.StaleReason("web", "HEAD moved", containers_running=True)
    up = ["up", "-d"]
    assert compose_args_after_stale_check(up, reason, caller_runs_up=True, dry_run=False) == [
        "up", "--no-build", "-d",
    ]  # fmt: skip
    # Not stale, or not an `up`: untouched, so compose's own --build still runs.
    assert compose_args_after_stale_check(up, None, caller_runs_up=True, dry_run=False) == up
    assert compose_args_after_stale_check(up, reason, caller_runs_up=False, dry_run=False) == up
    # A dry run built nothing.
    assert compose_args_after_stale_check(
        ["up", "-d", "--no-build"], reason, caller_runs_up=True, dry_run=True
    ) == ["up", "-d"]


@pytest.mark.parametrize("every_service", [False, True])
def test_the_build_for_an_up_uses_the_up_s_environment(
    config, monkeypatch: pytest.MonkeyPatch, every_service: bool
) -> None:
    """Placeholders keep a role-only build from failing; the images an `up` runs get the real env."""
    import catalpa_tooling.remote_deploy as remote_deploy_mod

    seen: dict = {}
    monkeypatch.setattr(
        remote_deploy_mod, "compose_yml_build", lambda _c, **kw: seen.update(kw) or 0
    )
    remote_deploy_mod._ensure_local_stack_images_built(
        config, {"SITE_ORIGIN": "https://real.example"}, use_prepulled_registry=False,
        every_service=every_service,
    )  # fmt: skip
    assert seen["every_service"] is every_service
    env = seen["env_add"]
    assert env["SITE_ORIGIN"] == "https://real.example"
    assert ("DJANGO_ORIGIN" in env) is not every_service


def test_the_written_override_puts_the_commit_on_web_only(
    config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through the resolved compose config, as `compose build` and `up` get it."""
    services = {
        config.stack_service(r): _build_service(f"reg/{r}:{TAG}") for r in ("db", "web", "proxy")
    }
    _fake_docker(monkeypatch, services=services, labels={})
    path = Path(write_label_override(config, "compose.yml", _env()))
    try:
        text = path.read_text(encoding="utf-8")
    finally:
        path.unlink()
    assert text.count(LABEL_GIT_SHA) == 1
    web = text.split(f"  {config.stack_service('web')}:")[1].split("\n  ")[0:4]
    assert any(LABEL_GIT_SHA in line for line in web)


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker compose config")
def test_dk_env_up_after_a_stale_rebuild_runs_with_no_build(tmp_path, monkeypatch) -> None:
    """The call site in `handle_env_command`: a stale `dk <env> up -d` reaches compose as --no-build."""
    from catalpa_tooling import env_handlers
    from tests.test_compose_secrets_preflight import _handler

    call, runs = _handler(tmp_path, monkeypatch, extra_secret=False, token=None, argv=["up", "-d"])
    reason = stale_stack.StaleReason("web", "HEAD moved", containers_running=True)
    monkeypatch.setattr(env_handlers, "ensure_stack_matches_checkout", lambda *_a, **_k: (0, reason))
    assert call() == 0
    assert "--no-build" in runs[-1] and "--build" not in runs[-1], runs
