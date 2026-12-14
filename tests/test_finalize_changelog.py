"""``scripts/finalize-changelog.sh``: assemble changelog.d/ fragments into CHANGELOG.md."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "finalize-changelog.sh"

BASE = """# Changelog

## Unreleased

Pending entries live in changelog.d/.

## 2.0.0

- Old entry.
"""


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "README.md").write_text("# readme\n")
    (tmp_path / "CHANGELOG.md").write_text(BASE)
    return tmp_path


def frag(proj: Path, name: str, text: str) -> None:
    (proj / "changelog.d" / name).write_text(text)


def run(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "CHANGELOG": str(proj / "CHANGELOG.md"),
        "CHANGELOG_D": str(proj / "changelog.d"),
    }
    return subprocess.run(
        [shutil.which("bash") or "bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_assembles_in_order_and_deletes(proj: Path) -> None:
    frag(proj, "100-late.md", "- Late (#100).\n")
    frag(proj, "99-early.md", "- Early,\n  multi-line (#99).\n")
    frag(proj, "docs-note.md", "- Unnumbered (no issue).\n")
    frag(proj, "breaking-300-big.md", "- BREAKING thing (#300).\n")
    r = run(proj, "2.1.0", "--write")
    assert r.returncode == 0, r.stderr
    text = (proj / "CHANGELOG.md").read_text()
    assert text == (
        "# Changelog\n\n## Unreleased\n\nPending entries live in changelog.d/.\n\n"
        "## 2.1.0\n\n"
        "- BREAKING thing (#300).\n- Early,\n  multi-line (#99).\n- Late (#100).\n"
        "- Unnumbered (no issue).\n\n"
        "## 2.0.0\n\n- Old entry.\n"
    )
    assert sorted(p.name for p in (proj / "changelog.d").iterdir()) == ["README.md"]


def test_dry_run_prints_section_and_changes_nothing(proj: Path) -> None:
    frag(proj, "1-a.md", "- A (#1).\n")
    r = run(proj, "v2.1.0")
    assert r.returncode == 0
    assert r.stdout.startswith("## 2.1.0\n\n- A (#1).")
    assert (proj / "CHANGELOG.md").read_text() == BASE
    assert (proj / "changelog.d" / "1-a.md").exists()


def test_no_fragments_still_works_and_says_so(proj: Path) -> None:
    r = run(proj, "2.1.0", "--write")
    assert r.returncode == 0
    assert "No fragments" in r.stderr
    assert "## 2.1.0\n\nNo user-facing changes.\n\n## 2.0.0" in (proj / "CHANGELOG.md").read_text()


def test_non_md_file_is_ignored_with_note(proj: Path) -> None:
    frag(proj, "1-a.md", "- A (#1).\n")
    frag(proj, "notes.txt", "scratch")
    r = run(proj, "2.1.0", "--write")
    assert r.returncode == 0
    assert "Ignoring notes.txt" in r.stderr
    assert (proj / "changelog.d" / "notes.txt").exists()


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("Bad Name.md", "- x\n", "Bad fragment name"),
        ("12-ok.md", "no bullet\n", "must start with '- '"),
        ("13-empty.md", "", "must start with '- '"),
    ],
)
def test_malformed_fragment_stops_and_writes_nothing(
    proj: Path, name: str, text: str, message: str
) -> None:
    frag(proj, "1-good.md", "- Good (#1).\n")
    frag(proj, name, text)
    r = run(proj, "2.1.0", "--write")
    assert r.returncode == 1
    assert message in r.stderr and name in r.stderr
    assert (proj / "CHANGELOG.md").read_text() == BASE
    assert (proj / "changelog.d" / "1-good.md").exists()


def test_refuses_bullets_left_under_unreleased(proj: Path) -> None:
    (proj / "CHANGELOG.md").write_text(BASE.replace("changelog.d/.\n", "changelog.d/.\n\n- stray\n"))
    r = run(proj, "2.1.0", "--write")
    assert r.returncode == 1
    assert "Move each into changelog.d/" in r.stderr


def test_refuses_existing_version_and_bad_version(proj: Path) -> None:
    assert run(proj, "2.0.0").returncode == 1
    assert run(proj, "2.1.0-rc.1").returncode == 1


def test_repo_changelog_fragments_are_valid() -> None:
    """The real changelog.d/ must assemble (dry run) so a bad fragment fails in CI, not at release."""
    root = SCRIPT.parent.parent
    r = subprocess.run(
        [shutil.which("bash") or "bash", str(SCRIPT), "99.0.0"],
        capture_output=True,
        text=True,
        cwd=root,
    )
    assert r.returncode == 0, r.stderr
