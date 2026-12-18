"""Optional compose secrets (#149 slice 9).

A project's base compose file marks a secret optional with a compose extension key on the secret::

    secrets:
      smtp_pass:
        environment: SMTP_PASS
        x-dk-optional: true

An env with no credential for ``SMTP_PASS`` then runs without the secret: dk defines the source
variable empty wherever it runs compose (so ``up`` doesn't refuse), a quadlet host mounts nothing for
it, and the checks don't ask for it. A secret without the marker is refused as before when its source
is undefined. The knowledge sits next to the declaration, in the file that already says where the
secret comes from. Docs: docs/COMPOSE_SECRETS.md, "Optional secrets".
"""

from __future__ import annotations

import os
import re
from typing import Any

OPTIONAL_KEY = "x-dk-optional"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def secret_is_optional(spec: Any) -> bool:
    """True for a compose secret marked ``x-dk-optional: true`` (the boolean, nothing looser)."""
    return isinstance(spec, dict) and spec.get(OPTIONAL_KEY) is True


def optional_secret_sources(compose_config: dict) -> list[str]:
    """The source variables of the secrets marked optional (``environment: NAME`` ones only)."""
    out = []
    for spec in (compose_config.get("secrets") or {}).values():
        source = spec.get("environment") if secret_is_optional(spec) else None
        if isinstance(source, str) and _NAME.fullmatch(source):
            out.append(source)
    return sorted(set(out))


def apply_optional_secret_sources(config, compose_file: str, env_add: dict[str, str]) -> list[str]:
    """Define each optional secret's source variable empty in ``env_add`` when nothing defines it
    (not dk's env, not the operator's shell, which compose reads too). Returns the ones it defined.

    Compose then mounts an empty secret file instead of refusing to start; the app reads empty as
    "off", as it does for the pgBackRest sources (``pgbackrest_env``).
    """
    if not compose_file:
        return []
    from catalpa_tooling.pgbackrest_env import _declared_compose_config

    defined = []
    for source in optional_secret_sources(_declared_compose_config(config, compose_file, env_add, quiet=True)):
        if source not in env_add and source not in os.environ:
            env_add[source] = ""
            defined.append(source)
    return defined
