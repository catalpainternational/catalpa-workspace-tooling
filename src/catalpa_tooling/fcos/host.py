"""Put a committed render on its FCOS host: ``dk <env> diff|apply``, ``secrets push``, ``host provision``.

Everything comes from the committed ``generated/fcos/`` (``manifest.json`` and the files its
install map names), and only after ``dk <env> check`` passes, so a host only ever runs what was
reviewed. Two logins, as on the host itself:

- ``core`` (passwordless sudo) reads and installs the files, root-owned or the account's, and
  manages the system units (the Zabbix agent and its secrets). One ``sudo sh`` per command,
  with the script on stdin.
- the account (``deploy``) owns the rootless Podman secrets and its own systemd: secrets push,
  ``systemctl --user``, the registry login.

A file is installed by writing a temporary file next to it and renaming it over the old one,
so a unit never reads half a file. Units restart only when something they read changed; a
one-shot started by a timer (restic) is never restarted.

Secrets are streamed from ``sops -d`` to ``podman secret create`` over SSH stdin: never
written to disk here, never on a command line, never printed.
"""

from __future__ import annotations

import base64
import difflib
import json
import posixpath
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from catalpa_tooling.fcos.butane import dir_mode, home_of, keys_dir
from catalpa_tooling.fcos.render import MANIFEST, host_manifest_path

#: Runs one command (argv), with optional stdin bytes; returns the finished process with
#: stdout/stderr as bytes. Tests replace it.
Runner = Callable[..., subprocess.CompletedProcess]


def run(argv: list[str], *, input: bytes | None = None, tty: bool = False) -> subprocess.CompletedProcess:
    """``tty``: inherit this process's stdin/stdout/stderr instead of capturing."""
    if tty:
        return subprocess.run(argv, check=False)
    return subprocess.run(argv, input=input, capture_output=True, check=False)


class HostError(RuntimeError):
    pass


@dataclass(frozen=True)
class Committed:
    """The committed render: the manifest and the bytes of every file it installs."""

    manifest: dict
    files: dict[str, str]

    @property
    def user(self) -> str:
        return self.manifest["user"]

    @property
    def uid(self) -> int:
        return int(self.manifest["uid"])

    @property
    def home(self) -> str:
        return f"/var/home/{self.user}"

    @property
    def quadlet_dir(self) -> str:
        return f"/etc/containers/systemd/users/{self.uid}"

    @property
    def user_unit_dir(self) -> str:
        return f"{self.home}/.config/systemd/user"

    @property
    def manifest_dest(self) -> str:
        return host_manifest_path(self.manifest["config_dir"])

    @property
    def shared_host(self) -> str | None:
        """The shared server this env is on (info.yaml ``host:``), whose host.yaml owns the
        logins' keys and the accounts."""
        return self.manifest.get("host")

    @property
    def key_dirs(self) -> list[str]:
        """``authorized_keys.d`` of core and the account: dk manages every file in them (on a
        shared server, host.yaml does)."""
        if self.shared_host:
            return []
        return [keys_dir("core"), keys_dir(self.user)]

    @property
    def masked_units(self) -> list[str]:
        return list(self.manifest.get("masked_units") or [])

    def user_scope(self, dest: str) -> bool:
        """Is ``dest`` read by the account's systemd (else by the system's)?"""
        return dest.startswith(self.quadlet_dir + "/") or dest.startswith(self.home + "/")


def load_committed(gen_dir: Path) -> Committed:
    path = gen_dir / MANIFEST
    if not path.is_file():
        raise HostError(f"{path} is missing: run `dk <env> render` and commit")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for key in ("install", "config_dir", "user", "uid"):
        if key not in manifest:
            raise HostError(f"{path} has no {key!r}: render again with this dk")
    files = {}
    for entry in manifest["install"]:
        src = gen_dir / entry["file"]
        if not src.is_file():
            raise HostError(f"{src} is in the manifest but missing")
        files[entry["file"]] = src.read_text(encoding="utf-8")
    return Committed(manifest=manifest, files=files)


# --- SSH ------------------------------------------------------------------------------------


def _registry_auth_failure(err: str) -> bool:
    """Podman's text for a pull the account has no (valid) registry login for."""
    low = err.lower()
    return "unable to retrieve auth token" in low or ("unauthorized" in low and "docker://" in low)


