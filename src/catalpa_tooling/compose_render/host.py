"""Put a committed compose render on its host: ``dk <env> diff|apply`` and ``secrets push``.

Reuses ``fcos.host``'s SSH wrapper and plan types. The compose host has one login (the
``docker_host`` user, root or with sudo) and system systemd; ``apply`` writes files, reloads
systemd, enables timers and restarts changed ones, and never touches the app's containers."""

from __future__ import annotations

import base64
import json
import posixpath
import re
import shlex
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from catalpa_tooling.fcos.host import (
    COMMENTS_ONLY,
    Change,
    HostError,
    HostFile,
    Plan,
    comments_only,
    describe,
)
from catalpa_tooling.fcos.host import Host as _Host
from catalpa_tooling.fcos.render import MANIFEST

TIMER_WANTS = "/etc/systemd/system/timers.target.wants"
SERVICE_WANTS = "/etc/systemd/system/multi-user.target.wants"


@dataclass(frozen=True)
class ComposeHost(_Host):
    login: str = "root"

    def root_script(self, script: str) -> str:
        cmd = "sh -s" if self.login == "root" else "sudo sh -s"
        return self.ssh(self.login, cmd, input=script.encode()).stdout.decode()


def host_from_docker_host(docker_host: str | None, override: str | None) -> ComposeHost:
    from catalpa_tooling.ssh_known_hosts import _ssh_port_from_docker_host, ssh_host_from_docker_host
    from catalpa_tooling.systemd_remote_install import parse_docker_host_to_ssh_target

    raw = docker_host or ""
    host = override or ssh_host_from_docker_host(raw)
    if not host:
        raise HostError("info.yaml has no ssh:// docker_host; pass --host")
    try:
        login = parse_docker_host_to_ssh_target(raw).partition("@")[0]
    except ValueError:
        login = "root"
    return ComposeHost(address=host, port=_ssh_port_from_docker_host(raw), login=login or "root")


@dataclass(frozen=True)
class Committed:
    manifest: dict
    files: dict[str, str]

    @property
    def manifest_dest(self) -> str:
        return f"{self.manifest['config_dir']}/compose-manifest.json"


def load_committed(gen_dir: Path) -> Committed:
    path = gen_dir / MANIFEST
    if not path.is_file():
        raise HostError(f"{path} is missing: run `dk <env> render` and commit")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    files = {}
    for entry in manifest["install"]:
        src = gen_dir / entry["file"]
        if not src.is_file():
            raise HostError(f"{src} is in the manifest but missing")
        files[entry["file"]] = src.read_text(encoding="utf-8")
    return Committed(manifest=manifest, files=files)


def _timer_links(c: Committed) -> dict[str, str]:
    """Where systemd records an enabled timer or service, and what it points at."""
    links = {f"{TIMER_WANTS}/{t}": f"/etc/systemd/system/{t}" for t in c.manifest.get("timers") or []}
    links.update(
        {f"{SERVICE_WANTS}/{u}": f"/etc/systemd/system/{u}" for u in c.manifest.get("services") or []}
    )
    return links


def state_script(c: Committed) -> str:
    q = shlex.quote
    lines = [
        "set -u",
        "f() { if [ -f \"$1\" ]; then printf 'F\\t%s\\t%s\\t%s\\t' \"$1\" \"$(stat -c %a \"$1\")\" "
        "\"$(stat -c %U \"$1\")\"; base64 -w0 \"$1\"; printf '\\n'; else printf 'M\\t%s\\n' \"$1\"; fi; }",
        "s() { if [ -f \"$1\" ]; then printf 'P\\t%s\\t%s\\t%s\\n' \"$1\" \"$(stat -c %a \"$1\")\" \"$(stat -c %u:%g \"$1\")\"; else printf 'Q\\t%s\\n' \"$1\"; fi; }",
        "l() { if [ -L \"$1\" ]; then printf 'L\\t%s\\t%s\\n' \"$1\" \"$(readlink \"$1\")\"; else printf 'X\\t%s\\n' \"$1\"; fi; }",
    ]
    lines += [f"f {q(e['dest'])}" for e in c.manifest["install"]]
    if rendered_docker_gid(c) is not None:
        lines.append("printf 'G\\t%s\\n' \"$(getent group docker | cut -d: -f3)\"")
    lines += [f"s {q(p)}" for p in c.manifest.get("secret_files") or {}]
    lines += [f"l {q(p)}" for p in _timer_links(c)]
    lines += [
        "d() { if [ -d \"$1\" ]; then printf 'D\\t%s\\n' \"$1\"; else printf 'N\\t%s\\n' \"$1\"; fi; }",
        "m() { if mountpoint -q \"$1\" 2>/dev/null; then printf 'T\\t%s\\n' \"$1\"; else printf 'U\\t%s\\n' \"$1\"; fi; }",
    ]
    for spec in storage_paths(c).values():
        lines += [f"d {q(spec['path'])}", f"m {q(spec['path'])}"]
    return "\n".join(lines) + "\n"


