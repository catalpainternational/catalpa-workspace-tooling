"""Reuse one SSH connection per host and login for dk's many ``ssh`` calls.

A rendered host's commands (``host provision``, ``restore``, a bare ``dk <env>``) run a dozen or
more short ``ssh`` calls, each paying the TCP and key exchange again: about 3.4 s each from Dili
to sgp1, 0.7 s over a reused connection. OpenSSH's connection sharing keeps one open:
``ControlMaster=auto`` starts it on the first call, the others go through its socket, and
``ControlPersist`` keeps it for a minute after the last, so the next dk command reuses it too.

The sockets are in ``~/.ssh/dk-control/`` (0700; ``%C`` names one per user, host and port).
``DK_SSH_REUSE=0`` turns it off.

Docker's own ``ssh://`` connections share it too, through a small ``ssh`` put first on ``PATH``
(:func:`share_docker_ssh_connections`).
"""

from __future__ import annotations

import os
import shlex
import shutil
from pathlib import Path

ENV = "DK_SSH_REUSE"
PERSIST_SECONDS = 60
SOCKET_PATH_MAX = 104


def control_dir() -> Path | None:
    """The sockets' directory, made 0700; None when reuse is off or it can't be made."""
    if os.environ.get(ENV, "").strip().lower() in ("0", "false", "no", "off") or os.name == "nt":
        return None
    path = Path.home() / ".ssh" / "dk-control"
    # ssh refuses a ControlPath too long for a Unix socket and exits 255 instead of connecting.
    # The socket is <dir>/<40-character %C>, plus a 17-character suffix while it is being made;
    # 104 bytes is the smallest limit (macOS; Linux allows 108).
    if len(os.fsencode(path)) + 1 + 40 + 17 >= SOCKET_PATH_MAX:
        return None
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.chmod(0o700)
    except OSError:
        return None
    return path


def reuse_options() -> list[str]:
    """``ssh`` options that share one connection per user, host and port (none when off)."""
    d = control_dir()
    if d is None:
        return []
    return [
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={d}/%C",
        "-o", f"ControlPersist={PERSIST_SECONDS}",
    ]  # fmt: skip


SHIM_DIR_NAME = "bin"


def _shim_text(real_ssh: str, options: list[str]) -> str:
    return (
        "#!/bin/sh\n"
        "# Written by catalpa-tooling (dk). Docker's ssh:// helper runs `ssh` from PATH once per\n"
        "# connection; this shares one connection per host instead (vk-2628).\n"
        f"exec {shlex.join([real_ssh, *options])} \"$@\"\n"
    )


def share_docker_ssh_connections(docker_host: str) -> bool:
    """Make ``DOCKER_HOST=ssh://…`` use one shared SSH connection for this process and its children.

    Docker and compose run ``ssh … docker system dial-stdio`` for every API connection, and a
    deploy opens dozens at once. Stock sshd drops connections past ``MaxStartups`` (10:30:100),
    which cut a ``dk wipe`` on Ubuntu (vk-2628). Docker takes no SSH options, but finds ``ssh`` on
    ``PATH``, so a small ``ssh`` in ``~/.ssh/dk-control/bin`` adds :func:`reuse_options` and is put
    first on this process's ``PATH``. ``os.environ`` rather than the compose ``env_add``, because
    ``env_add`` is also written into rendered host files.

    Returns True when the shim is in place. Off with ``DK_SSH_REUSE=0``, on Windows, for a
    non-SSH ``docker_host``, or when no ``ssh`` is installed.
    """
    if not str(docker_host or "").strip().startswith("ssh://"):
        return False
    d = control_dir()
    if d is None:
        return False
    shim_dir = d / SHIM_DIR_NAME
    shim = shim_dir / "ssh"
    # Compared resolved, because the same directory can be on PATH under another spelling
    # (Silverblue's /home -> /var/home, a symlinked HOME): a shim that found itself as "the
    # real ssh" would exec itself forever.
    shim_dir_real = os.path.realpath(shim_dir)
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    rest = [p for p in path_entries if p and os.path.realpath(p) != shim_dir_real]
    found = shutil.which("ssh", path=os.pathsep.join(rest))
    if not found:
        return False
    real_ssh = os.path.realpath(found)  # absolute, so docker's cwd can't change what runs
    if real_ssh == os.path.realpath(shim):
        return False
    text = _shim_text(real_ssh, reuse_options())
    try:
        shim_dir.mkdir(mode=0o700, exist_ok=True)
        if not shim.is_file() or shim.read_text(encoding="utf-8") != text:
            tmp = shim_dir / f".ssh.{os.getpid()}"
            tmp.write_text(text, encoding="utf-8")
            tmp.chmod(0o700)
            tmp.replace(shim)
    except OSError:
        return False
    os.environ["PATH"] = os.pathsep.join([str(shim_dir), *rest])
    return True
