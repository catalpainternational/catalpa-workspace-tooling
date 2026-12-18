"""One-key edits of a hand-written info.yaml keep every other byte (#323)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from catalpa_tooling.deploy_do_link import DOCKER_HOST_PATCH_REFUSED, patch_info_docker_host
from catalpa_tooling.yaml_text_edit import UnsupportedEdit, set_top_level_scalar

HAND_WRITTEN = """\
# Staging for the site.
description: staging   # shown in `dk info`

# docker_host is unset on purpose until `host create` runs.
env:
  # why: the project name differs from the dir
  compose_project_name: site-staging
  smtp_port: "587"
dns_origins:
  - www.example.org   # the old site
  - 'shop.example.org'
"""


def test_adding_docker_host_changes_only_the_added_line(tmp_path: Path) -> None:
    info = tmp_path / "info.yaml"
    info.write_text(HAND_WRITTEN, encoding="utf-8")
    assert patch_info_docker_host(info, "ssh://root@1.2.3.4") == 0
    assert info.read_text(encoding="utf-8") == HAND_WRITTEN + "docker_host: ssh://root@1.2.3.4\n"
    assert yaml.safe_load(info.read_text())["docker_host"] == "ssh://root@1.2.3.4"


def test_replacing_docker_host_keeps_comments_and_layout(tmp_path: Path) -> None:
    info = tmp_path / "info.yaml"
    before = HAND_WRITTEN + "docker_host: ssh://root@9.9.9.9   # the old droplet\nafter: 1\n"
    info.write_text(before, encoding="utf-8")
    assert patch_info_docker_host(info, "ssh://root@1.2.3.4") == 0
    assert info.read_text(encoding="utf-8") == before.replace("9.9.9.9   # the old droplet", "1.2.3.4  # the old droplet")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("docker_host:\nb: 1\n", "docker_host: ssh://u@h\nb: 1\n"),
        ("docker_host: ~\n", "docker_host: ssh://u@h\n"),
        ("docker_host: 'ssh://u@old' # q\n", "docker_host: ssh://u@h  # q\n"),
        ('docker_host: "a # not a comment"\n', "docker_host: ssh://u@h\n"),
        ("a: 1", "a: 1\ndocker_host: ssh://u@h\n"),
        ("", "docker_host: ssh://u@h\n"),
        ("docker_host: x\r\nb: 1\r\n", "docker_host: ssh://u@h\r\nb: 1\r\n"),
    ],
)
def test_set_top_level_scalar_cases(before: str, after: str) -> None:
    assert set_top_level_scalar(before, "docker_host", "ssh://u@h") == after


def test_only_a_top_level_key_is_touched() -> None:
    text = "env:\n  docker_host: nested\n"
    assert set_top_level_scalar(text, "docker_host", "x") == text + "docker_host: x\n"


@pytest.mark.parametrize("text", ["docker_host:\n  a: 1\n", "docker_host:\n- a\n", "docker_host: |\n  x\n"])
def test_a_block_value_is_refused_not_mangled(text: str, tmp_path: Path) -> None:
    with pytest.raises(UnsupportedEdit):
        set_top_level_scalar(text, "docker_host", "x")
    info = tmp_path / "info.yaml"
    info.write_text(text, encoding="utf-8")
    assert patch_info_docker_host(info, "ssh://u@h") == DOCKER_HOST_PATCH_REFUSED
    assert info.read_text(encoding="utf-8") == text


def test_a_value_that_needs_quoting_is_quoted() -> None:
    out = set_top_level_scalar("a: 1\n", "k", "yes")
    assert yaml.safe_load(out)["k"] == "yes"


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("docker_host: a\nb: 1\ndocker_host: b\n", "2 times"),  # the last would win
        ("docker_host: ssh://a\n  b\n", "several lines"),  # a multi-line plain scalar
        ("docker_host: [a,\n  b]\n", "several lines"),  # a multi-line flow list
        ("docker_host: 'a\n  b'\n", "several lines"),
        ("a: 1\n---\nb: 2\n", "several YAML documents"),
        ("a: 1\n...\n", "several YAML documents"),
        ("\ufeffdocker_host: x\n", "byte order mark"),
        ("a: [unclosed\n", "not valid YAML"),
        ("- a\n- b\n", "not a mapping"),
    ],
)
def test_unsafe_files_are_refused_with_the_reason_and_left_alone(text: str, why: str, tmp_path: Path, capsys) -> None:
    with pytest.raises(UnsupportedEdit, match=why):
        set_top_level_scalar(text, "docker_host", "ssh://u@h")
    info = tmp_path / "info.yaml"
    info.write_bytes(text.encode("utf-8"))
    assert patch_info_docker_host(info, "ssh://u@h") == DOCKER_HOST_PATCH_REFUSED
    assert info.read_bytes() == text.encode("utf-8")
    err = capsys.readouterr().err
    assert why in err and "ssh://u@h" in err


def test_a_leading_document_start_marker_is_fine() -> None:
    assert set_top_level_scalar("---\na: 1\n", "k", "v") == "---\na: 1\nk: v\n"


def test_crlf_files_keep_their_line_endings(tmp_path: Path) -> None:
    info = tmp_path / "info.yaml"
    info.write_bytes(b"# c\r\ndocker_host: ssh://old   # keep\r\nb: 1\r\n")
    assert patch_info_docker_host(info, "ssh://root@1.2.3.4") == 0
    assert info.read_bytes() == b"# c\r\ndocker_host: ssh://root@1.2.3.4  # keep\r\nb: 1\r\n"
    info.write_bytes(b"a: 1\r\n")
    assert patch_info_docker_host(info, "ssh://root@1.2.3.4") == 0
    assert info.read_bytes() == b"a: 1\r\ndocker_host: ssh://root@1.2.3.4\r\n"


def test_file_mode_is_kept_by_the_atomic_write(tmp_path: Path) -> None:
    info = tmp_path / "info.yaml"
    info.write_text("a: 1\n")
    info.chmod(0o640)
    assert patch_info_docker_host(info, "ssh://u@h") == 0
    assert info.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["info.yaml"]  # no temp file left


def test_host_create_does_not_suggest_host_write_when_the_patch_was_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The recovery text must not say `host --write`, which would refuse again."""
    from catalpa_tooling import deploy_do_link as d

    monkeypatch.setattr(d, "cmd_env_host", lambda *a, **k: d.DOCKER_HOST_PATCH_REFUSED)
    monkeypatch.setattr(d, "find_droplet_for_link", lambda *a, **k: None)
    # a droplet is looked up after the patch: stop there, the recovery text is what's tested
    d._print_host_provisioning_recovery("prod", docker_host_refused=True)
    err = capsys.readouterr().err
    assert "docker_host is not set" in err and "by hand" in err
    assert "dk prod host --write\n" not in err.replace("`host --write`", "")