def rendered_docker_gid(c: Committed) -> int | None:
    """The docker group the committed proxy unit adds (``--group-add``), or None without one."""
    for entry in c.manifest["install"]:
        if entry["dest"].endswith("-docker-ro.service"):
            m = re.search(r"--group-add (\d+)", c.files[entry["file"]])
            return int(m.group(1)) if m else None
    return None


def docker_gid_note(c: Committed, state: "HostState") -> str | None:
    """A line when the host's ``docker`` group isn't the one the render uses: the proxy then can't
    read the Docker socket and the agent's Docker items go unsupported. Advisory only."""
    want = rendered_docker_gid(c)
    if want is None or state.docker_gid == want:
        return None
    have = "no docker group" if state.docker_gid is None else f"group id {state.docker_gid}"
    return (
        f"warning: the host has {have}, but the render adds {want} to the Docker proxy "
        f"(zabbix_docker_group_gid / docker_group_gid in info.yaml): the Zabbix Docker items "
        f"won't work until they agree. `getent group docker` on the host gives the real one; "
        f"set `zabbix_docker_group_gid` under `env:`, render and apply."
    )


def storage_paths(c: Committed) -> dict[str, dict]:
    """Volume key → ``{"path": …, "digitalocean": …}`` the render keeps on the host."""
    return dict(((c.manifest.get("storage") or {}).get("volumes")) or {})


@dataclass
class HostState:
    files: dict[str, HostFile | None]
    secret_files: dict[str, int | None]
    links: dict[str, str | None]
    dirs: dict[str, bool] = field(default_factory=dict)
    """Path → is it a directory."""
    mounts: dict[str, bool] = field(default_factory=dict)
    """Path → is it a mount point."""
    docker_gid: int | None = None
    """The host's ``docker`` group id; None when it has none or wasn't asked."""
    secret_owners: dict[str, str] = field(default_factory=dict)
    """Secret file path → its numeric ``uid:gid``, for those that exist."""


def parse_state(out: str) -> HostState:
    s = HostState({}, {}, {})
    for line in out.splitlines():
        p = line.split("\t")
        if p[0] == "F" and len(p) == 5:
            s.files[p[1]] = HostFile(
                mode=int(p[2], 8), owner=p[3], text=base64.b64decode(p[4]).decode("utf-8", errors="replace")
            )
        elif p[0] == "M":
            s.files[p[1]] = None
        elif p[0] == "P" and len(p) in (3, 4):
            s.secret_files[p[1]] = int(p[2], 8)
            if len(p) == 4:
                s.secret_owners[p[1]] = p[3]
        elif p[0] == "Q":
            s.secret_files[p[1]] = None
        elif p[0] == "L" and len(p) == 3:
            s.links[p[1]] = p[2]
        elif p[0] == "X":
            s.links[p[1]] = None
        elif p[0] in ("D", "N") and len(p) == 2:
            s.dirs[p[1]] = p[0] == "D"
        elif p[0] in ("T", "U") and len(p) == 2:
            s.mounts[p[1]] = p[0] == "T"
        elif p[0] == "G" and len(p) == 2 and p[1].strip().isdigit():
            s.docker_gid = int(p[1])
    return s


def read_host(host: ComposeHost, c: Committed) -> HostState:
    return parse_state(host.root_script(state_script(c)))


