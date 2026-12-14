"""One-key edits of a hand-written info.yaml keep every other byte (#323)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from catalpa_tooling.deploy_do_link import patch_info_docker_host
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
    assert patch_info_docker_host(info, "ssh://u@h") == 1
    assert info.read_text(encoding="utf-8") == text


def test_a_value_that_needs_quoting_is_quoted() -> None:
    out = set_top_level_scalar("a: 1\n", "k", "yes")
    assert yaml.safe_load(out)["k"] == "yes"