def test_finish_provisioning_reports_a_refused_patch_as_docker_host_not_known_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from catalpa_tooling import deploy_do_link as d

    droplet = {"id": 1, "name": "x", "networks": {"v4": [{"type": "public", "ip_address": "1.2.3.4"}]}}
    monkeypatch.setattr(d, "cmd_env_host", lambda *a, **k: d.DOCKER_HOST_PATCH_REFUSED)
    monkeypatch.setattr(d, "load_env_info", lambda *a, **k: (tmp_path / "info.yaml", {"digitalocean": {"firewall": False}}))
    monkeypatch.setattr(d, "find_droplet_for_link", lambda *a, **k: droplet)
    monkeypatch.setattr(d, "_run_host_dns_checks", lambda *a, **k: 0)
    monkeypatch.setattr("catalpa_tooling.doctl_domains.sync_host_dns", lambda *a, **k: 0)
    from types import SimpleNamespace

    config = SimpleNamespace(meta=SimpleNamespace(name="x"), digitalocean=None)
    rc = d._finish_host_provisioning(config, "prod", context=None)  # type: ignore[arg-type]
    err = capsys.readouterr().err
    assert rc == d.DOCKER_HOST_PATCH_REFUSED
    assert "docker_host is not set in info.yaml" in err and "Droplet and docker_host are ready" not in err
    assert "dk prod host --write" not in err.replace("`host --write` would refuse again", "")
