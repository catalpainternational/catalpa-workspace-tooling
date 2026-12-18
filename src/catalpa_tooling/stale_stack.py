"""Detect stack images left over from another branch or an older HEAD, and rebuild them.

``COMPOSE_PROJECT_NAME`` is fixed per env, but ``STACK_IMAGE_TAG`` falls through to the git
branch name (``_default_image_tag``) whenever the env pins no ``image_tag``. For unpinned envs —
``dev``, ``full`` — every ``git checkout`` therefore changes which image the stack refers to,
while the containers and local images from the previous branch stay exactly where they were.
``dk dev manage`` / ``dk full db restore`` then happily talk to last branch's stack.

The image is the source of truth: builds are stamped with ``catalpa.stack_image_tag``, and web's
image also with ``catalpa.git_sha`` (``label_override_yaml`` says why only web's), and the check
compares those labels against local git. There are no
fingerprint files and no persisted state — everything is derived from ``config`` and ``env_add``
on each run.

Tooling stamps the labels itself, through a generated label-only compose override passed as an
extra ``-f`` at build time, so projects pick this up by upgrading tooling alone rather than by
editing their own compose files.

Scope: the services in ``stack_build_services`` (db / web / proxy) — exactly the set
``_ensure_local_stack_images_built`` can rebuild. The dev-only ``node`` service is deliberately
excluded; reporting it stale would produce a rebuild path that cannot fix it. See issue #67.

Those three roles are what is *checked*. What is *labelled* is wider, and has to be: a project
may point a second compose service at a stack image — a one-shot ``migrate`` sharing the app
image is the common case — and compose then builds that tag once per service, last writer wins.
A build with no label override produces an image with no ``catalpa.*`` labels, so when it wins
the check reports "built outside dk" about an image dk built moments earlier, on every run,
forever. ``label_target_services`` therefore derives the label targets from the resolved
``image:`` of each service rather than from the three role names. See issue #99.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.dk_stack import stack_build_services
from catalpa_tooling.run_cmd import run as run_cmd

LABEL_GIT_SHA = "catalpa.git_sha"
LABEL_IMAGE_TAG = "catalpa.stack_image_tag"

SKIP_ENV_VAR = "DK_SKIP_STALE_STACK"

# Metadata / host-only commands, and anything that tears the stack down or only reads it.
# `info`, `secrets`, `dc-backup` and `host` return before the deploy context loads, so they can
# never reach the hook and need no entry here.
_SKIP_ENV_COMMANDS = frozenset(
    {"docker", "zabbix", "storage", "ensure_volumes", "trust-caddy-cert"}
)
# Compose verbs that only read the stack. `--worktree` lets exactly these through for an env it does
# not isolate (#105), so they must never reach the stale-stack hook: it can rebuild and `up -d`.
READ_ONLY_COMPOSE_VERBS = frozenset({"ps", "logs", "config"})
_SKIP_COMPOSE_VERBS = frozenset({"down", "stop", "kill", "rm", "pause"}) | READ_ONLY_COMPOSE_VERBS


@dataclass(frozen=True)
class StaleReason:
    """Why the local stack no longer matches the checkout."""

    service: str
    detail: str
    containers_running: bool

    def __str__(self) -> str:
        return f"{self.service}: {self.detail}"


def should_ensure_stack_checkout(
    env_command: str | None,
    compose_args: list[str] | None,
    *,
    use_prepulled_registry: bool,
) -> bool:
    """True when this command should verify the stack matches the checkout before running.

    Opt-out rather than an allowlist, so new subcommands are covered by default.
    """
    if use_prepulled_registry:
        return False
    if (os.environ.get(SKIP_ENV_VAR) or "").strip() == "1":
        return False
    if env_command in _SKIP_ENV_COMMANDS:
        return False
    if env_command == "wipe":
        return False
    if env_command in (None, "compose"):
        verb = (compose_args or ["up"])[0] if compose_args else "up"
        if verb in _SKIP_COMPOSE_VERBS:
            return False
    return True


def label_override_yaml(
    config: ProjectConfig,
    services: tuple[str, ...] | None = None,
    commit_services: tuple[str, ...] | None = None,
) -> str:
    """Compose fragment stamping the catalpa labels onto every service that builds a stack image.

    Service names are per-project (``web`` is ``django`` on some stacks), so this is generated
    rather than shipped as a static asset. ``services`` defaults to the three stack roles; pass
    the wider set from ``label_target_services`` when the resolved compose config is available.

    Only ``commit_services`` (default: the web role) get the commit label. A label is part of the
    image, so stamping the commit onto the db image gives it a new id on every commit, and
    ``up`` then recreates the database for a code-only change (vk-2626: a 21 s outage). The
    branch label is the same from commit to commit, so it goes on every image.
    """
    names = stack_build_services(config) if services is None else services
    with_commit = (config.stack_service("web"),) if commit_services is None else commit_services
    lines = ["# Generated by catalpa-tooling. Not written to the repo.", "services:"]
    for service in names:
        lines.extend([f"  {service}:", "    build:", "      labels:"])
        if service in with_commit:
            lines.append(f'        {LABEL_GIT_SHA}: "${{VITE_GIT_SHA}}"')
        lines.append(f'        {LABEL_IMAGE_TAG}: "${{STACK_IMAGE_TAG}}"')
    return "\n".join(lines) + "\n"


def commit_label_services(config: ProjectConfig, resolved: dict | None = None) -> tuple[str, ...]:
    """The services whose image carries the commit label: web, and anything building web's tag.

    A second builder of the web tag has to get the same labels as web, or the last build wins and
    strips the commit off (#99).
    """
    web = config.stack_service("web")
    names = [web]
    for builders in _co_builders(resolved or {}, (web,)).values():
        names.extend(b for b in builders if b not in names)
    return tuple(names)


def _co_builders(resolved: dict, stack_services: tuple[str, ...]) -> dict[str, list[str]]:
    """Map each stack image built by more than one service to every service that builds it.

    Pure, so the interesting part is testable without docker. ``resolved`` is the output of
    ``docker compose config --format json``; compose has already normalised ``build:`` to a
    mapping there, so "has a build" is simply a truthy ``build`` key.
    """
    services = resolved.get("services") or {}
    if not isinstance(services, dict):
        return {}

    def _image(name: str) -> str:
        spec = services.get(name)
        if not isinstance(spec, dict):
            return ""
        return str(spec.get("image") or "").strip()

    stack_images = {img for img in (_image(s) for s in stack_services) if img}
    if not stack_images:
        return {}

    builders: dict[str, list[str]] = {img: [] for img in sorted(stack_images)}
    for name, spec in services.items():
        if not isinstance(spec, dict) or not spec.get("build"):
            continue
        image = str(spec.get("image") or "").strip()
        if image in builders:
            builders[image].append(str(name))
    return {img: sorted(names) for img, names in builders.items() if len(names) > 1}


def label_target_services(
    config: ProjectConfig,
    compose_file: str | None = None,
    env_add: dict[str, str] | None = None,
    *,
    resolved: dict | None = None,
) -> tuple[str, ...]:
    """Every service that builds a stack image, derived from the resolved compose config.

    The three stack roles are the starting point, so a project whose compose cannot be resolved —
    or whose docker is unavailable — gets exactly the previous behaviour rather than an error.
    When the compose file does resolve, a role without a ``build:`` is left out.
    Anything else that builds the same tag is added, because compose builds that tag once per
    service and the last build owns it: a co-builder without the override silently strips the
    labels off an image dk just stamped (#99).

    Resolution uses ``compose_file`` alone, not the overrides a caller may also pass to the
    build. Those are tooling's own generated files — the local proxy's and dc-backup's TLS —
    and none of them declares a service that builds a stack image; a project override that did
    would fall back to the three roles rather than misbehave.
    """
    names = list(stack_build_services(config))
    if compose_file is None:
        return tuple(names)

    if resolved is None:
        resolved = _compose_config(config, compose_file, env_add or {})
    if resolved.get("services"):
        # A role that only pulls a public image (Laravel's `db: postgres:16`) has no `build:`.
        # Stamping labels onto it would add a build section with no context, which fails (#241).
        built = {n for n, spec in resolved["services"].items() if isinstance(spec, dict) and spec.get("build")}
        names = [n for n in names if n in built]
    shared = _co_builders(resolved, stack_build_services(config))
    for image, builders in shared.items():
        _warn_multiple_builders(image, builders)
        for builder in builders:
            if builder not in names:
                names.append(builder)
    return tuple(names)


# Images already warned about, so a single `dk` command says this once rather than once per
# compose invocation. Process-scoped: every `dk` run is a fresh process.
_warned_images: set[str] = set()


def _warn_multiple_builders(image: str, builders: list[str]) -> None:
    if image in _warned_images:
        return
    _warned_images.add(image)
    print(
        f"Note: {image} is built by more than one compose service ({', '.join(builders)}). "
        "Compose builds that tag once per service and the last build wins, so per-service "
        "build settings on the losing definitions are silently discarded — `platform:` "
        "especially. Consider giving the tag one builder and letting the others run the image.",
        file=sys.stderr,
    )


def write_label_override(
    config: ProjectConfig,
    compose_file: str | None = None,
    env_add: dict[str, str] | None = None,
) -> str:
    """Write the label override to a temp file and return its path.

    Compose resolves relative ``build.context`` against the *first* ``-f``'s directory, so this
    file living outside the repo does not disturb path resolution.

    Pass ``compose_file`` so the targets are derived from the resolved config; without it the
    override covers the three stack roles only.
    """
    resolved = _compose_config(config, compose_file, env_add or {}) if compose_file else {}
    services = label_target_services(config, compose_file, env_add, resolved=resolved)
    fd, path = tempfile.mkstemp(prefix="catalpa-stack-labels-", suffix=".yaml")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(label_override_yaml(config, services, commit_label_services(config, resolved)))
    return path


def _compose_config(
    config: ProjectConfig, compose_file: str, env_add: dict[str, str]
) -> dict:
    """Resolved compose config as JSON (same env as ``compose build``)."""
    run_env = os.environ.copy()
    run_env.update(env_add)
    proc = run_cmd(
        ["docker", "compose", "-f", compose_file, "config", "--format", "json"],
        cwd=config.repo_root,
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
        print_cmd=False,
    )
    if proc.returncode != 0:
        return {}
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return {}


def _inspect_labels(ref: str, env_add: dict[str, str], *, kind: str) -> dict[str, str] | None:
    """Labels for a local image or container, or None when it does not exist here."""
    run_env = os.environ.copy()
    run_env.update(env_add)
    proc = run_cmd(
        ["docker", kind, "inspect", ref, "--format", "{{json .Config.Labels}}"],
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
        print_cmd=False,
    )
    if proc.returncode != 0:
        return None
    try:
        parsed = json.loads((proc.stdout or "").strip() or "null")
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return {}
    return {str(k): str(v) for k, v in parsed.items()}


def stack_db_image_present(
    config: ProjectConfig, compose_file: str, env_add: dict[str, str]
) -> bool:
    """True when the resolved ``db`` image exists on this engine.

    The pre-``up`` build is what puts it there on a first run, and ``materialize_configs``
    runs one-off containers from it (``pgbackrest_volume_config.py``) *before* compose's own
    ``--build`` gets a chance to. So anything that skips that build has to assert this rather
    than infer it from the staleness answer: the label check is satisfied by a matching running
    *container* without ever looking for the image, so an untagged-but-running db would
    otherwise send ``docker run`` to the registry for a tag only ever built locally. See #75.
    """
    resolved = _compose_config(config, compose_file, env_add)
    spec = (resolved.get("services") or {}).get(config.stack_service("db"))
    if not isinstance(spec, dict):
        return False
    image_ref = str(spec.get("image") or "").strip()
    if not image_ref:
        return False
    return _inspect_labels(image_ref, env_add, kind="image") is not None


def pre_up_build_is_redundant(
    config: ProjectConfig,
    compose_file: str,
    env_add: dict[str, str],
    *,
    dry_run: bool,
) -> bool:
    """True when ``ensure_stack_matches_checkout`` has already settled the stack images.

    Call this only where that hook has just run and returned success. It left the images in a
    known-good state either way: they matched the checkout, or it rebuilt them with the very
    same ``_ensure_local_stack_images_built`` call the pre-``up`` build would make. What it
    does *not* establish is that the db image is on this engine, which is a separate premise
    — hence the check. A dry run reports without rebuilding, so it proves nothing. See #75.

    ``stack_images_match_checkout`` returns ``None`` for two different things: "the images
    match" and "there is nothing to compare against", the second when ``git rev-parse`` fails
    and ``VITE_GIT_SHA`` comes back empty. Only the first is a verification, so the same two
    values are required here rather than inferred from a bare ``None``.
    """
    if dry_run:
        return False
    if not (env_add.get("STACK_IMAGE_TAG") or "").strip():
        return False
    if not (env_add.get("VITE_GIT_SHA") or "").strip():
        return False
    return stack_db_image_present(config, compose_file, env_add)


def _running_container_id(
    config: ProjectConfig, compose_file: str, env_add: dict[str, str], service: str
) -> str | None:
    run_env = os.environ.copy()
    run_env.update(env_add)
    proc = run_cmd(
        ["docker", "compose", "-f", compose_file, "ps", "-q", service],
        cwd=config.repo_root,
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
        print_cmd=False,
    )
    if proc.returncode != 0:
        return None
    first = (proc.stdout or "").strip().splitlines()
    return first[0].strip() if first and first[0].strip() else None


def _mismatch(labels: dict[str, str], *, tag: str, sha: str | None) -> str | None:
    """Describe how these labels differ from the checkout, or None when they match.

    ``sha`` is None for an image that carries only the branch label (see ``label_override_yaml``).
    """
    got_sha = (labels.get(LABEL_GIT_SHA) or "").strip()
    got_tag = (labels.get(LABEL_IMAGE_TAG) or "").strip()
    if not got_tag or (sha is not None and not got_sha):
        return "image carries no catalpa.* build labels (built before this check existed, or built outside dk)"
    if got_tag != tag:
        return f"image was built for tag {got_tag!r}, checkout resolves to {tag!r}"
    if sha is not None and got_sha != sha:
        return f"image was built from {got_sha}, HEAD is {sha}"
    return None


def stack_images_match_checkout(
    config: ProjectConfig,
    compose_file: str,
    env_add: dict[str, str],
) -> StaleReason | None:
    """Return why the stack is stale, or None when it matches the current checkout."""
    tag = (env_add.get("STACK_IMAGE_TAG") or "").strip()
    sha = (env_add.get("VITE_GIT_SHA") or "").strip()
    if not tag or not sha:
        # Without both expected values there is nothing to compare against; declaring everything
        # stale on a failed `git rev-parse` would rebuild on every command.
        return None

    resolved = _compose_config(config, compose_file, env_add)
    services = resolved.get("services") or {}
    # Only web's image carries the commit; db and proxy are checked on the branch alone, and a
    # moved HEAD is caught on web, which rebuilds all three.
    with_commit = commit_label_services(config, resolved)

    for service in stack_build_services(config):
        want_sha = sha if service in with_commit else None
        spec = services.get(service)
        if not isinstance(spec, dict) or not spec.get("build"):
            # An image-only service can never carry the labels; treating it as stale would
            # rebuild on every single command forever.
            continue

        container = _running_container_id(config, compose_file, env_add, service)
        if container:
            labels = _inspect_labels(container, env_add, kind="container")
            if labels is not None:
                detail = _mismatch(labels, tag=tag, sha=want_sha)
                if detail:
                    return StaleReason(service, detail, containers_running=True)
                continue

        image_ref = str(spec.get("image") or "").strip()
        if not image_ref:
            continue
        labels = _inspect_labels(image_ref, env_add, kind="image")
        if labels is None:
            # No container and no local image for the expected tag. "Nothing to compare
            # against" means build — this is the case that produced `manifest unknown`
            # from `dk dev db restore` with the stack down.
            return StaleReason(
                service,
                f"no running container and no local image {image_ref!r}",
                containers_running=False,
            )
        detail = _mismatch(labels, tag=tag, sha=want_sha)
        if detail:
            return StaleReason(service, detail, containers_running=False)

    return None


def ensure_stack_matches_checkout(
    config: ProjectConfig,
    compose_file: str,
    env_add: dict[str, str],
    *,
    use_prepulled_registry: bool,
    dry_run: bool = False,
    recreate: bool = True,
    extra_compose_files: list[str] | None = None,
) -> tuple[int, StaleReason | None]:
    """Rebuild stack images when they no longer match the checkout.

    Returns ``(returncode, reason)``; a non-zero return aborts the original command. ``recreate``
    is False when the caller runs its own ``compose up`` straight afterwards, so the containers
    are not recreated twice. In that case every service with a ``build:`` is built here, not
    only the stack roles, so the caller's ``up`` can skip its own build (``up_after_rebuild``):
    building twice cost a code-only redeploy 297 s (vk-2626). ``extra_compose_files`` are the
    overrides a normal ``up`` of this env adds (the local proxy's), so recreated containers come
    back the way ``up`` starts them.
    """
    from catalpa_tooling.compose import _compose
    from catalpa_tooling.remote_deploy import _ensure_local_stack_images_built

    reason = stack_images_match_checkout(config, compose_file, env_add)
    if reason is None:
        return 0, None

    print(f"Stale local stack — {reason}", file=sys.stderr)

    if dry_run:
        # A central hook that can burn fifteen minutes on a dry run is a different
        # proposition from the build guards this sits alongside.
        print(
            f"dry-run: would rebuild stack images (set {SKIP_ENV_VAR}=1 to skip this check).",
            file=sys.stderr,
        )
        return 0, reason

    print("Rebuilding stack images to match the checkout …", file=sys.stderr)
    rc = _ensure_local_stack_images_built(
        config,
        env_add,
        use_prepulled_registry=use_prepulled_registry,
        compose_file=compose_file,
        every_service=not recreate,
    )
    if rc != 0:
        return rc, reason

    if reason.containers_running and recreate:
        print("Recreating running containers …", file=sys.stderr)
        # No --build: the images were just built with their labels, and a second build here
        # without the label override would retag them unlabelled.
        rc = _compose(
            compose_file,
            "up",
            "-d",
            check=False,
            env_add=env_add,
            extra_compose_files=extra_compose_files,
        ).returncode
        return rc, reason
    return 0, reason


def up_after_rebuild(compose_args: list[str]) -> list[str]:
    """``up`` with ``--no-build`` once ``ensure_stack_matches_checkout`` has built every service.

    Without it compose's ``--build`` sends the build context and builds every image a second
    time. A ``--build`` the user typed is dropped too: the images were built moments ago.
    """
    if not compose_args or compose_args[0] != "up":
        return compose_args
    out = [a for a in compose_args if a != "--build"]
    if "--no-build" not in out:
        i = 1
        out.insert(i, "--no-build")
    return out


def compose_args_after_stale_check(
    compose_args: list[str],
    stale_reason: StaleReason | None,
    *,
    caller_runs_up: bool,
    dry_run: bool,
) -> list[str]:
    """The caller's ``up`` arguments once ``ensure_stack_matches_checkout`` has run.

    Stale and about to ``up``: the hook has just built every service, so the ``up`` must not
    build them all again (vk-2626). A dry run built nothing, so it only drops ``--no-build``.
    """
    if stale_reason is None or not caller_runs_up:
        return compose_args
    if dry_run:
        return drop_no_build_when_stale(compose_args)
    return up_after_rebuild(compose_args)


def drop_no_build_when_stale(compose_args: list[str]) -> list[str]:
    """Remove ``--no-build`` from an ``up`` that would otherwise reuse a stale image."""
    if not compose_args or compose_args[0] != "up" or "--no-build" not in compose_args:
        return compose_args
    print(
        "Stale stack: ignoring --no-build so the images can be rebuilt "
        f"(set {SKIP_ENV_VAR}=1 to keep it).",
        file=sys.stderr,
    )
    return [a for a in compose_args if a != "--no-build"]
