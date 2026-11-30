"""``dk <env> render|check|diff|apply`` for a compose env with ``render: true``."""

from __future__ import annotations

import argparse
import sys

from catalpa_tooling.compose_render.render import generated_dir, render_compose_env
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.render import RenderError, compare_render, write_render

SLICE_NOTE = (
    "reading and installing a compose host's files isn't built yet (docs/M7_COMPOSE_RENDER.md, "
    "slices 2-4); only `render` and `check` work so far"
)


def handle(ns: argparse.Namespace, config: ProjectConfig, env_name: str) -> int:
    command = ns.env_command
    if command in ("diff", "apply"):
        print(f"dk {env_name} {command}: {SLICE_NOTE}.", file=sys.stderr)
        return 2
    gen_dir = generated_dir(config, env_name)
    rel = gen_dir.relative_to(config.repo_root)
    try:
        render = render_compose_env(config, env_name)
    except RenderError as exc:
        print(f"dk {env_name} {command}: {exc}", file=sys.stderr)
        return 1
    if command == "render":
        if getattr(ns, "dry_run", False):
            for line in compare_render(gen_dir, render.files) or ["(no changes)"]:
                print(line)
            return 0
        changed = write_render(gen_dir, render.files)
        for line in changed:
            print(line)
        print(f"{rel}: {len(render.files)} files, {len(changed)} changed. Commit them.", file=sys.stderr)
        return 0
    diffs = compare_render(gen_dir, render.files)
    if diffs:
        print(f"{rel} differs from a fresh render (run `dk {env_name} render` and commit):", file=sys.stderr)
        for line in diffs:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"{rel}: matches a fresh render.", file=sys.stderr)
    return 0