@dataclass(frozen=True)
class Host:
    address: str
    port: int = 22
    runner: Runner = run

    def _argv(self, login: str, command: str, *, tty: bool = False) -> list[str]:
        from catalpa_tooling.ssh_reuse import reuse_options

        argv = ["ssh", "-o", "BatchMode=yes", *reuse_options()]
        if tty:
            argv.append("-t")
        if self.port != 22:
            argv += ["-p", str(self.port)]
        return [*argv, f"{login}@{self.address}", command]

    def ssh(
        self, login: str, command: str, *, input: bytes | None = None, check: bool = True
    ) -> subprocess.CompletedProcess:
        r = self.runner(self._argv(login, command), input=input)
        if check and r.returncode != 0:
            err = (r.stderr or b"").decode(errors="replace").strip()
            if "Host key verification failed" in err:
                err += (
                    f"\n(a rebuilt droplet has a new host key: check it's yours, then "
                    f"`ssh-keygen -R {self.address}` and run this again)"
                )
            if "Connection reset by peer" in err or "Connection closed by" in err:
                err += (
                    f"\n(after refused logins sshd drops every connection from your address for a while: "
                    f"if a key or certificate was just refused by {self.address}, wait a minute and run this again)"
                )
            if _registry_auth_failure(err):
                err += (
                    f"\n(the {login} account on {self.address} isn't logged in to the image registry, "
                    "or its token expired or lacks read:packages; the login lives in "
                    "~/.config/containers/auth.json. For an `fcos.auto_update` env run "
                    "`dk <env> host login`; see docs/FCOS.md, Registry login. The tag itself is fine.)"
                )
            if r.returncode == 255 and not err:
                err = (
                    "ssh printed nothing; exit 255 is ssh's own failure, usually a dropped connection "
                    f"(the host rebooting or still booting, or the network). Check {self.address} is "
                    "up and reachable, then try again"
                )
            raise HostError(f"ssh {login}@{self.address} failed ({r.returncode}): {err}")
        return r

    def interactive(self, login: str, command: str) -> int:
        return self.stream(login, command, tty=True)

    def stream(self, login: str, command: str, *, tty: bool = False) -> int:
        """Run with this terminal's stdin/stdout/stderr (``tty``: allocate a remote one)."""
        return self.runner(self._argv(login, command, tty=tty), tty=True).returncode

    def root_script(self, script: str) -> str:
        """Run ``script`` as root (``core`` with sudo); returns its stdout."""
        return self.ssh("core", "sudo sh -s", input=script.encode()).stdout.decode()


def host_from_docker_host(docker_host: str | None, override: str | None) -> Host:
    from catalpa_tooling.ssh_known_hosts import _ssh_port_from_docker_host, ssh_host_from_docker_host

    if override:
        return Host(address=override)
    host = ssh_host_from_docker_host(docker_host or "")
    if not host:
        raise HostError("info.yaml has no ssh:// docker_host; pass --host")
    return Host(address=host, port=_ssh_port_from_docker_host(docker_host or ""))


# --- What is on the host --------------------------------------------------------------------


@dataclass(frozen=True)
class HostFile:
    mode: int
    owner: str
    text: str


@dataclass
class HostState:
    files: dict[str, HostFile | None] = field(default_factory=dict)
    dirs: dict[str, tuple[int, int] | None] = field(default_factory=dict)
    links: dict[str, str | None] = field(default_factory=dict)
    key_files: set[str] = field(default_factory=set)
    system_secrets: set[str] = field(default_factory=set)
    secrets: set[str] = field(default_factory=set)


def _timer_links(c: Committed) -> dict[str, str]:
    """The account's enabling links: its timers', and on a shared server its proxy socket's."""
    links = {
        f"{c.user_unit_dir}/timers.target.wants/{t}": f"../{t}"
        for t in c.manifest.get("timers") or []
    }
    links.update(c.manifest.get("links") or {})
    return links


def _unit_path(unit: str) -> str:
    return f"/etc/systemd/system/{unit}"


#: Print a file the way ``parse_state`` reads it. A link counts as missing: apply then puts the
#: real file in its place, and nothing is read from wherever it points. One it can't read is
#: missing too, never a half-printed line.
READ_FILE = (
    "f() { if [ -f \"$1\" ] && [ ! -L \"$1\" ] && b=$(base64 -w0 \"$1\"); then "
    "printf 'F\\t%s\\t%s\\t%s\\t%s\\n' \"$1\" \"$(stat -c %a \"$1\")\" \"$(stat -c %U \"$1\")\" \"$b\"; "
    "else printf 'M\\t%s\\n' \"$1\"; fi; }"
)

#: Text the account chose (a link's target, a file's name) printed as one field: no control
#: character, so it can't end the line or the field.
ONE_FIELD = "s() { printf %s \"$1\" | tr '\\001-\\037\\177' '?'; }"


def state_script(c: Committed) -> str:
    """What root reads: everything but the account's own files (``account_state_script``)."""
    q = shlex.quote
    lines = [
        "set -u",
        READ_FILE,
        ONE_FIELD,
        "d() { if [ -d \"$1\" ]; then printf 'D\\t%s\\t%s\\t%s\\n' \"$1\" \"$(stat -c %a \"$1\")\" "
        "\"$(stat -c %u \"$1\")\"; else printf 'N\\t%s\\n' \"$1\"; fi; }",
        "l() { if [ -L \"$1\" ]; then printf 'L\\t%s\\t%s\\n' \"$1\" \"$(s \"$(readlink \"$1\")\")\"; "
        "else printf 'X\\t%s\\n' \"$1\"; fi; }",
        "k() { [ -d \"$1\" ] || return 0; for x in \"$1\"/* \"$1\"/.[!.]*; do "
        "[ -e \"$x\" ] && printf 'K\\t%s/%s\\n' \"$1\" \"$(s \"${x##*/}\")\"; done; return 0; }",
    ]
    lines += [f"f {q(d)}" for d in _asked(c, account=False).files]
    lines += [f"d {q(v['path'])}" for v in (c.manifest.get("bind_volumes") or {}).values()]
    lines += [f"l {q(p)}" for p in _timer_links(c)]
    lines += [f"l {q(_unit_path(u))}" for u in c.masked_units]
    lines += [f"k {q(d)}" for d in c.key_dirs]
    if c.manifest.get("system_secrets"):
        lines.append("podman secret ls --format '{{.Name}}' | while read -r x; do printf 'S\\t%s\\n' \"$(s \"$x\")\"; done")
    return "\n".join(lines) + "\n"


