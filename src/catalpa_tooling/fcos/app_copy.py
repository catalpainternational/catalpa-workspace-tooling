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
      health: /healthz                   # default: what app.toml says
      may_fail: [post-migration-tasks]   # units (<set>-<name>@<copy>) whose failure is reported, not fatal
      follow_images:                     # the copy moves itself to new images under these tags
        backend: ghcr.io/example/app/backend:staging
        frontend: ghcr.io/example/app/frontend:staging

credentials.yaml gives the secrets under ``app_copy:`` (role: value), e.g. ``dotenv``,
``postgres-password``. ``dk <env> deploy`` first checks, on this machine, what the app declares in
its ``app.toml`` at that commit (``check_declaration``) and, on the server, Podman's version. Then:

1. as root, only when they differ, it writes two files of dk's into the account's quadlet folder,
   ``/etc/containers/systemd/users/<uid>/``, which the account can read but not change:
   ``edge-net.network`` (the network the app's pods name; on a shared server it is the account's
   own) and a drop-in on the ``<set>@.pod`` template publishing the pod's port on the account's
   loopback port 0, where the shared edge sends the env's names. So a first deploy needs core's
   login, and a later one only the account's;
2. as the account from here on, it sends the commit's tree to
   ``~/.local/share/<set>/copies/<copy>/src`` and records the commit (where the app's image build
   reads them);
3. writes the flag files the app's units check (``~/.config/<set>/copies/<copy>/``);
4. runs ``install-units --no-edge``;
5. creates the secrets, values over SSH stdin only;
6. makes ``<set>@<copy>.target`` wanted at boot and starts it, or restarts a copy already
   running, so it comes back on the commit just sent rather than the build it was running. Then
   it waits for the health page on that port. A failed unit fails the deploy even when the page
   answers, unless ``may_fail`` lists it: then it is only named.

``follow_images`` is for an app whose own units watch a tag (Partisipa's ``follow-images``, run by
a timer): dk writes the list to the file they read, and keeps a registry login on the server for
them, ``registry_user`` and ``registry_token`` in credentials.yaml. Give it a token that can only
read packages: it stays there. A deploy of ``ref`` holds until the tag next moves; on a copy that
has never followed, that is within minutes of its first start.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import re
import shlex
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from catalpa_tooling.fcos.host import PUSH_SECRETS_SCRIPT, Host, HostError

_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_FLAG = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_ROLE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_TAGGED_IMAGE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+(:[0-9]+)?(/[a-z0-9._-]+)+:[A-Za-z0-9._-]+")
_HEALTH = re.compile(r"/[A-Za-z0-9/_.-]*")
#: Older Podman breaks on template quadlets (``podman quadlet list`` and ``rm`` fail for the account).
MIN_PODMAN = (6, 1)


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
    #: Empty: app.toml's, or /healthz when it names none.
    health: str = ""
    may_fail: tuple[str, ...] = ()
    #: (role, image:tag), which the app's own units look for new images under.
    follow_images: tuple[tuple[str, str], ...] = ()

    @property
    def follow_registries(self) -> tuple[str, ...]:
        return tuple(sorted({image.split("/", 1)[0] for _role, image in self.follow_images}))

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
    known = {"units", "ref", "set", "copy", "flags", "port", "health", "may_fail", "follow_images"}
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
    health = str(raw.get("health") or "")
    if health and not _HEALTH.fullmatch(health):
        raise AppCopyError("app_copy: health must be a path such as /healthz")
    may_fail = raw.get("may_fail") or []
    if not isinstance(may_fail, list) or not all(isinstance(f, str) and _FLAG.fullmatch(f) for f in may_fail):
        raise AppCopyError("app_copy: may_fail must be a list of unit names (the part between <set>- and @)")
    follow = raw.get("follow_images") or {}
    if not isinstance(follow, dict):
        raise AppCopyError("app_copy: follow_images must be role: image")
    for role, image in follow.items():
        if not _ROLE.fullmatch(str(role)) or not _TAGGED_IMAGE.fullmatch(str(image)):
            raise AppCopyError(
                f"app_copy: follow_images.{role} must be a full image name with a tag, such as "
                f"ghcr.io/example/app:staging (got {image!r})"
            )
    return AppCopy(
        units, str(raw["ref"]), str(raw["set"]), str(raw["copy"]), tuple(flags), port, health,
        tuple(may_fail), tuple(sorted((str(r), str(i)) for r, i in follow.items())),
    )  # fmt: skip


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


# --- what the app declares ---------------------------------------------------------------------


