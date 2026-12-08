"""SSH connection reuse for rendered hosts (``ssh_reuse.py``)."""

from __future__ import annotations

import stat

import shutil
import tempfile
from pathlib import Path

import pytest

from catalpa_tooling import ssh_reuse
from catalpa_tooling.fcos import host as h


@pytest.fixture
def tmp_path():
    """A short directory: pytest's own is too long for a socket path under it (see the last test)."""
    d = Path(tempfile.mkdtemp(prefix="dkssh", dir="/tmp"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_on_by_default_with_a_private_socket_dir(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    argv = h.Host("203.0.113.9")._argv("deploy", "true")
    d = tmp_path / ".ssh" / "dk-control"
    assert argv[:9] == [
        "ssh", "-o", "BatchMode=yes",
        "-o", "ControlMaster=auto", "-o", f"ControlPath={d}/%C", "-o", "ControlPersist=60",
    ]  # fmt: skip
    assert argv[-2:] == ["deploy@203.0.113.9", "true"]
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_dk_ssh_reuse_0_turns_it_off(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for value in ("0", "false", "no", "off"):
        monkeypatch.setenv(ssh_reuse.ENV, value)
        assert ssh_reuse.reuse_options() == []
    assert h.Host("x")._argv("deploy", "true") == ["ssh", "-o", "BatchMode=yes", "deploy@x", "true"]
    assert not (tmp_path / ".ssh").exists()


def test_a_directory_it_cant_make_means_no_reuse(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").write_text("not a directory")
    assert ssh_reuse.reuse_options() == []


# --- docker's ssh:// connections (vk-2628) -----------------------------------------------


def _fake_ssh_on_path(tmp_path, monkeypatch):
    """A fake ``ssh`` that prints its argv, alone on PATH with /bin for the shim's ``sh``."""
    bin_dir = tmp_path / "realbin"
    bin_dir.mkdir()
    fake = bin_dir / "ssh"
    fake.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return fake


def test_docker_ssh_goes_through_one_shared_connection(tmp_path, monkeypatch) -> None:
    """Docker runs `ssh` from PATH per connection; after this it runs dk's, with ControlMaster."""
    import shutil
    import subprocess

    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    fake = _fake_ssh_on_path(tmp_path, monkeypatch)

    assert ssh_reuse.share_docker_ssh_connections("ssh://deploy@203.0.113.9") is True

    found = shutil.which("ssh")
    d = tmp_path / ".ssh" / "dk-control"
    assert found == str(d / "bin" / "ssh")
    # What docker's helper runs: ssh -- host docker system dial-stdio
    out = subprocess.run(
        [found, "--", "deploy@203.0.113.9", "docker", "system", "dial-stdio"],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()  # fmt: skip
    assert out == [
        "-o", "ControlMaster=auto", "-o", f"ControlPath={d}/%C", "-o", "ControlPersist=60",
        "--", "deploy@203.0.113.9", "docker", "system", "dial-stdio",
    ]  # fmt: skip
    assert str(fake) in (d / "bin" / "ssh").read_text()


def test_sharing_twice_puts_the_shim_on_path_once(tmp_path, monkeypatch) -> None:
    import os

    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    _fake_ssh_on_path(tmp_path, monkeypatch)
    ssh_reuse.share_docker_ssh_connections("ssh://a")
    first = os.environ["PATH"]
    ssh_reuse.share_docker_ssh_connections("ssh://b")
    assert os.environ["PATH"] == first
    # The real ssh is still the one the shim calls, not itself.
    shim = tmp_path / ".ssh" / "dk-control" / "bin" / "ssh"
    assert str(shim) not in shim.read_text().split("exec ", 1)[1]


def test_no_shim_for_a_local_engine_or_when_turned_off(tmp_path, monkeypatch) -> None:
    import os

    monkeypatch.setenv("HOME", str(tmp_path))
    _fake_ssh_on_path(tmp_path, monkeypatch)
    before = os.environ["PATH"]
    monkeypatch.delenv(ssh_reuse.ENV)
    assert ssh_reuse.share_docker_ssh_connections("") is False
    assert ssh_reuse.share_docker_ssh_connections("unix:///var/run/docker.sock") is False
    monkeypatch.setenv(ssh_reuse.ENV, "0")
    assert ssh_reuse.share_docker_ssh_connections("ssh://deploy@x") is False
    assert os.environ["PATH"] == before


def test_a_symlinked_home_never_makes_the_shim_call_itself(tmp_path, monkeypatch) -> None:
    """Silverblue's /home -> /var/home: PATH can hold the shim dir under a second spelling."""
    import os
    import subprocess

    monkeypatch.delenv(ssh_reuse.ENV)
    real_home = tmp_path / "var-home"
    real_home.mkdir()
    link_home = tmp_path / "home"
    link_home.symlink_to(real_home)
    fake = _fake_ssh_on_path(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(real_home))
    assert ssh_reuse.share_docker_ssh_connections("ssh://a")
    # A child dk whose PATH spells the shim dir through the symlink, while HOME is the real one.
    linked = os.environ["PATH"].replace(str(real_home), str(link_home))
    monkeypatch.setenv("PATH", linked)
    assert ssh_reuse.share_docker_ssh_connections("ssh://a")
    shim = real_home / ".ssh" / "dk-control" / "bin" / "ssh"
    assert str(fake) in shim.read_text()
    out = subprocess.run([str(shim), "host"], capture_output=True, text=True, timeout=10)
    assert out.stdout.splitlines()[-1] == "host"


def test_no_ssh_installed_means_no_shim(tmp_path, monkeypatch) -> None:
    import os

    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert ssh_reuse.share_docker_ssh_connections("ssh://deploy@x") is False
    assert os.environ["PATH"] == str(empty)
    assert not (tmp_path / ".ssh" / "dk-control" / "bin" / "ssh").exists()


def test_a_moved_ssh_rewrites_the_shim(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    shim = tmp_path / ".ssh" / "dk-control" / "bin" / "ssh"
    shim.parent.mkdir(parents=True)
    shim.write_text("#!/bin/sh\nexec /old/place/ssh \"$@\"\n")
    fake = _fake_ssh_on_path(tmp_path, monkeypatch)
    assert ssh_reuse.share_docker_ssh_connections("ssh://deploy@x")
    assert str(fake) in shim.read_text()
    assert "/old/place" not in shim.read_text()


def test_a_link_to_the_shim_elsewhere_on_path_is_not_taken_for_ssh(tmp_path, monkeypatch) -> None:
    import os

    monkeypatch.delenv(ssh_reuse.ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    _fake_ssh_on_path(tmp_path, monkeypatch)
    assert ssh_reuse.share_docker_ssh_connections("ssh://a")
    shim = tmp_path / ".ssh" / "dk-control" / "bin" / "ssh"
    before = shim.read_text()
    other = tmp_path / "other"
    other.mkdir()
    (other / "ssh").symlink_to(shim)
    monkeypatch.setenv("PATH", f"{other}:{os.environ['PATH']}")
    assert ssh_reuse.share_docker_ssh_connections("ssh://a") is False
    assert shim.read_text() == before


def test_a_home_too_long_for_the_socket_means_no_reuse(tmp_path, monkeypatch) -> None:
    """ssh exits 255 on a ControlPath too long for a Unix socket (observed, OpenSSH 10.6), so no reuse."""
    monkeypatch.delenv(ssh_reuse.ENV)
    long_home = tmp_path / ("h" * 60)
    long_home.mkdir()
    monkeypatch.setenv("HOME", str(long_home))
    _fake_ssh_on_path(tmp_path, monkeypatch)
    assert ssh_reuse.reuse_options() == []
    assert ssh_reuse.share_docker_ssh_connections("ssh://deploy@x") is False


def test_the_socket_path_cut_off_is_exact(tmp_path, monkeypatch) -> None:
    """dir + "/" + 40-character %C + 17-character suffix must stay under 104 bytes."""
    import os

    monkeypatch.delenv(ssh_reuse.ENV)

    def home_of_length(n: int):
        base = str(tmp_path) + "/"
        home = tmp_path / ("h" * (n - len(base)))
        home.mkdir(exist_ok=True)
        monkeypatch.setenv("HOME", str(home))
        assert len(os.fsencode(home)) == n

    tail = len("/.ssh/dk-control") + 1 + 40 + 17
    home_of_length(ssh_reuse.SOCKET_PATH_MAX - 1 - tail)
    assert ssh_reuse.reuse_options() != []
    home_of_length(ssh_reuse.SOCKET_PATH_MAX - tail)
    assert ssh_reuse.reuse_options() == []