def account_state_script(c: Committed) -> str:
    """The account's own files, read over its own login: root never reads through a folder it
    may have linked elsewhere, and nothing it prints is mixed into root's answer."""
    return "\n".join(["set -u", READ_FILE, *(f"f {shlex.quote(d)}" for d in _asked(c, account=True).files)]) + "\n"


@dataclass(frozen=True)
class Asked:
    """What one script was asked about. ``parse_state`` keeps only lines about these, each with
    exactly its fields: a line about anything else came from someone else."""

    files: tuple[str, ...] = ()
    dirs: frozenset[str] = frozenset()
    links: frozenset[str] = frozenset()
    key_dirs: frozenset[str] = frozenset()
    secrets: bool = False


def _asked(c: Committed, *, account: bool) -> Asked:
    files = tuple(e["dest"] for e in c.manifest["install"] if in_home(c, e["dest"]) == account)
    if account:
        return Asked(files=files)
    return Asked(
        files=files,
        dirs=frozenset(v["path"] for v in (c.manifest.get("bind_volumes") or {}).values()),
        links=frozenset([*_timer_links(c), *(_unit_path(u) for u in c.masked_units)]),
        key_dirs=frozenset(c.key_dirs),
        secrets=bool(c.manifest.get("system_secrets")),
    )


def parse_state(out: str, asked: Asked, into: HostState | None = None) -> HostState:
    s = into or HostState()
    files = set(asked.files)
    # Only a line feed ends a line: str.splitlines() also splits at \r and others, which a
    # line can carry through the shell.
    for line in out.split("\n"):
        kind, *rest = line.split("\t")
        n = len(rest)
        if kind == "F" and n == 4 and rest[0] in files and re.fullmatch(r"[0-7]{3,4}", rest[1]):
            try:
                text = base64.b64decode(rest[3], validate=True).decode("utf-8", errors="replace")
            except ValueError:
                continue
            s.files[rest[0]] = HostFile(mode=int(rest[1], 8), owner=rest[2], text=text)
        elif kind == "M" and n == 1 and rest[0] in files:
            s.files[rest[0]] = None
        elif kind == "D" and n == 3 and rest[0] in asked.dirs and re.fullmatch(r"[0-7]{3,4}", rest[1]) \
                and rest[2].isdigit():
            s.dirs[rest[0]] = (int(rest[1], 8), int(rest[2]))
        elif kind == "N" and n == 1 and rest[0] in asked.dirs:
            s.dirs[rest[0]] = None
        elif kind == "L" and n == 2 and rest[0] in asked.links:
            s.links[rest[0]] = rest[1]
        elif kind == "X" and n == 1 and rest[0] in asked.links:
            s.links[rest[0]] = None
        elif kind == "K" and n == 1 and posixpath.dirname(rest[0]) in asked.key_dirs:
            s.key_files.add(rest[0])
        elif kind == "S" and n == 1 and asked.secrets and re.fullmatch(r"[A-Za-z0-9_.-]+", rest[0]):
            s.system_secrets.add(rest[0])
    return s


def check_account(host: Host, c: Committed) -> None:
    """On a shared server the env's account must already exist: accounts are made only at the
    server's first boot, and dk never adds one to a running server."""
    if not c.shared_host:
        return
    # The hostname too: slot 1's uid is also a dedicated server's own account's, so a docker_host
    # copied from production would pass on the uid alone.
    r = host.ssh("core", f"id -u {shlex.quote(c.user)} && cat /etc/hostname", check=False)
    if r.returncode == 255:  # ssh's own failure: nothing is known about the account
        err = (r.stderr or b"").decode(errors="replace").strip()
        raise HostError(
            f"ssh core@{host.address} failed, and a plain env's deploy needs core's login as well as "
            f"{c.user}'s, to install root's files: {err or 'ssh printed nothing'}"
        )
    if r.returncode != 0:
        raise HostError(
            f"{host.address} has no account {c.user}: accounts are made only at a server's first "
            f"boot (host.yaml of {c.shared_host}), never added to a running one. Build a new "
            "server with it"
        )
    uid, _, hostname = (r.stdout or b"").decode().strip().partition("\n")
    expected = c.manifest.get("hostname")
    if not expected:
        raise HostError(
            f"the render for {c.user} names no server hostname (made by an older dk): render "
            "it again and commit, then run this again"
        )
    if hostname.strip() != expected:
        raise HostError(
            f"{host.address} is {hostname.strip() or '?'}, but host.yaml of {c.shared_host} names "
            f"its server {expected}: is docker_host the right server?"
        )
    if uid != str(c.uid):
        # Another server's account of the same name (docker_host pointing at the wrong one).
        raise HostError(
            f"{host.address}'s account {c.user} has uid {uid or '?'}, but host.yaml of "
            f"{c.shared_host} gives it {c.uid}: is docker_host the right server?"
        )


def read_host(host: Host, c: Committed) -> HostState:
    state = parse_state(host.root_script(state_script(c)), _asked(c, account=False))
    mine = _asked(c, account=True)
    if mine.files:
        parse_state(host.ssh(c.user, "sh -s", input=account_state_script(c).encode()).stdout.decode(errors="replace"),
                    mine, into=state)
    if c.manifest.get("secrets") or c.manifest.get("composed_secrets"):
        out = host.ssh(c.user, "podman secret ls --format '{{.Name}}'").stdout.decode()
        state.secrets = {s.strip() for s in out.splitlines() if s.strip()}
    return state


