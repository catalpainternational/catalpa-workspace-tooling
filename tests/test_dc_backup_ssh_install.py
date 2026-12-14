"""install_files_via_ssh stages secret files locally; they must be 0600 from creation."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from catalpa_tooling.dc_backup import ssh_install


def test_staged_files_are_0600_even_with_a_permissive_umask(monkeypatch) -> None:
    staged: dict[str, tuple[int, str]] = {}

    def fake_run(cmd, **_kwargs):
        if cmd and cmd[0] == "scp":
            for arg in cmd:
                p = Path(arg)
                if p.is_absolute() and p.exists():
                    staged[p.name] = (stat.S_IMODE(p.stat().st_mode), p.read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(ssh_install, "run_cmd", fake_run)
    monkeypatch.setattr(
        "catalpa_tooling.ssh_known_hosts.ensure_ssh_known_host_for_docker_host", lambda _dh: 0
    )
    created: list[tuple[str, int]] = []
    real_open = os.open

    def spy_open(path, flags, mode=0o777, **kw):
        if Path(path).name in ("a.env", "b.pem"):  # not the temp dir tempfile makes
            created.append((Path(path).name, mode))
        return real_open(path, flags, mode, **kw)

    monkeypatch.setattr(os, "open", spy_open)  # os itself: code that never calls os.open fails the assertion below
    old_umask = os.umask(0)  # the worst case: nothing masked off
    try:
        rc = ssh_install.install_files_via_ssh(
            "root@host", "/etc/x", [("a.env", "SECRET=1\n", 0o640), ("b.pem", "KEY\n", 0o600)], dry_run=False
        )
    finally:
        os.umask(old_umask)

    assert rc == 0
    # Created with 0600 (the file never exists with wider bits), not written and chmod'ed after.
    assert created == [("a.env", 0o600), ("b.pem", 0o600)]
    assert staged == {"a.env": (0o600, "SECRET=1\n"), "b.pem": (0o600, "KEY\n")}