def _shown(dest: str, text: str) -> str:
    """Text of an env file as ``diff`` may show it: an older ``install-systemd`` or ``zabbix
    install`` put secret values in them, so sensitive lines are redacted. Display only."""
    if not dest.endswith(".env"):
        return text
    from catalpa_tooling.systemd_remote_install import _secretish_key

    out = []
    for line in text.splitlines():
        key, eq, _v = line.partition("=")
        key = key.strip()
        sensitive = eq and not line.lstrip().startswith("#") and (_secretish_key(key) or "PSK" in key.upper())
        out.append(f"{key}=<redacted>" if sensitive else line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def describe_plan(p: Plan, *, show_diff: bool = True) -> list[str]:
    """``describe`` with env files' secret lines redacted on both sides."""
    shown = replace(
        p,
        changes=[
            replace(ch, old=None if ch.old is None else _shown(ch.dest, ch.old), new=_shown(ch.dest, ch.new))
            for ch in p.changes
        ],
    )
    return describe(shown, show_diff=show_diff)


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
            same = have.mode == want_mode and have.owner == e["owner"]
            why = COMMENTS_ONLY if same and comments_only(have.text, new) else "changed"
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
        wanted = {e["dest"] for e in c.manifest["install"]} | set(c.manifest.get("secret_files") or {})
        had = {e["dest"] for e in before.get("install") or []} | set(before.get("secret_files") or {})
        # A feature the render dropped takes its files with it, credential files included: the
        # pushed secret is rebuilt from the credentials if the feature comes back.
        p.remove = sorted(had - wanted)
    for link, target in sorted(_timer_links(c).items()):
        if state.links.get(link) != target:
            p.links.append((link, target))
    for key, vol in sorted(storage_paths(c).items()):
        path = vol["path"]
        if vol.get("digitalocean") is not None:
            # A DigitalOcean volume is attached and mounted by `host create`. Making the directory
            # here would put its data on the root disk, so only say it isn't there.
            if not state.mounts.get(path, False):
                p.dir_problems.append(
                    f"{path} ({key}) is not a mount point: its DigitalOcean volume is not mounted here"
                )
        elif not state.dirs.get(path, False):
            p.make_dirs.append((path, 0o755, 0))
    for path, spec in sorted((c.manifest.get("secret_files") or {}).items()):
        have_mode = state.secret_files.get(path)
        if have_mode is None:
            p.secrets_missing.append(path)
        elif have_mode != int(spec["mode"], 8):
            p.secrets_missing.append(f"{path} (mode {have_mode:o}, want {spec['mode']})")
        elif spec.get("group") is not None and state.secret_owners.get(path) != f"0:{spec['group']}":
            # Root's file, in the group the unprivileged agent runs as (a number: the host needn't have it).
            have = state.secret_owners.get(path, "unknown")
            p.secrets_missing.append(f"{path} (owner {have}, want 0:{spec['group']})")
    return p


@dataclass
class Restarts:
    timers: list[str]
    reload: bool
    services: list[str] = field(default_factory=list)


def restarts_for(c: Committed, p: Plan) -> Restarts:
    """Timers whose unit file changed and that stay enabled restart (a one-shot service a timer
    starts is never restarted); systemd reloads when any unit file changed or went."""
    timers = set(c.manifest.get("timers") or [])
    changed = [ch for ch in p.changes if ch.restarts and ch.old is not None]
    enabled_now = {posixpath.basename(link) for link, _ in p.links}
    restart = sorted(
        {posixpath.basename(ch.dest) for ch in changed if posixpath.basename(ch.dest) in timers} - enabled_now
    )
    unit_files = [d for d in [ch.dest for ch in p.changes] + p.remove if d.startswith("/etc/systemd/system/")]
    changed_dests = {ch.dest for ch in changed}
    services = sorted(
        u
        for u, reads in (c.manifest.get("service_files") or {}).items()
        if u not in enabled_now and changed_dests & set(reads)
    )
    return Restarts(timers=restart, reload=bool(unit_files), services=services)


def restarts_blocked_by_secrets(c: Committed, p: Plan, r: Restarts) -> list[str]:
    """``unit: path`` for each service ``apply`` would restart that reads a secret file the host
    lacks (or has with the wrong mode or group). The restart would stop a working agent, so
    ``apply`` refuses until ``secrets push`` has written it."""
    bad = {m.split(" (", 1)[0] for m in p.secrets_missing}
    reads = c.manifest.get("service_files") or {}
    secrets = set(c.manifest.get("secret_files") or {})
    return [f"{u}: {path}" for u in r.services for path in sorted(bad & secrets & set(reads.get(u, [])))]


def apply_script(c: Committed, p: Plan, r: Restarts, *, restart: bool = True) -> str:
    q = shlex.quote
    lines = ["set -eu", "umask 022"]
    made: set[str] = set()
    for ch in p.changes:
        parent = posixpath.dirname(ch.dest)
        if parent not in made:
            made.add(parent)
            lines.append(f"[ -d {q(parent)} ] || install -d -m 0755 {q(parent)}")
        payload = base64.b64encode(ch.new.encode()).decode()
        lines += [
            f't=$(mktemp {q(ch.dest + ".dk-XXXXXX")})',
            f"printf %s {q(payload)} | base64 -d > \"$t\"",
            'chown root:root "$t"',
            f'chmod {ch.mode:o} "$t"',
            f'mv -f "$t" {q(ch.dest)}',
            f"restorecon {q(ch.dest)} 2>/dev/null || true",
        ]
    for path, mode, uid in p.make_dirs:
        lines.append(f"install -d -m {mode:o} -o {uid} -g {uid} {q(path)}")
    for dest in p.remove:
        if dest.endswith((".timer", ".service")) and dest.startswith("/etc/systemd/system/"):
            # A unit the render no longer has must stop too: removing the file leaves a running unit
            # (the Zabbix agent) alive until the next boot.
            lines.append(f"systemctl disable --now {q(posixpath.basename(dest))} 2>/dev/null || true")
        lines.append(f"rm -f {q(dest)}")
    if r.reload:
        lines.append("systemctl daemon-reload")
    for _link, target in p.links:
        lines.append(f"systemctl enable --now {q(posixpath.basename(target))}")
    if restart and (r.timers or r.services):
        lines.append("systemctl restart " + " ".join(q(t) for t in [*r.timers, *r.services]))
    return "\n".join(lines) + "\n"


def push_secret_files(
    host: ComposeHost, c: Committed, credentials: dict, *, dry_run: bool, restart: bool = False, env: dict | None = None
) -> int:
    """Write each secret file (root, 0600) from the credentials: an env file, or one of restic's
    files (the repository, the password, the AWS credentials file composed from the S3 keys, the
    region). Values are never printed. ``env``: the env's ``info.yaml`` ``env:`` block (the
    pgBackRest stanza falls back to it).

    ``restart``: also restart each service that reads a file it pushed (a timer reads its files on
    every run, so none needs it)."""
    from catalpa_tooling.compose_render.backups import secret_file_text

    q = shlex.quote
    lines = ["set -eu", "umask 077"]
    problems = []
    for dest, spec in sorted((c.manifest.get("secret_files") or {}).items()):
        text, errs = secret_file_text(spec, credentials, env)
        if errs:
            problems += [f"{dest}: {e}" for e in errs]
            continue
        if dry_run:
            print(f"dry-run: would write {dest} (mode {spec['mode']})", file=sys.stderr)
            continue
        payload = base64.b64encode(text.encode()).decode()
        lines += [
            # A directory of secret files (restic's) is root-only too; its files are 0600 anyway.
            f"install -d -m {spec.get('dir_mode', '0755')} {q(posixpath.dirname(dest))}"
            if spec.get("dir_mode")
            else f"[ -d {q(posixpath.dirname(dest))} ] || install -d -m 0755 {q(posixpath.dirname(dest))}",
            f't=$(mktemp {q(dest + ".dk-XXXXXX")})',
            f"printf %s {q(payload)} | base64 -d > \"$t\"",
            *([f'chown 0:{int(spec["group"])} "$t"'] if spec.get("group") is not None else []),
            f'chmod {spec["mode"]} "$t"',
            f'mv -f "$t" {q(dest)}',
            f"echo pushed {q(dest)}",
        ]
    if problems:
        for pr in problems:
            print(f"secrets push: {pr}", file=sys.stderr)
        return 1
    pushed = set(c.manifest.get("secret_files") or {})
    units = (
        sorted(u for u, reads in (c.manifest.get("service_files") or {}).items() if pushed & set(reads))
        if restart
        else []
    )
    if dry_run:
        for u in units:
            print(f"dry-run: would restart {u}", file=sys.stderr)
        return 0
    if units:
        lines.append("systemctl restart " + " ".join(q(u) for u in units))
    out = host.root_script("\n".join(lines) + "\n")
    for line in out.splitlines():
        if line.startswith("pushed "):
            print(f"  {line[len('pushed '):]}: pushed", file=sys.stderr)
    for u in units:
        print(f"  {u}: restarted", file=sys.stderr)
    return 0


def run_apply(
    c: Committed, host: ComposeHost, plan: Plan, lines: list[str], env_name: str,
    *, dry_run: bool, yes: bool, no_restart: bool,
) -> int:  # fmt: skip
    r = restarts_for(c, plan)
    for line in lines:
        print(line)
    sys.stdout.flush()
    if r.timers or r.services:
        verb = "Would restart (--no-restart: not restarted)" if no_restart else "Restarts"
        print(f"{verb}: {', '.join([*r.timers, *r.services])}", file=sys.stderr)
    if dry_run:
        print("dry-run: nothing changed.", file=sys.stderr)
        return 0
    if not yes:
        from catalpa_tooling.cli_confirm import confirm_yes_default_no

        if not confirm_yes_default_no(f"Apply this to {host.address} ({env_name})? [y/N]: "):
            print("Nothing changed.", file=sys.stderr)
            return 1
    host.root_script(apply_script(c, plan, r, restart=not no_restart))
    print(f"{host.address}: {len(plan.changes)} files installed, {len(plan.remove)} removed.", file=sys.stderr)
    return 0


__all__ = ["describe", "describe_plan"]