def read_declaration(repo_root: Path, commit: str, app: AppCopy) -> dict:
    """The app's ``<units>/app.toml`` at the commit, or {} when it has none."""
    r = subprocess.run(
        ["git", "-C", str(repo_root), "show", f"{commit}:{app.units}/app.toml"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if r.returncode != 0:
        return {}
    try:
        return tomllib.loads(r.stdout)
    except tomllib.TOMLDecodeError as exc:
        raise AppCopyError(f"{app.units}/app.toml at {commit[:12]}: {exc}") from None


def dotenv_value(text: str, key: str) -> str | None:
    """The last ``key=value`` in a dotenv, without its quotes."""
    found = None
    for line in text.splitlines():
        name, eq, value = line.strip().removeprefix("export ").partition("=")
        if eq and name.strip() == key:
            found = value.strip().strip("\"'")
    return found


def check_declaration(app: AppCopy, declared: dict, secrets: list[tuple[str, str]], name: str) -> AppCopy:
    """Refuse, before anything reaches the server, a copy app.toml says can't run: another unit
    set, a required secret missing, a secret no unit mounts, or settings that give the copy
    another address than the one the edge sends it. Returns the copy with its health page set."""
    where = f"{app.units}/app.toml"
    if declared:
        if declared.get("set") != app.set:
            raise AppCopyError(f"app_copy.set is {app.set!r}, but {where} declares {declared.get('set')!r}")
        given = dict(secrets)
        required = {app.secret_name(r) for r in declared.get("secrets") or []}
        optional = {app.secret_name(r) for r in declared.get("optional_secrets") or []}
        if missing := sorted(required - set(given)):
            raise AppCopyError(f"credentials.yaml app_copy: lacks {', '.join(missing)}, which {where} requires")
        if unknown := sorted(set(given) - required - optional):
            raise AppCopyError(f"credentials.yaml app_copy: gives {', '.join(unknown)}, which {where} doesn't declare")
        key = declared.get("address_key")
        dotenv = given.get(app.secret_name("dotenv"))
        if key and dotenv is not None:
            value = dotenv_value(dotenv, str(key))
            if value is None:
                raise AppCopyError(f"the app reads its address from {key}, which the copy's dotenv doesn't set")
            address = urlparse(value).hostname if "://" in value else value.split(":")[0]
            if address != name:
                raise AppCopyError(f"the dotenv's {key} is {value!r}, but host.yaml sends the copy {name!r}")
    return with_health(app, declared)


def with_health(app: AppCopy, declared: dict) -> AppCopy:
    health = app.health or str(declared.get("health") or "/healthz")
    if not _HEALTH.fullmatch(health):
        raise AppCopyError(f"{app.units}/app.toml: health must be a path such as /healthz")
    return replace(app, health=health)


def check_podman(host: Host, login: str) -> None:
    text = host.ssh(login, "podman version --format '{{.Client.Version}}'").stdout.decode().strip()
    m = re.match(r"(\d+)\.(\d+)", text)
    if not m or (int(m[1]), int(m[2])) < MIN_PODMAN:
        raise HostError(f"{host.address} runs Podman {text or '(unknown)'}; an app's template units need 6.1 or later")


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
    """Touch the copy's flags and say which images it follows. The images named there before
    (``<role>-image``, written by the app when it last moved to new ones) go: they are of another
    commit than the one being deployed, which the app's image build refuses. Nothing else is
    removed: the app keeps its own state beside the flags (Partisipa's ``db-restored``), and
    without it the next start would restore over a live database."""
    d = app.flags_dir
    cmd = f"set -e; mkdir -p {d}"
    if app.flags:
        cmd += f"; (cd {d} && touch {' '.join(app.flags)})"
    cmd += f"; rm -f {d}/*-image {d}/follow-images"
    if app.follow_images:
        lines = "".join(f"{role} {image}\n" for role, image in app.follow_images)
        cmd += f"; printf %s {shlex.quote(lines)} > {d}/follow-images"
    return cmd


def registry_login(host: Host, login: str, registry: str, user: str, token: str) -> None:
    """Log the account in for good, the token on stdin: the copy pulls without a deploy. Podman's
    own default file is in the runtime folder and is gone after a reboot."""
    auth = '"$HOME/.config/containers/auth.json"'
    r = host.ssh(
        login,
        f'mkdir -p "$HOME/.config/containers" && podman login --authfile {auth} --username '
        f"{shlex.quote(user)} --password-stdin {shlex.quote(registry)} >/dev/null",
        input=token.encode(), check=False,
    )  # fmt: skip
    if r.returncode != 0:
        err = (r.stderr or b"").decode(errors="replace").replace(token, "<token>").strip()
        raise HostError(f"podman login to {registry} failed (the token expired?): {err}")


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


def quadlet_dir(uid: int) -> str:
    """The account's quadlets that root owns; the account reads them."""
    return f"/etc/containers/systemd/users/{uid}"


def in_sync_command(files: dict[str, str], uid: int) -> str:
    """Run as the account: says ``same`` when root's folder already holds exactly ``files``."""
    sums = "".join(f"{hashlib.sha256(t.encode()).hexdigest()}  {rel}\n" for rel, t in sorted(files.items()))
    return (
        f"cd {quadlet_dir(uid)} && printf %s {shlex.quote(sums)} | sha256sum -c --status 2>/dev/null "
        "&& echo same || echo differs"
    )


def root_files_script(files: dict[str, str], uid: int) -> str:
    """Run as root: each file replaced whole, so Quadlet never reads half of one."""
    lines = ["set -eu", "umask 022", f"cd {quadlet_dir(uid)}"]
    for rel, text in sorted(files.items()):
        path = shlex.quote(rel)
        if "/" in rel:
            lines.append(f"mkdir -p {shlex.quote(rel.rsplit('/', 1)[0])}")
        lines.append(f"printf %s {shlex.quote(text)} > {path}.new")
        lines.append(f"mv {path}.new {path}")
    return "\n".join(lines) + "\n"


def drop_account_files_command(files: dict[str, str]) -> str:
    """Remove dk's own files from the account's folder, where an earlier dk wrote them: Quadlet
    reads that folder first, so a stale one there would win over root's."""
    paths = " ".join(f'"$HOME/.config/containers/systemd/{rel}"' for rel in sorted(files))
    return f'for f in {paths}; do if grep -qs "^# dk (app_copy)" "$f"; then rm -f "$f"; fi; done'


def push_root_files(host: Host, login: str, files: dict[str, str], uid: int) -> bool:
    """Write dk's files as root if they differ; True when it wrote them."""
    if host.ssh(login, in_sync_command(files, uid)).stdout.decode().strip() == "same":
        return False
    try:
        host.root_script(root_files_script(files, uid))
    except HostError as exc:
        raise HostError(
            f"{exc}\n(dk's files in {quadlet_dir(uid)} are root's, so a first deploy, or one that "
            "changes the port, needs a login as core; after that the account's own is enough)"
        ) from None
    return True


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
    if app.follow_images:  # looks again in minutes, and the copy runs without it
        allowed.add(f"{app.set}-follow@{app.copy}.service")
    return [u for u in failed if u not in allowed]


def health_command(app: AppCopy, account_port: int, name: str) -> str:
    return (
        "curl -s -o /dev/null -w '%{http_code}' --max-time 20 "
        f"-H {shlex.quote('Host: ' + name)} http://127.0.0.1:{account_port}{app.health} || true"
    )


def failed_command(app: AppCopy) -> str:
    return (
        f"systemctl --user list-units --failed --plain --no-legend '{app.set}*@{app.copy}.*' "
        "| awk '{print $1}'"
    )


def refresh_command(app: AppCopy) -> str:
    """The app's own ``bin/refresh-data <copy>``, from the tree last sent: it stops the copy and
    decides what is replaced and what is kept."""
    script = f"{app.data_dir}/src/{app.units}/bin/refresh-data"
    return (
        f'[ -x "{script}" ] || {{ echo "this copy\'s app has no bin/refresh-data" >&2; exit 2; }}; '
        f'"{script}" {app.copy}'
    )


def ps_command(app: AppCopy) -> str:
    fmt = shlex.quote("table {{.Names}}\t{{.Status}}\t{{.Image}}")
    return (
        f'echo "commit $(cat {app.data_dir}/commit 2>/dev/null || echo unknown)"; echo; '
        f"systemctl --user --no-pager --legend=false list-units --all '{app.set}*@{app.copy}.*'; echo; "
        f"podman ps -a --filter name='^{app.set}-{app.copy}(-|$)' --format {fmt}"
    )


def logs_command(app: AppCopy, argv: list[str], *, prog: str) -> tuple[str, bool]:
    """(the journalctl command, whether it follows). A name is the part between ``<set>-`` and
    ``@``: ``backend``; none is every unit of the copy."""
    p = argparse.ArgumentParser(prog=prog, add_help=False)
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", "--tail", default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)
    p.add_argument("names", nargs="*")
    ns = p.parse_args(argv)
    for n in ns.names:
        if not _FLAG.fullmatch(n):
            raise AppCopyError(f"logs: {n!r} isn't a unit name such as backend")
    cmd = ["journalctl", "--user", "--no-pager"]
    for unit in [f"{app.set}-{n}@{app.copy}.service" for n in ns.names] or [f"{app.set}*@{app.copy}.*"]:
        cmd += ["-u", unit]
    if ns.tail not in (None, "all"):
        cmd += ["-n", str(ns.tail)]
    if ns.since:
        cmd += ["--since", ns.since]
    if ns.until:
        cmd += ["--until", ns.until]
    if ns.follow:
        cmd.append("-f")
    return shlex.join(cmd), ns.follow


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
    account_uid: int,
    account_port: int,
    name: str,
    tree: bytes,
    commit: str,
    secrets: list[tuple[str, str]],
    registries: dict[str, tuple[str, str]] | None = None,
    wait_s: int = 3600,
    poll_s: int = 20,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    say = lambda m: print(f"{login}: {m}", file=sys.stderr)  # noqa: E731
    check_podman(host, login)
    for registry, (user, token) in (registries or {}).items():
        say(f"logging in to {registry} as {user}, for the images the copy follows")
        registry_login(host, login, registry, user, token)
    files = dk_files(app, account_port)
    wrote = push_root_files(host, login, files, account_uid)
    host.ssh(login, drop_account_files_command(files))
    say(f"published on 127.0.0.1:{account_port}" + ("" if wrote else " (already)"))
    say(f"sending {commit[:12]} to {app.data_dir}/src")
    host.ssh(login, receive_tree_command(app, commit), input=tree)
    say(f"flags: {', '.join(app.flags) or 'none'}")
    host.ssh(login, flags_command(app))
    say("install-units --no-edge")
    host.ssh(login, install_command(app))
    say("secrets")
    push_secrets(host, login, secrets)
    return start_and_wait(
        host, login, app, account_port=account_port, name=name, wait_s=wait_s, poll_s=poll_s, sleep=sleep
    )


def refresh_data(
    host: Host, login: str, app: AppCopy, *, account_port: int, name: str, **wait: Any
) -> int:
    """Replace the copy's data with a fresh copy of its source, then start it and wait for its
    health page, as a deploy ends. Code, units and secrets stay as they are."""
    text = host.ssh(login, f"cat {app.data_dir}/src/{app.units}/app.toml 2>/dev/null || true").stdout.decode()
    try:
        app = with_health(app, tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:
        raise AppCopyError(f"{app.units}/app.toml on {host.address}: {exc}") from None
    print(f"{login}: refreshing the data of {app.target} (the copy is stopped meanwhile)", file=sys.stderr)
    done = host.stream(login, refresh_command(app))
    if done != 0:
        raise HostError(f"refresh-data failed ({done}); the copy may be stopped: `dk <env> ps` shows its state")
    return start_and_wait(host, login, app, account_port=account_port, name=name, **wait)


def start_and_wait(
    host: Host,
    login: str,
    app: AppCopy,
    *,
    account_port: int,
    name: str,
    wait_s: int = 3600,
    poll_s: int = 20,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    say = lambda m: print(f"{login}: {m}", file=sys.stderr)  # noqa: E731
    say(f"(re)starting {app.target} (a first start builds images and restores the database)")
    started = host.ssh(login, start_command(app), check=not app.follow_images)
    if started.returncode != 0:
        # The copy may have moved itself to its tag's images during a long first start: that
        # restarts the target, which cancels the start waited for here.
        err = (started.stderr or b"").decode(errors="replace").strip()
        say(f"the start didn't finish ({err or started.returncode}); the copy follows a tag, so waiting for its page")
    waited = 0
    while True:
        code = host.ssh(login, health_command(app, account_port, name), check=False).stdout.decode().strip()
        failed_all = host.ssh(login, failed_command(app), check=False).stdout.decode().split()
        failed = fatal_failures(app, failed_all)
        if failed:
            say(f"failed units: {', '.join(failed)} ({app.health} answers {code or 'nothing'}); see `logs`")
            return 1
        if code == "200":
            say(f"{app.health} answers 200 after {waited}s")
            for u in failed_all:
                say(f"note: {u} failed (not fatal); see `logs`")
            return 0
        if waited >= wait_s:
            say(f"{app.health} still answers {code or 'nothing'} after {waited}s; giving up waiting")
            return 1
        sleep(poll_s)
        waited += poll_s
