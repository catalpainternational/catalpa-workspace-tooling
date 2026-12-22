"""A copy of an app that ships its own units, in its own account on a shared server.

The app brings its units and the script that installs them (``install-units``); dk runs that
inside the env's account, so two copies of one app run side by side under two Linux users.
info.yaml:

.. code-block:: yaml

    runtime: quadlet
    host: docker/hosts/shared-1          # host.yaml (from the project root) gives this env one account (role env)
    docker_host: ssh://pstaging@shared-1.example.org
    app_copy:
      units: infra/quadlets              # the app's folder with bin/install-units
      ref: origin/develop                # the commit dk sends (git archive): the server needs no git key
      set: partisipa                     # <set>@<copy>.target, secrets <set>-<copy>-<role>
      copy: staging
      flags: [staging, restore-from-production]
      port: 80                           # what the copy's pod serves; published on the account's port 0
      health: /healthz
      may_fail: [post-migration-tasks]   # units (<set>-<name>@<copy>) whose failure is reported, not fatal

credentials.yaml gives the secrets under ``app_copy:`` (role: value), e.g. ``dotenv``,
``postgres-password``. ``dk <env> deploy`` then, as the account and nothing else:

1. sends the commit's tree to ``~/.local/share/<set>/copies/<copy>/src`` and records the commit
   (where the app's image build reads them);
2. creates the secrets, values over SSH stdin only;
3. writes the flag files the app's units check (``~/.config/<set>/copies/<copy>/``);
4. runs ``install-units --no-edge``;
5. writes two files of dk's: ``edge-net.network`` (the network the app's pods name; on a shared
   server it is the account's own) and a drop-in on the ``<set>@.pod`` template publishing the
   pod's port on the account's loopback port 0, where the shared edge sends the env's names;
6. makes ``<set>@<copy>.target`` wanted at boot and starts it, or restarts a copy already
   running, so it comes back on the commit just sent rather than the build it was running. Then it waits for the health page on that port. A unit listed in
   ``may_fail`` that fails is named, but doesn't fail the deploy.
"""

from __future__ import annotations

import base64
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from catalpa_tooling.fcos.host import PUSH_SECRETS_SCRIPT, Host, HostError

_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_FLAG = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_ROLE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")


class AppCopyError(ValueError):
    pass


@dataclass(frozen=True)
class AppCopy:
    units: str
    ref: str
    set: str
    copy: str
    flags: tuple[str, ...] = ()
    port: int = 80
    health: str = "/healthz"
    may_fail: tuple[str, ...] = ()

    @property
    def target(self) -> str:
        return f"{self.set}@{self.copy}.target"

    @property
    def data_dir(self) -> str:
        return f"$HOME/.local/share/{self.set}/copies/{self.copy}"

    @property
    def flags_dir(self) -> str:
        return f"$HOME/.config/{self.set}/copies/{self.copy}"

    def secret_name(self, role: str) -> str:
        return f"{self.set}-{self.copy}-{role}"