# --- Plan -----------------------------------------------------------------------------------


@dataclass
class Change:
    dest: str
    file: str
    owner: str
    mode: int
    why: str  # "new", "changed", "comments only", "mode …", "owner …"
    old: str | None = None
    new: str = ""

    @property
    def restarts(self) -> bool:
        """Whether a running unit could behave differently after this change."""
        return self.why != COMMENTS_ONLY


COMMENTS_ONLY = "comments only"


def _without_comments(text: str) -> list[str]:
    """``text`` minus its whole-line comments (``#``, and ``;`` as systemd allows), keeping a
    first-line shebang. Every file dk renders (units, quadlets, configs, shell, key files)
    treats those lines as inert."""
    out = []
    for i, line in enumerate(text.splitlines()):
        s = line.lstrip()
        if (s.startswith("#") and not (i == 0 and s.startswith("#!"))) or s.startswith(";"):
            continue
        out.append(line)
    return out


def comments_only(old: str, new: str) -> bool:
    return old != new and _without_comments(old) == _without_comments(new)


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)
    make_dirs: list[tuple[str, int, int]] = field(default_factory=list)
    dir_problems: list[str] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)
    stray_keys: list[str] = field(default_factory=list)
    masks: list[str] = field(default_factory=list)
    secrets_missing: list[str] = field(default_factory=list)
    secrets_extra: list[str] = field(default_factory=list)
    system_secrets_missing: list[str] = field(default_factory=list)
    system_secrets_extra: list[str] = field(default_factory=list)

    @property
    def files_in_sync(self) -> bool:
        return not (
            self.changes or self.remove or self.make_dirs or self.links or self.stray_keys or self.masks
        )

    @property
    def secrets_in_sync(self) -> bool:
        return not (self.secrets_missing or self.system_secrets_missing)


def make_plan(c: Committed, state: HostState) -> Plan:
    p = Plan()
    for e in sorted(c.manifest["install"], key=lambda e: e["dest"]):
        want_mode = int(e["mode"], 8)
        new = c.files[e["file"]]
        have = state.files.get(e["dest"])
        args = dict(dest=e["dest"], file=e["file"], owner=e["owner"], mode=want_mode, new=new)
        if have is None:
            p.changes.append(Change(why="new", **args))
        elif have.text != new:
            same_perms = have.mode == want_mode and have.owner == e["owner"]
            why = COMMENTS_ONLY if same_perms and comments_only(have.text, new) else "changed"
            p.changes.append(Change(why=why, old=have.text, **args))
        elif have.mode != want_mode:
            p.changes.append(Change(why=f"mode {have.mode:o} → {want_mode:o}", old=have.text, **args))
        elif have.owner != e["owner"]:
            p.changes.append(Change(why=f"owner {have.owner} → {e['owner']}", old=have.text, **args))

    applied = state.files.get(c.manifest_dest)
    if applied is not None:
        try:
            before = json.loads(applied.text)
        except ValueError:
            before = {}
        wanted = {e["dest"] for e in c.manifest["install"]}
        p.remove = sorted({e["dest"] for e in before.get("install") or []} - wanted)

    for name, v in sorted((c.manifest.get("bind_volumes") or {}).items()):
        if "owner_uid" not in v:
            continue
        have = state.dirs.get(v["path"])
        if have is None:
            p.make_dirs.append((v["path"], int(v["mode"], 8), int(v["owner_uid"])))
        elif have[1] != int(v["owner_uid"]):
            # Never chown data: a wrong owner means the ID range moved, which needs a person.
            p.dir_problems.append(
                f"{v['path']} ({name}) is owned by {have[1]}, the render says {v['owner_uid']}: "
                "the ID range changed? Left alone"
            )
    for link, target in sorted(_timer_links(c).items()):
        if state.links.get(link) != target:
            p.links.append((link, target))

    rendered = {e["dest"] for e in c.manifest["install"]}
    # Only a file in a key folder is a key file, whatever a line from the host claims.
    p.stray_keys = sorted(
        k for k in state.key_files - rendered
        if posixpath.dirname(k) in c.key_dirs and posixpath.basename(k) not in ("", ".", "..")
    )
    p.masks = [u for u in c.masked_units if state.links.get(_unit_path(u)) != "/dev/null"]

    want = set(c.manifest.get("secrets") or {}) | set(c.manifest.get("composed_secrets") or {})
    p.secrets_missing = sorted(want - state.secrets)
    p.secrets_extra = sorted(state.secrets - want)
    want_sys = set(c.manifest.get("system_secrets") or {})
    p.system_secrets_missing = sorted(want_sys - state.system_secrets)
    p.system_secrets_extra = sorted(state.system_secrets - want_sys) if want_sys else []
    return p


def describe(p: Plan, *, show_diff: bool = True) -> list[str]:
    out: list[str] = []
    for ch in p.changes:
        out.append(f"{'+' if ch.why == 'new' else '~'} {ch.dest} ({ch.why})")
        if show_diff and ch.old is not None and ch.old != ch.new:
            out += [
                "    " + line.rstrip("\n")
                for line in difflib.unified_diff(
                    ch.old.splitlines(), ch.new.splitlines(), "host", "render", lineterm="", n=1
                )
            ]
    out += [f"- {d} (no longer rendered)" for d in p.remove]
    out += [f"+ {d}/ (mode {m:o}, owner {u})" for d, m, u in p.make_dirs]
    out += [f"! {msg}" for msg in p.dir_problems]
    out += [f"+ {link} → {t} (enable)" for link, t in p.links]
    out += [f"- {k} (key file not rendered: its keys stop working)" for k in p.stray_keys]
    out += [f"+ mask {u}" for u in p.masks]
    out += [f"! secret {s} missing (secrets push)" for s in p.secrets_missing]
    out += [f"! system secret {s} missing (secrets push)" for s in p.system_secrets_missing]
    out += [f"? secret {s} on the host but not rendered (left alone)" for s in p.secrets_extra]
    out += [
        f"? system secret {s} on the host but not rendered (left alone)"
        for s in p.system_secrets_extra
    ]
    return out


