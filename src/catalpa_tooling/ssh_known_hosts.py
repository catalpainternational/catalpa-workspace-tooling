"""Register deploy-host SSH keys in OpenSSH known_hosts (for DOCKER_HOST=ssh:// and BatchMode ssh)."""

from __future__ import annotations

import os
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from catalpa_tooling.dns_resolve import _docker_host_hostname
from catalpa_tooling.run_cmd import run as run_cmd

DEFAULT_SSH_READY_TIMEOUT_SECONDS = 120
DEFAULT_SSH_READY_POLL_INTERVAL = 3


def known_hosts_path() -> Path:
    """Path to the known_hosts file (``SSH_KNOWN_HOSTS`` or ``~/.ssh/known_hosts``)."""
    raw = (os.environ.get("SSH_KNOWN_HOSTS") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".ssh" / "known_hosts"


def host_and_port_from_ssh_target(ssh_target: str) -> tuple[str, int]:
    """Parse ``user@host``, ``host``, or ``user@host:port`` into ``(hostname, port)``."""
    raw = (ssh_target or "").strip()
    if not raw:
        raise ValueError("empty SSH target")
    host_part = raw.split("@", 1)[-1] if "@" in raw else raw
    if host_part.startswith("[") and "]:" in host_part:
        host = host_part[1 : host_part.index("]")]
        port = int(host_part.split("]:", 1)[1])
    elif ":" in host_part:
        host, port_s = host_part.rsplit(":", 1)
        try:
            port = int(port_s)
        except ValueError:
            host = host_part
            port = 22
    else:
        host = host_part
        port = 22
    host = host.strip()
    if not host:
        raise ValueError(f"invalid SSH target: {ssh_target!r}")
    return host, port


def ssh_host_from_docker_host(docker_host: str) -> str | None:
    """Return hostname or IP for SSH, or None if ``docker_host`` is not an SSH remote."""
    raw = (docker_host or "").strip()
    if not raw:
        return None
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme and parsed.scheme != "ssh":
            return None
    host = _docker_host_hostname(raw)
    return host or None


def _ssh_port_from_docker_host(docker_host: str) -> int:
    raw = (docker_host or "").strip()
    if not raw:
        return 22
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme == "ssh" and parsed.port:
            return int(parsed.port)
    if "@" in raw and ":" in raw.split("@", 1)[1]:
        tail = raw.split("@", 1)[1]
        if tail.startswith("[") and "]:" in tail:
            port_s = tail.split("]:", 1)[1]
        elif ":" in tail and not tail.startswith("["):
            port_s = tail.rsplit(":", 1)[1]
        else:
            return 22
        try:
            return int(port_s)
        except ValueError:
            return 22
    return 22


def host_in_known_hosts(host: str, path: Path | None = None) -> bool:
    """True if ``ssh-keygen -F host`` finds an entry in known_hosts."""
    h = (host or "").strip()
    if not h:
        return False
    kh = path or known_hosts_path()
    r = run_cmd(
        ["ssh-keygen", "-F", h, "-f", str(kh)],
        check=False,
        capture_output=True,
        print_cmd=False,
    )
    return r.returncode == 0


def remove_known_host(host: str, path: Path | None = None, *, dry_run: bool = False) -> int:
    """``ssh-keygen -R host``: forget a host's key (a rebuilt host has a new one). A no-op when
    there is no entry."""
    h = (host or "").strip()
    kh = path or known_hosts_path()
    if not h or not kh.is_file() or not host_in_known_hosts(h, kh):
        return 0
    if dry_run:
        print(f"dry-run: would run ssh-keygen -R {h} -f {kh}", file=sys.stderr)
        return 0
    r = run_cmd(["ssh-keygen", "-R", h, "-f", str(kh)], check=False, capture_output=True, print_cmd=False)
    if r.returncode == 0:
        print(f"Removed {h} from {kh}", file=sys.stderr)
    return r.returncode


def _known_hosts_name(host: str, port: int) -> str:
    return host if port == 22 else f"[{host}]:{port}"


def alias_known_host(name: str, ip: str, *, port: int = 22, path: Path | None = None) -> int:
    """Give ``name`` the keys known_hosts has for ``ip``, replacing what ``name`` had.

    For a new droplet: dk records its keys under the IP it connects to, but later commands reach it
    by ``docker_host``'s name, whose entry may still hold an earlier host's keys (one not destroyed
    through dk). Copying the IP's keys, rather than scanning the name, doesn't depend on DNS having
    caught up. Returns 1 when the IP has no keys to copy."""
    n, a = (name or "").strip(), (ip or "").strip()
    if not n or not a or n == a:
        return 0
    kh = path or known_hosts_path()
    r = run_cmd(
        ["ssh-keygen", "-F", _known_hosts_name(a, port), "-f", str(kh)],
        check=False, capture_output=True, text=True, print_cmd=False,
    )  # fmt: skip
    keys = [
        " ".join(parts[1:3])
        for ln in (r.stdout or "").splitlines()
        if ln.strip() and not ln.startswith("#") and len(parts := ln.split()) >= 3
    ]
    if r.returncode != 0 or not keys:
        return 1
    alias = _known_hosts_name(n, port)
    if host_in_known_hosts(alias, kh):
        run_cmd(["ssh-keygen", "-R", alias, "-f", str(kh)], check=False, capture_output=True, print_cmd=False)
        print(f"Replaced the host key for {n!r} in {kh} with {a}'s (the new host)", file=sys.stderr)
    else:
        print(f"Registered {a}'s host key for {n!r} in {kh}", file=sys.stderr)
    with open(kh, "a", encoding="utf-8") as f:
        f.writelines(f"{alias} {k}\n" for k in dict.fromkeys(keys))
    return 0


def _ssh_port_open(host: str, port: int, *, timeout: float = 2.0) -> bool:
    """True if TCP connect to ``(host, port)`` succeeds."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_ssh_keyscan(host: str, port: int):
    """Run a single ``ssh-keyscan`` attempt."""
    return run_cmd(
        ["ssh-keyscan", "-p", str(port), "-H", host],
        check=False,
        capture_output=True,
        text=True,
        print_cmd=False,
    )


def _print_ssh_keyscan_failure(
    host: str,
    port: int,
    err: str,
    *,
    recovery_env_name: str | None = None,
    timed_out: bool = False,
    coreos_droplet: str | None = None,
    context: str | None = None,
) -> None:
    print(
        f"ssh-keyscan failed for {host!r} (port {port}): {err}",
        file=sys.stderr,
    )
    if timed_out:
        print(
            f"SSH on {host!r} was not ready within the wait window "
            "(new droplets often need a minute after DigitalOcean reports active).",
            file=sys.stderr,
        )
    else:
        print(
            "Ensure the host is reachable and openssh-client (ssh-keyscan) is installed.",
            file=sys.stderr,
        )
    if coreos_droplet and timed_out:
        # A Fedora CoreOS droplet that never answered. The wait is short, so don't call it dead yet.
        flag = f" --context {context}" if context else ""
        env = recovery_env_name or "<env>"
        print(
            f"Fedora CoreOS droplet {coreos_droplet!r} did not answer SSH within the wait, which is "
            "only a couple of minutes. First check that the cloud firewall allows SSH in (dk-<droplet>) "
            "and wait a little longer: a healthy first boot can be slow. If it still never answers, it "
            "most likely failed its first boot (https://github.com/coreos/ignition/issues/2314: some "
            "images or sizes never get network on DigitalOcean); look at its console in the "
            "DigitalOcean control panel. To recreate it, perhaps on another FCOS image version or "
            f"size: destroy DELETES the droplet {coreos_droplet!r} (--keep-volumes keeps its data volume):",
            file=sys.stderr,
        )
        print(
            f"  dk {env} host destroy --keep-volumes{flag} && dk {env} host create{flag}",
            file=sys.stderr,
        )
        return
    print("SSH may still be starting on the new droplet. Retry:", file=sys.stderr)
    if recovery_env_name:
        print(f"  dk {recovery_env_name} host --write", file=sys.stderr)
    print(f"  ssh-keyscan -H -p {port} {host}", file=sys.stderr)


def ensure_known_host(
    host: str,
    *,
    port: int = 22,
    dry_run: bool = False,
    known_hosts: Path | None = None,
    timeout_seconds: int = DEFAULT_SSH_READY_TIMEOUT_SECONDS,
    poll_interval: int = DEFAULT_SSH_READY_POLL_INTERVAL,
    recovery_env_name: str | None = None,
    coreos_droplet: str | None = None,
    context: str | None = None,
) -> int:
    """Append ``host`` keys via ``ssh-keyscan`` if not already in known_hosts. Returns 0 on success.

    ``coreos_droplet``: the name of the Fedora CoreOS droplet being waited for, so a wait that
    runs out is reported as a possible failed first boot, with recreate commands carrying
    ``context``."""
    h = (host or "").strip()
    if not h:
        return 0
    kh = known_hosts or known_hosts_path()
    if host_in_known_hosts(h, kh):
        return 0

    if dry_run:
        print(
            f"dry-run: would register SSH host key for {h!r} (port {port}) in {kh}",
            file=sys.stderr,
        )
        return 0

    kh.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    deadline = time.monotonic() + timeout_seconds
    last_err = ""
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        if not _ssh_port_open(h, port):
            last_err = f"port {port} not accepting connections yet"
            time.sleep(poll_interval)
            continue

        scan = _run_ssh_keyscan(h, port)
        if scan.returncode == 0:
            lines = [
                ln
                for ln in (scan.stdout or "").splitlines()
                if ln.strip() and not ln.startswith("#")
            ]
            if lines:
                with open(kh, "a", encoding="utf-8") as f:
                    if kh.exists() and kh.stat().st_size > 0:
                        f.write("\n")
                    f.write("\n".join(lines))
                    f.write("\n")
                try:
                    kh.chmod(0o644)
                except OSError:
                    pass
                print(f"Registered SSH host key for {h!r} in {kh}", file=sys.stderr)
                return 0
            last_err = "ssh-keyscan returned no keys"
        else:
            last_err = (scan.stderr or scan.stdout or "").strip() or f"exit {scan.returncode}"

        if attempt == 1:
            print(
                f"Waiting for SSH on {h!r} (port {port}, up to {timeout_seconds}s)…",
                file=sys.stderr,
            )
        time.sleep(poll_interval)

    _print_ssh_keyscan_failure(
        h,
        port,
        last_err or "timed out",
        recovery_env_name=recovery_env_name,
        timed_out=True,
        coreos_droplet=coreos_droplet,
        context=context,
    )
    return 1


def ensure_ssh_known_host_for_docker_host(
    docker_host: str,
    *,
    dry_run: bool = False,
    known_hosts: Path | None = None,
    timeout_seconds: int = DEFAULT_SSH_READY_TIMEOUT_SECONDS,
    poll_interval: int = DEFAULT_SSH_READY_POLL_INTERVAL,
    recovery_env_name: str | None = None,
) -> int:
    """Ensure OpenSSH knows the host in ``docker_host`` (``ssh://…`` only)."""
    host = ssh_host_from_docker_host(docker_host)
    if not host:
        return 0
    port = _ssh_port_from_docker_host(docker_host)
    return ensure_known_host(
        host,
        port=port,
        dry_run=dry_run,
        known_hosts=known_hosts,
        timeout_seconds=timeout_seconds,
        poll_interval=poll_interval,
        recovery_env_name=recovery_env_name,
    )


def ensure_ssh_known_host_for_ssh_target(
    ssh_target: str,
    *,
    dry_run: bool = False,
    known_hosts: Path | None = None,
    timeout_seconds: int = DEFAULT_SSH_READY_TIMEOUT_SECONDS,
    poll_interval: int = DEFAULT_SSH_READY_POLL_INTERVAL,
    recovery_env_name: str | None = None,
) -> int:
    """Ensure OpenSSH knows the host in ``user@host`` (``native fetch``, rsync, etc.)."""
    try:
        host, port = host_and_port_from_ssh_target(ssh_target)
    except ValueError:
        return 0
    return ensure_known_host(
        host,
        port=port,
        dry_run=dry_run,
        known_hosts=known_hosts,
        timeout_seconds=timeout_seconds,
        poll_interval=poll_interval,
        recovery_env_name=recovery_env_name,
    )


_SSH_HOST_KEY_HINT = (
    "SSH host key verification failed. The tooling normally registers deploy hosts "
    "automatically; if this persists, run:\n"
    "  ssh-keyscan -H HOST >> ~/.ssh/known_hosts\n"
    "or connect once manually: ssh USER@HOST"
)


def print_ssh_host_key_hint(*, ssh_target: str | None = None) -> None:
    """Print recovery steps after a host-key verification failure."""
    print(_SSH_HOST_KEY_HINT, file=sys.stderr)
    if ssh_target:
        try:
            host, port = host_and_port_from_ssh_target(ssh_target)
        except ValueError:
            return
        port_flag = f" -p {port}" if port != 22 else ""
        print(f"  ssh-keyscan -H{port_flag} {host}", file=sys.stderr)


def is_ssh_host_key_verification_error(text: str) -> bool:
    """True when OpenSSH output indicates a missing or changed host key."""
    lower = (text or "").lower()
    return (
        "host key verification failed" in lower
        or "no ssh host key" in lower
        or "remote host identification has changed" in lower
    )
