"""``dk <env> render|check|diff|apply`` and ``secrets push`` for a compose env with ``render: true``."""

from __future__ import annotations

import argparse
import sys

import yaml

from catalpa_tooling.compose_render.render import (
    declared_secret_problems_for_env,
    generated_dir,
    optin_guard_problems_for_env,
    render_compose_env,
)
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.host import HostError
from catalpa_tooling.fcos.render import RenderError, compare_render, write_render

VERBS = ("render", "check", "diff", "apply")


def is_compose_render_command(ns: argparse.Namespace) -> bool:
    cmd = getattr(ns, "env_command", None)
    return cmd in VERBS or (cmd == "secrets" and getattr(ns, "secrets_command", None) == "push")


def handle(ns: argparse.Namespace, config: ProjectConfig, env_name: str) -> int:
    command = "secrets push" if ns.env_command == "secrets" else ns.env_command
    gen_dir = generated_dir(config, env_name)
    rel = gen_dir.relative_to(config.repo_root)
    try:
        render = render_compose_env(config, env_name)
    except RenderError as exc:
        print(f"dk {env_name} {command}: {exc}", file=sys.stderr)
        return 1
    diffs = compare_render(gen_dir, render.files)
    if command == "render":
        if getattr(ns, "dry_run", False):
            for line in diffs or ["(no changes)"]:
                print(line)
            return 0
        changed = write_render(gen_dir, render.files)
        for line in changed:
            print(line)
        print(f"{rel}: {len(render.files)} files, {len(changed)} changed. Commit them.", file=sys.stderr)
        return 0
    if diffs:
        print(f"{rel} differs from a fresh render (run `dk {env_name} render` and commit):", file=sys.stderr)
        for line in diffs:
            print(f"  {line}", file=sys.stderr)
        if command != "check":
            print(f"dk {env_name} {command}: not touching the host until the render is committed.", file=sys.stderr)
        return 1
    if command in ("check", "apply"):
        # #149: an opted-in project's old conf volume or incomplete write credentials. `check`
        # reports it; `apply` refuses before it touches the host.
        errors, warnings = optin_guard_problems_for_env(config, env_name)
        for w in warnings:
            print(f"Warning: {w}", file=sys.stderr)
        if errors:
            for e in errors:
                print(e, file=sys.stderr)
            if command != "check":
                print(f"dk {env_name} {command}: not touching the host until that is fixed.", file=sys.stderr)
            return 1
    if command == "check":
        try:
            problems = declared_secret_problems_for_env(config, env_name)
        except RenderError as exc:  # #356: compose refused (e.g. a variable credentials.yaml lacks)
            print(f"dk {env_name} check: {exc}", file=sys.stderr)
            return 1
        if problems:
            print("compose secrets whose source variable is not defined:", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        print(f"{rel}: matches a fresh render; every declared secret has a source.", file=sys.stderr)
        return 0
    try:
        return _host_command(ns, config, env_name, command, gen_dir)
    except HostError as exc:
        print(f"dk {env_name} {command}: {exc}", file=sys.stderr)
        return 1


def _host_command(ns, config: ProjectConfig, env_name: str, command: str, gen_dir) -> int:
    from catalpa_tooling.compose_render import host as h

    info = yaml.safe_load((config.deploy_envs_dir / env_name / "info.yaml").read_text(encoding="utf-8")) or {}
    c = h.load_committed(gen_dir)
    target = h.host_from_docker_host(info.get("docker_host"), getattr(ns, "host", None))
    dry_run = bool(getattr(ns, "dry_run", False))
    if not dry_run:
        from catalpa_tooling.ssh_known_hosts import ensure_known_host

        if ensure_known_host(target.address, port=target.port, recovery_env_name=env_name) != 0:
            return 1
    if command == "secrets push":
        from catalpa_tooling.project_credentials import credentials_for_env

        return h.push_secret_files(
            target, c, credentials_for_env(config, env_name),
            dry_run=dry_run, restart=bool(getattr(ns, "restart", False)),
            env=info.get("env") if isinstance(info.get("env"), dict) else None,
        )
    state = h.read_host(target, c)
    plan = h.make_plan(c, state)
    gid_note = h.docker_gid_note(c, state)
    if gid_note:
        print(gid_note, file=sys.stderr)  # advisory: never changes the exit code
    lines = h.describe_plan(plan, show_diff=not getattr(ns, "names_only", False))
    in_sync = plan.files_in_sync and plan.secrets_in_sync and not plan.dir_problems
    if command == "diff":
        for line in lines:
            print(line)
        sys.stdout.flush()
        if in_sync:
            print(f"{target.address}: matches the render.", file=sys.stderr)
        return 0 if in_sync else 1
    if plan.files_in_sync:
        for line in lines:
            print(line)
        sys.stdout.flush()
        print(f"{target.address}: files match the render; nothing to apply.", file=sys.stderr)
        if not plan.secrets_in_sync:
            print(f"Secret files are missing: `dk {env_name} secrets push`.", file=sys.stderr)
        return 0 if in_sync else 1
    blocked = h.restarts_blocked_by_secrets(c, plan, h.restarts_for(c, plan))
    if blocked and not getattr(ns, "no_restart", False) and not dry_run:
        print(
            f"dk {env_name} apply: it would restart a service whose secret file is missing or wrong on the "
            f"host, which would stop it:",
            file=sys.stderr,
        )
        for line in blocked:
            print(f"  {line}", file=sys.stderr)
        print(f"Run `dk {env_name} secrets push` first, then apply again (or --no-restart).", file=sys.stderr)
        return 1
    rc = h.run_apply(
        c, target, plan, lines, env_name,
        dry_run=dry_run, yes=bool(getattr(ns, "yes", False)), no_restart=bool(getattr(ns, "no_restart", False)),
    )  # fmt: skip
    if rc == 0 and not dry_run and not plan.secrets_in_sync:
        print(f"Secret files are missing: `dk {env_name} secrets push`.", file=sys.stderr)
    return rc if rc != 0 or not plan.dir_problems else 1