# --- Which units to restart -----------------------------------------------------------------


@dataclass
class Restarts:
    user: list[str] = field(default_factory=list)
    system: list[str] = field(default_factory=list)
    user_timers: list[str] = field(default_factory=list)
    start_timers: list[str] = field(default_factory=list)
    sockets: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _quadlets(c: Committed) -> dict[str, tuple[str, str, bool]]:
    """Unit name → (dest, text, user scope) for every ``.container`` the render installs."""
    out = {}
    for e in c.manifest["install"]:
        if e["file"].startswith("quadlets/") and e["file"].endswith(".container"):
            stem = posixpath.basename(e["file"])[: -len(".container")]
            out[stem] = (e["dest"], c.files[e["file"]], c.user_scope(e["dest"]))
    return out


def _sockets(c: Committed) -> set[str]:
    return {
        posixpath.basename(e["file"])[: -len(".socket")]
        for e in c.manifest["install"]
        if e["file"].startswith("systemd/") and e["file"].endswith(".socket")
    }


def long_running(c: Committed, stem: str) -> str | None:
    """The unit to restart so container ``stem`` picks up a change: itself when it runs all the
    time (``[Install]``, or socket-activated), the unit it is ``PartOf`` (migrate → django),
    or none (a one-shot a timer starts)."""
    quadlets = _quadlets(c)
    if stem not in quadlets:
        return None
    text = quadlets[stem][1]
    if "\n[Install]" in text or stem in _sockets(c):
        return f"{stem}.service"
    m = re.search(r"^PartOf=(\S+)", text, re.M)
    return m.group(1) if m else None


def oneshots_of(c: Committed, units: list[str]) -> list[str]:
    """The account units of ``units`` and of the one-shots that are ``PartOf`` them (``migrate``,
    ``collectstatic`` → ``django``). ``reset-failed`` on this list lets a one-shot that failed
    earlier (say, at boot before the images were pulled) run again when ``units`` start."""
    return sorted(
        f"{stem}.service"
        for stem, (_d, _t, is_user) in _quadlets(c).items()
        if is_user and long_running(c, stem) in units
    )


def restarts_for(c: Committed, dests: list[str], *, secrets: list[str] = ()) -> Restarts:
    """Units to restart after ``dests`` changed (and/or ``secrets`` were replaced)."""
    r = Restarts()
    quadlets = _quadlets(c)
    by_dest = {e["dest"]: e["file"] for e in c.manifest["install"]}
    stems: set[str] = set()
    timers = set(c.manifest.get("timers") or [])
    for dest in dests:
        file = by_dest.get(dest, "")
        base = posixpath.basename(file)
        if file.startswith("quadlets/") and base.endswith(".container"):
            stems.add(base[: -len(".container")])
        elif file.startswith("quadlets/"):
            r.notes.append(
                f"{base} changed: Podman keeps the existing {base.rsplit('.', 1)[-1]} until it is "
                "removed by hand (stop its users, `podman network/volume rm`, start them)"
            )
        elif base.endswith(".timer"):
            (r.user_timers if base in timers else r.notes).append(base)
        elif posixpath.dirname(dest).endswith(".timer.d") and c.user_scope(dest):
            # A drop-in that moves a timer (fcos.auto_update_at): restart that timer, so the next
            # run follows the new schedule. Added or removed alike.
            timer = posixpath.basename(posixpath.dirname(dest))[: -len(".d")]
            if timer not in r.user_timers:
                r.user_timers.append(timer)
        elif posixpath.dirname(dest).endswith(".service.d"):
            pass  # applies the next time the unit starts; never restart a run for it
        elif base.endswith(".socket"):
            r.sockets.append(base[: -len(".socket")])
        elif file == MANIFEST or file == "host.bu":
            pass
        else:
            stems |= {s for s, (_d, text, _u) in quadlets.items() if dest in text}
    for name in secrets:
        stems |= {s for s, (_d, text, _u) in quadlets.items() if f"Secret={name}," in text}
    for stem in sorted(stems):
        unit = long_running(c, stem)
        if unit is None:
            continue
        scope = r.user if quadlets[stem][2] else r.system
        if unit not in scope:
            scope.append(unit)
    r.user.sort()
    r.system.sort()
    return r


def stack_units(c: Committed) -> tuple[list[str], list[str]]:
    """(account units, system units) that run all the time: what ``provision`` starts."""
    user, system = set(), set()
    for stem, (_dest, _text, is_user) in _quadlets(c).items():
        unit = long_running(c, stem)
        if unit == f"{stem}.service":
            (user if is_user else system).add(unit)
    return sorted(user), sorted(system)


# --- Apply ----------------------------------------------------------------------------------