def parse_app_copy(info: dict) -> AppCopy:
    raw = info.get("app_copy")
    if not isinstance(raw, dict):
        raise AppCopyError("info.yaml app_copy: must be a mapping")
    known = {"units", "ref", "set", "copy", "flags", "port", "health", "may_fail"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise AppCopyError(f"app_copy: unknown keys {', '.join(unknown)}")
    for key in ("units", "ref", "set", "copy"):
        if not raw.get(key):
            raise AppCopyError(f"app_copy: {key} is required")
    units = str(raw["units"])
    if units.startswith("/") or ".." in Path(units).parts:
        raise AppCopyError("app_copy: units is a folder inside the project")
    for key in ("set", "copy"):
        if not _NAME.fullmatch(str(raw[key])):
            raise AppCopyError(f"app_copy: {key} must be lower-case letters, digits and -")
    flags = raw.get("flags") or []
    if not isinstance(flags, list) or not all(isinstance(f, str) and _FLAG.fullmatch(f) for f in flags):
        raise AppCopyError("app_copy: flags must be a list of flag names")
    port = raw.get("port", 80)
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise AppCopyError("app_copy: port must be a port number")
    health = str(raw.get("health") or "/healthz")
    if not health.startswith("/") or not re.fullmatch(r"[A-Za-z0-9/_.-]+", health):
        raise AppCopyError("app_copy: health must be a path such as /healthz")
    may_fail = raw.get("may_fail") or []
    if not isinstance(may_fail, list) or not all(isinstance(f, str) and _FLAG.fullmatch(f) for f in may_fail):
        raise AppCopyError("app_copy: may_fail must be a list of unit names (the part between <set>- and @)")
    return AppCopy(
        units, str(raw["ref"]), str(raw["set"]), str(raw["copy"]), tuple(flags), port, health, tuple(may_fail)
    )


def secret_values(app: AppCopy, creds: dict) -> list[tuple[str, str]]:
    given = creds.get("app_copy")
    if not isinstance(given, dict) or not given:
        raise AppCopyError("credentials.yaml has no app_copy: section (role: value)")
    out = []
    for role, value in given.items():
        if not _ROLE.fullmatch(str(role)) or value in (None, ""):
            raise AppCopyError(f"credentials.yaml app_copy.{role}: a role name with a value")
        out.append((app.secret_name(str(role)), str(value)))
    return out


# --- what runs on the server ------------------------------------------------------------------


def receive_tree_command(app: AppCopy, commit: str) -> str:
    """Unpack the tar on stdin as the copy's source, replacing the old one only once it's whole."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise AppCopyError(f"not a commit: {commit!r}")
    d = app.data_dir
    return (
        f"set -e; mkdir -p {d}; rm -rf {d}/src.new; mkdir {d}/src.new; tar -x -C {d}/src.new; "
        f"rm -rf {d}/src; mv {d}/src.new {d}/src; echo {commit} > {d}/commit"
    )


def flags_command(app: AppCopy) -> str:
    """Touch the copy's flags, but never remove a file there. The app keeps
    its own state beside them (Partisipa's ``db-restored``): removing it made the next start
    restore over a live database."""
    d = app.flags_dir
    cmd = f"set -e; mkdir -p {d}"
    if app.flags:
        cmd += f"; cd {d} && touch {' '.join(app.flags)}"
    return cmd


def install_command(app: AppCopy) -> str:
    return f"{app.data_dir}/src/{app.units}/bin/install-units --no-edge"


def dk_files(app: AppCopy, account_port: int) -> dict[str, str]:
    """dk's own quadlet files in the account (beside the app's folder, which install-units sweeps)."""
    return {
        "edge-net.network": (
            "# dk (app_copy): the network the app's pods name. On a shared server it is this\n"
            "# account's own; the shared edge reaches the copy on the account's loopback port.\n"
            "[Network]\nNetworkName=edge-net\n"
        ),
        # On the template: Quadlet generates only the template's service, so an instance's
        # drop-in folder is never read (and makes a stray unit of its own; measured, Podman
        # 6.2.0). One copy per account, so the template's drop-in is that copy's.
        f"{app.set}@.pod.d/50-dk-port.conf": (
            "# dk (app_copy): where the shared edge sends this env's names.\n"
            f"[Pod]\nPublishPort=127.0.0.1:{account_port}:{app.port}\n"
        ),
    }


def write_files_command(files: dict[str, str]) -> str:
    base = "$HOME/.config/containers/systemd"
    parts = ["set -e"]
    for rel, text in sorted(files.items()):
        path = f"{base}/{rel}"
        parts.append(f"mkdir -p \"$(dirname {path})\"")
        parts.append(f"printf %s {shlex.quote(text)} > {path}")
    return "; ".join(parts)


def start_command(app: AppCopy) -> str:
    """Start the copy, or restart one already running: a target's restart reaches every unit
    that is ``PartOf=`` it, so the one-shots (image build, migrate) run again on the tree just
    sent. A ``stop`` then ``start`` does not do this: it stops only some of the units. It waits for the target's job, so a build is waited for."""
    t = app.target
    return (
        "set -e; systemctl --user daemon-reload; "
        f"systemctl --user add-wants default.target {t}; systemctl --user reset-failed; "
        f"if systemctl --user is-active --quiet {t}; then systemctl --user restart {t}; "
        f"else systemctl --user start {t}; fi"
    )


def fatal_failures(app: AppCopy, failed: list[str]) -> list[str]:
    allowed = {f"{app.set}-{name}@{app.copy}.service" for name in app.may_fail}
    return [u for u in failed if u not in allowed]


def health_command(app: AppCopy, account_port: int, name: str) -> str:
    return (
        "curl -s -o /dev/null -w '%{http_code}' --max-time 20 "
        f"-H {shlex.quote('Host: ' + name)} http://127.0.0.1:{account_port}{app.health} || true"
    )


def failed_command(app: AppCopy) -> str:
    return (
        f"systemctl --user list-units --failed --plain --no-legend '{app.set}*@{app.copy}*' "
        "| awk '{print $1}'"
    )


# --- the deploy ---------------------------------------------------------------------------------


def resolve_commit(repo_root: Path, ref: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if r.returncode != 0:
        raise AppCopyError(f"app_copy.ref {ref!r} is not a commit here: {r.stderr.strip()}")
    return r.stdout.strip()


def archive(repo_root: Path, commit: str) -> bytes:
    r = subprocess.run(["git", "-C", str(repo_root), "archive", "--format=tar", commit], capture_output=True, check=False)
    if r.returncode != 0:
        raise AppCopyError(f"git archive {commit}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def push_secrets(host: Host, login: str, values: list[tuple[str, str]]) -> None:
    stdin = "".join(f"{n} {base64.b64encode(v.encode()).decode()}\n" for n, v in values).encode()
    r = host.ssh(login, "sh -c " + shlex.quote(PUSH_SECRETS_SCRIPT), input=stdin)
    done = {line[len("pushed "):] for line in r.stdout.decode().splitlines() if line.startswith("pushed ")}
    missing = [n for n, _v in values if n not in done]
    for n, _v in values:
        print(f"  secret {n}: {'pushed' if n in done else 'NOT pushed'}", file=sys.stderr)
    if missing:
        raise HostError(f"secrets not pushed: {', '.join(missing)}")


def deploy(
    host: Host,
    login: str,
    app: AppCopy,
    *,
    account_port: int,
    name: str,
    tree: bytes,
    commit: str,
    secrets: list[tuple[str, str]],
    wait_s: int = 3600,
    poll_s: int = 20,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    say = lambda m: print(f"{login}: {m}", file=sys.stderr)  # noqa: E731
    say(f"sending {commit[:12]} to {app.data_dir}/src")
    host.ssh(login, receive_tree_command(app, commit), input=tree)
    say("secrets")
    push_secrets(host, login, secrets)
    say(f"flags: {', '.join(app.flags) or 'none'}")
    host.ssh(login, flags_command(app))
    say("install-units --no-edge")
    host.ssh(login, install_command(app))
    say(f"publishing the copy on 127.0.0.1:{account_port}")
    host.ssh(login, write_files_command(dk_files(app, account_port)))
    say(f"(re)starting {app.target} (a first start builds images and restores the database)")
    host.ssh(login, start_command(app))
    waited = 0
    while True:
        code = host.ssh(login, health_command(app, account_port, name), check=False).stdout.decode().strip()
        failed_all = host.ssh(login, failed_command(app), check=False).stdout.decode().split()
        failed = fatal_failures(app, failed_all)
        if code == "200":
            say(f"{app.health} answers 200 after {waited}s")
            for u in failed_all:
                say(f"note: {u} failed (may_fail); journalctl --user -u {u} as {login}")
            return 0
        if failed:
            say(f"failed units: {', '.join(failed)} (journalctl --user -u <unit> as {login})")
            return 1
        if waited >= wait_s:
            say(f"{app.health} still answers {code or 'nothing'} after {waited}s; giving up waiting")
            return 1
        sleep(poll_s)
        waited += poll_s
