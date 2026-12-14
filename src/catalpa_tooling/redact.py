"""The one place that decides what is secret when dk prints something.

Anything that shows file contents (``--dry-run`` previews, ``diff``/``describe``) or an
argv (the ``$ cmd`` echo of :mod:`catalpa_tooling.run_cmd`) goes through here, so a new
command gets the same rules and a new secret-bearing key is added once.

* :func:`is_secret_key` says whether a variable or flag name holds a secret.
* :func:`redact_env_text` redacts ``KEY=value`` lines.
* :func:`redact_argv` / :func:`format_command_for_display` redact an argv for display.

Display only: never use the redacted text to build something that is run or written.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

REDACTED = "<redacted>"

_SECRET_PARTS = (
    "PASSWORD",
    "SECRET",
    "TOKEN",
    "PRIVATE",
    "ACCESS_KEY",
    "PSK",
)
# Names that point at a secret or describe it, but are not one: a file path, or the PSK identity
# (which is sent in the clear).
_NOT_SECRET_SUFFIXES = ("FILE", "_PATH", "IDENTITY", "STDIN")
# ``--secret NAME`` (podman) names a stored secret; it is not the secret.
_REFERENCE_FLAGS = ("--secret",)

_ASSIGNMENT_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
# ``sh -c SCRIPT`` / ``bash -lc SCRIPT``: the next argument is a script, not a ``KEY=value``.
_SHELL_C_FLAG = re.compile(r"^-[A-Za-z]*c$")


def is_secret_key(key: str) -> bool:
    """True when ``key`` (a variable such as ``ZBX_TLSPSK``, or a flag such as ``--password``) holds a secret."""
    u = key.strip().lstrip("-").replace("-", "_").upper()
    if u.startswith("EXPORT "):
        u = u[len("EXPORT ") :].strip()
    if u.startswith("NO_") or u.endswith(_NOT_SECRET_SUFFIXES):  # ``--no-password`` and friends
        return False
    return any(part in u for part in _SECRET_PARTS)


def redact_env_text(content: str) -> str:
    """Redact the value of every secret ``KEY=value`` line; other lines are kept exactly."""
    out: list[str] = []
    for line in content.splitlines():
        key, eq, _value = line.partition("=")
        if eq and not line.lstrip().startswith("#") and is_secret_key(key):
            out.append(f"{key.strip()}={REDACTED}")
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if content.endswith("\n") else "")


def redact_argv(argv: Sequence[str]) -> list[str]:
    """``argv`` with secret values hidden: ``KEY=value`` and ``--flag=value`` for a secret name, and
    the value after a bare ``--password``-style flag. ``-e NAME`` (value taken from the environment)
    has no value to hide and is kept. The script given to ``sh -c`` is kept whole: dk's scripts read
    secrets from files and never hold them as literals (a script that starts ``PGPASSWORD=; if ...``
    is not an assignment)."""
    out: list[str] = []
    hide_next = False
    previous = ""
    for arg in argv:
        was_previous, previous = previous, arg
        if _SHELL_C_FLAG.match(was_previous):
            hide_next = False
            out.append(arg)
            continue
        if hide_next:
            hide_next = False
            out.append(REDACTED)
            continue
        key, eq, _value = arg.partition("=")
        if eq and (_ASSIGNMENT_KEY.match(key) or key.startswith("-")) and is_secret_key(key):
            out.append(f"{key}={REDACTED}")
        elif not eq and arg.startswith("-") and arg not in _REFERENCE_FLAGS and is_secret_key(arg):
            out.append(arg)
            hide_next = True
        else:
            out.append(arg)
    return out


def format_command_for_display(argv: Sequence[str]) -> str:
    """Shell-quoted, secret-redacted ``argv`` for echoing to a terminal or log."""
    return shlex.join(redact_argv(argv))