def _parents(dest: str, owner: str) -> list[str]:
    """``owner``'s directories above ``dest`` that may need creating, top first (Ignition
    and ``install -d`` would make them root's)."""
    if owner in ("root", ""):
        return []
    out = []
    d = posixpath.dirname(dest)
    while d.startswith(home_of(owner) + "/"):
        out.append(d)
        d = posixpath.dirname(d)
    return list(reversed(out))


def as_account(c: Committed, command: str) -> str:
    """``command`` run by root's script as the account, from ``/``: a path in the account's home
    is the account's to point anywhere (a symlinked folder), so root never writes or removes
    there itself; the account can only reach what it could reach anyway."""
    return f"(cd / && sudo -n -u {c.user} -- sh -c {shlex.quote('set -eu; umask 022; ' + command)})"


def in_home(c: Committed, path: str) -> bool:
    return path.startswith(c.home + "/")


def apply_script(c: Committed, p: Plan) -> str:
    q = shlex.quote
    lines = ["set -eu", "umask 022"]
    made: set[str] = set()
    for ch in p.changes:
        if in_home(c, ch.dest) and ch.owner != c.user:
            raise HostError(f"{ch.dest} is in {c.user}'s home but owned by {ch.owner or 'root'}: "
                            "the account could point it anywhere root writes")
        for d in _parents(ch.dest, ch.owner):
            if d not in made:
                made.add(d)
                if in_home(c, d):
                    lines.append(as_account(c, f"[ -d {q(d)} ] || install -d -m {dir_mode(d)} {q(d)}"))
                    lines.append(f"restorecon {q(d)} 2>/dev/null || true")
                else:  # core's: the account can't reach it
                    lines.append(
                        f"[ -d {q(d)} ] || {{ install -d -m {dir_mode(d)} -o {ch.owner} -g {ch.owner} "
                        f"{q(d)}; restorecon {q(d)} 2>/dev/null || true; }}"
                    )
        parent = posixpath.dirname(ch.dest)
        if ch.owner in ("root", "") and parent not in made:
            made.add(parent)
            lines.append(f"[ -d {q(parent)} ] || install -d -m 0755 {q(parent)}")
        payload = base64.b64encode(ch.new.encode()).decode()
        if in_home(c, ch.dest):
            write = (f't=$(mktemp {q(ch.dest + ".dk-XXXXXX")}); cat > "$t"; chmod {ch.mode:o} "$t"; '
                     f'mv -f "$t" {q(ch.dest)}')
            lines.append(f"printf %s {q(payload)} | base64 -d | {as_account(c, write)}")
        else:
            owner = "root" if ch.owner in ("root", "") else ch.owner
            lines += [
                f't=$(mktemp {q(ch.dest + ".dk-XXXXXX")})',
                f"printf %s {q(payload)} | base64 -d > \"$t\"",
                f'chown {owner}:{owner} "$t"',
                f'chmod {ch.mode:o} "$t"',
                f'mv -f "$t" {q(ch.dest)}',
            ]
        lines.append(f"restorecon {q(ch.dest)} 2>/dev/null || true")
    # A tmpfiles.d file makes its directories at boot; a running host needs them now (the
    # read-only Podman socket's, when monitoring is turned on).
    for ch in p.changes:
        if ch.dest.startswith("/etc/tmpfiles.d/") and ch.dest.endswith(".conf"):
            lines.append(f"systemd-tmpfiles --create {q(ch.dest)}")
    for dest in p.remove + p.stray_keys:
        lines.append(as_account(c, f"rm -f {q(dest)}") if in_home(c, dest) else f"rm -f {q(dest)}")
    for unit in p.masks:
        lines.append(f"systemctl mask {q(unit)}")
    for path, mode, uid in p.make_dirs:
        # The data folder is the account's: a link it put where a volume's folder goes would
        # have root make (and give away) a folder wherever it points.
        lines.append(f"if [ -L {q(path)} ]; then echo {q(path + ' is a symlink: refused')} >&2; exit 1; fi")
        if c.shared_host:
            # On a shared server the folders above it are the account's too, and a link there
            # (or one swapped in after the check) would still send root elsewhere. So the
            # account makes it, inside its own ID range, and reaches only what it could anyway.
            inner = uid - int(c.manifest["subuid"]["start"]) + 1
            lines.append(as_account(
                c, f"XDG_RUNTIME_DIR=/run/user/{c.uid} podman unshare "
                   f"install -d -m {mode:o} -o {inner} -g {inner} {q(path)}"))
        else:
            # A dedicated server's data folder is root's, so nothing above it can be a link.
            lines.append(f"install -d -m {mode:o} -o {uid} -g {uid} {q(path)}")
    for link, target in p.links:
        cmd = f"[ -d {q(posixpath.dirname(link))} ] || install -d -m 0755 {q(posixpath.dirname(link))}; ln -sfn {q(target)} {q(link)}"
        if in_home(c, link):
            lines.append(as_account(c, cmd))
        else:
            lines += [cmd, f"chown -h {c.user}:{c.user} {q(link)}"]
    return "\n".join(lines) + "\n"


def system_reload_needed(c: Committed, p: Plan) -> bool:
    return any(
        not c.user_scope(d) and (d.startswith("/etc/containers/systemd/") or d.startswith("/etc/systemd/system/"))
        for d in [ch.dest for ch in p.changes] + p.remove
    )


def user_reload_needed(c: Committed, p: Plan) -> bool:
    return any(
        d.startswith(c.quadlet_dir + "/") or d.startswith(c.user_unit_dir + "/")
        for d in [ch.dest for ch in p.changes] + p.remove + [link for link, _ in p.links]
    )


