"""Refuse ``dk <env> up`` when a compose secret's source variable is not defined (#149).

Compose's ``secrets: x: {environment: NAME}`` makes ``docker compose up`` exit 1 when ``NAME`` is
unset, but only after it has created the container (created, not started). ``docker compose config``
does not refuse, so nothing earlier notices. Checking before ``up`` leaves nothing half-made, and
guards every compose env, rendered or not, which is the path prod takes (docs/COMPOSE_SECRETS.md).
"""

from __future__ import annotations

import os
import subprocess
import sys

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.render import RenderError, declared_secret_problems


def compose_secret_preflight(config: ProjectConfig, compose_file: str, env_add: dict[str, str]) -> int:
    """0 to go ahead, 1 after printing what is undefined.

    Resolves the compose file as ``up`` will run it: dk's real env (decrypted credentials, the
    slice-1 pgBackRest sources already defined) over the operator's own environment, which compose
    also reads. Nothing is printed and nothing fails when no secret is declared or when compose
    won't resolve (the commands that follow report that themselves).
    """
    if not compose_file:
        return 0
    run_env = {**os.environ, **env_add}
    try:
        problems = declared_secret_problems(config, compose_file, run_env, exempt=())
    except (RenderError, subprocess.SubprocessError, ValueError, OSError):
        return 0
    if not problems:
        return 0
    print("compose secrets whose source variable is not defined:", file=sys.stderr)
    for p in problems:
        print(f"  - {p}", file=sys.stderr)
    print("Nothing was started.", file=sys.stderr)
    return 1