def restart_commands(c: Committed, p: Plan, r: Restarts, *, restart: bool) -> tuple[str, str]:
    """(root script, account script) that reload and restart after the files are in place."""
    root: list[str] = []
    if system_reload_needed(c, p):
        root.append("systemctl daemon-reload")
    if restart and r.system:
        root.append("systemctl restart " + " ".join(r.system))
    user: list[str] = []
    if user_reload_needed(c, p):
        user.append("systemctl --user daemon-reload")
    if restart:
        for sock in r.sockets:
            user.append(
                f"systemctl --user stop {sock}.service && systemctl --user restart {sock}.socket "
                f"&& systemctl --user start {sock}.service"
            )
        if r.user:
            user.append("systemctl --user restart " + " ".join(r.user))
        if r.user_timers:
            user.append("systemctl --user restart " + " ".join(sorted(r.user_timers)))
    new_timers = sorted(posixpath.basename(link) for link, _ in p.links)
    if new_timers:
        user.append("systemctl --user start " + " ".join(new_timers))
    return "\n".join(root), "\n".join(user)


# --- Secrets --------------------------------------------------------------------------------


def secret_values(
    c: Committed, credentials: dict, names: list[str] | None
) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """([(secret name, value, system?)], problems), without ever printing a value."""
    by_key = {str(k).upper(): v for k, v in credentials.items() if k != "sops"}
    wanted = [(n, k, False) for n, k in sorted((c.manifest.get("secrets") or {}).items())]
    wanted += [(n, k, True) for n, k in sorted((c.manifest.get("system_secrets") or {}).items())]
    composed = c.manifest.get("composed_secrets") or {}
    wanted += [(n, "", False) for n in sorted(composed)]
    if names:
        unknown = sorted(set(names) - {n for n, _k, _s in wanted})
        if unknown:
            return [], [f"not in the manifest: {', '.join(unknown)}"]
        wanted = [w for w in wanted if w[0] in names]
    out, problems = [], []
    for name, key, system in wanted:
        if name in composed:
            value, problem = compose_secret(name, composed[name], by_key)
            if problem:
                problems.append(problem)
            else:
                out.append((name, value, system))
            continue
        value = by_key.get(key.upper())
        if value is None or isinstance(value, dict | list):
            problems.append(f"{name}: credentials.yaml has no {key.lower()}{_makes(key)}")
        elif str(value) == "":
            problems.append(
                f"{name}: {key.lower()} is present but empty in credentials.yaml, and Podman can't hold "
                f"an empty secret. If it is an optional secret that is off here, remove "
                f"{key.lower()} from credentials.yaml, then `dk <env> render` and commit (a secret the "
                f"compose file marks `x-dk-optional: true` needs nothing more; for an unmarked one also "
                f"define it empty in info.yaml `env:`, {key.upper()}: \"\"); otherwise give it a value"
            )
        else:
            out.append((name, str(value), system))
    return out, problems


def compose_secret(name: str, spec: dict, by_key: dict) -> tuple[str, str]:
    """(value, problem) for a derived secret: ``spec`` is the manifest's ``composed_secrets``
    entry, ``{"format": "aws-credentials", "from": {field: credential key}}``. The credentials
    file for restic's S3 keys is built here, from the keys in ``credentials.yaml``, so the
    next ``secrets push`` refreshes it when either one is rotated."""
    from catalpa_tooling.aws_credentials import AWS_CREDENTIALS_FORMAT, compose_aws_credentials

    if spec.get("format") != AWS_CREDENTIALS_FORMAT:
        return "", f"{name}: unknown composed secret format {spec.get('format')!r}"
    return compose_aws_credentials(name, spec.get("from") or {}, by_key, _makes)


#: Credentials dk makes itself: which command, by prefix.
_MADE_BY = {
    "PGBR_S3_WRITE_": "backups: [db]; `db configure stanza-create` makes them",
    "RESTIC_WRITE_": "backups: [files]; `files init` makes them",
    "PGBR_S3_READ_": "restore_from; `secrets read-key` makes them",
    "RESTIC_READ_": "restore_from; `secrets read-key` makes them",
}


def _makes(key: str) -> str:
    for prefix, how in _MADE_BY.items():
        if key.upper().startswith(prefix):
            return f" ({how})"
    return ""


#: Reads ``<name> <base64 value>`` lines on stdin and makes each a Podman secret. The values reach
#: ``podman secret create`` through a pipe from ``printf`` (a shell builtin): never on a command
#: line. Prints ``pushed <name>`` for each, so a failure says how far it got.
PUSH_SECRETS_SCRIPT = (
    "set -e\n"
    "while IFS=' ' read -r name value; do\n"
    '  [ -n "$name" ] || continue\n'
    '  printf %s "$value" | base64 -d | podman secret create --replace "$name" - >/dev/null\n'
    '  echo "pushed $name"\n'
    "done\n"
)


def push_secrets(host: Host, c: Committed, values: list[tuple[str, str, bool]]) -> None:
    """Create or replace each secret: one SSH connection for the account's, one for the system's
    (as root), the values on stdin, base64-encoded one per line."""
    for system in (False, True):
        batch = [(n, v) for n, v, s in values if s is system]
        if not batch:
            continue
        for name, _v in batch:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise HostError(f"secret name {name!r}: only letters, digits, _ . -")
        stdin = "".join(f"{n} {base64.b64encode(v.encode()).decode()}\n" for n, v in batch).encode()
        cmd = "sh -c " + shlex.quote(PUSH_SECRETS_SCRIPT)
        r = host.ssh("core", f"sudo {cmd}", input=stdin) if system else host.ssh(c.user, cmd, input=stdin)
        done = {line[len("pushed "):] for line in r.stdout.decode().splitlines() if line.startswith("pushed ")}
        for name, _v in batch:
            print(f"  {'system ' if system else ''}secret {name}: {'pushed' if name in done else 'NOT pushed'}", file=sys.stderr)
        missing = [n for n, _v in batch if n not in done]
        if missing:
            raise HostError(f"secrets not pushed: {', '.join(missing)}")


# --- Ignition -------------------------------------------------------------------------------

BUTANE_IMAGE = "quay.io/coreos/butane:release"
#: DigitalOcean's user-data limit.
USER_DATA_LIMIT = 64 * 1024


def compile_ignition(gen_dir: Path, *, runner: Runner = run) -> bytes:
    """``host.bu`` → Ignition, with Butane in a container (``--strict``: a warning fails)."""
    r = runner(
        # label=disable: on an SELinux workstation (Fedora, Podman's docker) a plain mount of
        # the user's files is unreadable in the container; relabelling them would be worse.
        ["docker", "run", "--rm", "--security-opt", "label=disable",
         "-v", f"{gen_dir.resolve()}:/work:ro", "-w", "/work",
         BUTANE_IMAGE, "--strict", "--files-dir", ".", "host.bu"],
    )  # fmt: skip
    if r.returncode != 0:
        raise HostError("butane failed:\n" + (r.stderr or b"").decode(errors="replace").strip())
    if len(r.stdout) > USER_DATA_LIMIT:
        raise HostError(
            f"Ignition is {len(r.stdout)} bytes; DigitalOcean takes at most {USER_DATA_LIMIT}"
        )
    return r.stdout


# --- Registry login -------------------------------------------------------------------------


def private_registries(c: Committed) -> list[str]:
    """Registries the account's images come from that need a login: not Docker Hub (public
    images need none), and not a plain-HTTP test registry the shared server's host.yaml lists
    under ``insecure_registries`` (it has no logins)."""
    open_registries = set(c.manifest.get("insecure_registries") or ())
    regs = set()
    for image in (c.manifest.get("images") or {}).values():
        first = image.split("/", 1)[0]
        if "." in first and first != "docker.io" and first not in open_registries:
            regs.add(first)
    return sorted(regs)


def auth_file(c: Committed) -> str:
    """The host.bu drop-in points the account's systemd here (REGISTRY_AUTH_FILE)."""
    return f"{c.home}/.config/containers/auth.json"


def login(host: Host, c: Committed, registry: str, user: str, token: str) -> int:
    """``podman login`` as the account, the token on stdin (never in argv or the output)."""
    r = host.ssh(
        c.user,
        f"podman login --authfile {shlex.quote(auth_file(c))} --username {shlex.quote(user)} "
        f"--password-stdin {shlex.quote(registry)} >/dev/null",
        input=token.encode(),
        check=False,
    )
    if r.returncode != 0:
        err = (r.stderr or b"").decode(errors="replace").replace(token, "<token>").strip()
        print(f"  {registry}: {err}", file=sys.stderr)
    return r.returncode


def logged_in(host: Host, c: Committed, registry: str) -> bool:
    r = host.ssh(
        c.user,
        f"podman login --get-login --authfile {shlex.quote(auth_file(c))} {shlex.quote(registry)}",
        check=False,
    )
    return r.returncode == 0


# --- Not locking the admins out -------------------------------------------------------------


def key_blobs(text: str) -> set[str]:
    """The base64 part of each public key in ``text`` (comments and options ignored)."""
    out = set()
    for line in text.splitlines():
        for part in line.split():
            if part.startswith("AAAA"):
                out.add(part)
                break
    return out


def local_public_keys(*, runner: Runner = run, home: Path | None = None) -> set[str]:
    """The public keys this machine could log in with: the agent's and ``~/.ssh/*.pub``."""
    blobs = set()
    r = runner(["ssh-add", "-L"])
    if r.returncode == 0:
        blobs |= key_blobs((r.stdout or b"").decode(errors="replace"))
    for pub in sorted((home or Path.home()).joinpath(".ssh").glob("*.pub")):
        try:
            blobs |= key_blobs(pub.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return blobs


def core_keys_change(c: Committed, p: Plan) -> bool:
    core_dir = keys_dir("core") + "/"
    return any(ch.dest.startswith(core_dir) and ch.why != COMMENTS_ONLY for ch in p.changes) or any(
        k.startswith(core_dir) for k in p.stray_keys
    )


def lockout_problem(c: Committed, p: Plan, local: set[str]) -> str | None:
    """Why applying ``p`` could lock this machine out of ``core``, or None."""
    if not core_keys_change(c, p):
        return None
    admin = key_blobs(c.files.get("ssh/core.keys", ""))
    if local & admin:
        return None
    if not local:
        return (
            "this changes core's keys, and no public key was found here (ssh-add -L, "
            "~/.ssh/*.pub) to check you keep access"
        )
    return (
        "this changes core's keys, and none of your public keys (ssh-add -L, ~/.ssh/*.pub) is "
        "in fcos.admin_keys: you would lose root on the host"
    )
