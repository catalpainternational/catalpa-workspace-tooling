"""Tests for setup-agents / agents_setup."""

from __future__ import annotations

import json
import os
from importlib.resources import files
from pathlib import Path

import pytest

from catalpa_tooling.agents_setup import (
    CLAUDE_WORKTREE_HOOKS,
    MANAGED_MARKER,
    apply_remove,
    apply_setup,
    DUMP_SUFFIX_PATTERNS,
    claude_deny_rules,
    cursor_rule_to_claude,
    dump_patterns,
    inspect_status,
    plan_remove,
    plan_setup,
    with_marker,
)
from catalpa_tooling.config import ProjectConfigError, load_project_config


def _write_repo(repo: Path, *, agents: str = "", paths: str = "") -> None:
    (repo / "pyproject.toml").write_text("[project]\nname = 'test'\n", encoding="utf-8")
    (repo / "tooling.yaml").write_text(
        """
project:
  name: test-agents
  root_marker: pyproject.toml
paths:
  backend: .
  frontend: .
  scripts: scripts
  env_local: .env.local
  email_backend_dir: var/email
  fetch_db_dump: docker/postgres/dumps/db.custom
  deploy:
    envs_dir: docker/envs
    images_config: docker/images.yaml
    default_compose: compose.yaml
    dev_compose: compose.dev.yaml
"""
        + paths
        + agents,
        encoding="utf-8",
    )


def test_default_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    assert (tmp_path / ".cursorignore").is_file()
    assert (tmp_path / ".cursor/rules/secrets-and-agents.mdc").is_file()
    assert (tmp_path / ".cursor/rules/remote-environments.mdc").is_file()
    assert not (tmp_path / ".cursor/rules/worktrees.mdc").exists()
    skill = tmp_path / ".claude/skills/dk-stack/SKILL.md"
    assert skill.is_file()
    link = tmp_path / ".cursor/skills/dk-stack"
    assert link.is_symlink()
    assert os.readlink(link) == "../../.claude/skills/dk-stack"
    assert (link / "SKILL.md").read_text(encoding="utf-8") == skill.read_text(encoding="utf-8")
    assert inspect_status().ready


def test_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    assert plan_setup().empty


def test_marker_follows_frontmatter() -> None:
    text = "---\nname: x\ndescription: y\n---\n\n# Body\n"
    marked = with_marker(text, name="SKILL.md")
    assert marked.startswith("---\nname: x\ndescription: y\n---\n")
    assert f"<!-- {MANAGED_MARKER}" in marked
    assert marked.endswith("# Body\n")

    assert with_marker("a\n", name="cursorignore").startswith(f"# {MANAGED_MARKER}")


def test_optional_rules_and_no_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [worktrees]\n  skills: []\n")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    assert (tmp_path / ".cursor/rules/worktrees.mdc").is_file()
    assert (tmp_path / ".claude/rules/worktrees.md").is_file()
    assert not (tmp_path / ".claude/skills").exists()
    assert not (tmp_path / ".cursor/skills").exists()


def test_unknown_names_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [nope]\n")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ProjectConfigError, match="agents.rules: unknown nope"):
        plan_setup()


def test_deselected_optional_files_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [worktrees]\n")
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())

    _write_repo(tmp_path, agents="agents:\n  skills: []\n")
    plan = plan_setup()
    apply_setup(plan)

    assert not (tmp_path / ".cursor/rules/worktrees.mdc").exists()
    assert not (tmp_path / ".claude/rules/worktrees.md").exists()
    assert not (tmp_path / ".cursor/skills/dk-stack").is_symlink()
    assert not (tmp_path / ".claude/skills").exists()
    assert (tmp_path / ".cursor/rules/secrets-and-agents.mdc").is_file()


def test_unmanaged_file_left_alone_without_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    own = tmp_path / ".cursorignore"
    own.write_text("my own\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = plan_setup()
    assert own in plan.skipped
    apply_setup(plan)
    assert own.read_text(encoding="utf-8") == "my own\n"
    # the project owns it: not a failure, and reported as such
    status = inspect_status()
    assert status.ready
    assert [e.path for e in status.entries if e.owned] == [own]

    apply_setup(plan_setup(force=True))
    assert MANAGED_MARKER in own.read_text(encoding="utf-8")


def test_unmarked_identical_copy_is_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule copied by hand from the same tooling version takes the marker without --force."""
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())

    rule = tmp_path / ".cursor/rules/secrets-and-agents.mdc"
    marked = rule.read_text(encoding="utf-8")
    unmarked = "".join(line for line in marked.splitlines(keepends=True) if MANAGED_MARKER not in line)
    rule.write_text(unmarked.replace("---\n\n\n", "---\n\n", 1), encoding="utf-8")

    plan = plan_setup()
    assert rule not in plan.skipped
    apply_setup(plan)
    assert rule.read_text(encoding="utf-8") == marked


def test_edited_managed_file_is_refreshed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())

    skill = tmp_path / ".claude/skills/dk-stack/SKILL.md"
    original = skill.read_text(encoding="utf-8")
    skill.write_text(original + "\nlocal edit\n", encoding="utf-8")
    assert not inspect_status().ready

    apply_setup(plan_setup())
    assert skill.read_text(encoding="utf-8") == original


def test_real_directory_in_place_of_link_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    own = tmp_path / ".cursor/skills/dk-stack"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("project copy\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup(force=True))
    assert not own.is_symlink()
    assert (own / "SKILL.md").read_text(encoding="utf-8") == "project copy\n"


def test_aliased_skills_dir_is_not_double_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.claude/skills`` symlinked straight at ``.cursor/skills`` (swlt's layout, #129).

    Writing a skill's files here lands them under ``.cursor/skills`` already, so the usual
    ``.cursor/skills/<skill>`` -> ``../../.claude/skills/<skill>`` link would be self-referential
    and, worse, collide with the directory the write just created.
    """
    _write_repo(tmp_path)
    (tmp_path / ".cursor/skills").mkdir(parents=True)
    (tmp_path / ".claude").mkdir(parents=True)
    (tmp_path / ".claude/skills").symlink_to("../.cursor/skills", target_is_directory=True)
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    skill = tmp_path / ".claude/skills/dk-stack/SKILL.md"
    assert skill.is_file()
    assert not (tmp_path / ".cursor/skills/dk-stack").is_symlink()
    assert inspect_status().ready

    # Reruns stay idempotent instead of crashing on the now-existing directory.
    apply_setup(plan_setup())
    assert inspect_status().ready


def test_remove_only_managed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    own_rule = tmp_path / ".cursor/rules/project.mdc"
    own_rule.write_text("ours\n", encoding="utf-8")

    apply_remove(plan_remove())

    assert not (tmp_path / ".cursorignore").exists()
    assert not (tmp_path / ".cursor/rules/secrets-and-agents.mdc").exists()
    assert not (tmp_path / ".cursor/skills").exists()
    assert not (tmp_path / ".claude").exists()
    assert own_rule.read_text(encoding="utf-8") == "ours\n"


def test_dry_run_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup(), dry_run=True)
    assert not (tmp_path / ".cursorignore").exists()
    assert not (tmp_path / ".cursor").exists()


def test_cursor_rule_to_claude() -> None:
    scoped = "---\ndescription: d\nglobs: pyproject.toml, **/smoke/**\nalwaysApply: false\n---\n\n# Body\n"
    assert cursor_rule_to_claude(scoped) == (
        '---\npaths:\n  - "pyproject.toml"\n  - "**/smoke/**"\n---\n\n# Body\n'
    )
    always = "---\ndescription: d\nalwaysApply: true\n---\n\n# Body\n"
    assert cursor_rule_to_claude(always) == "# Body\n"


def test_claude_deny_rules_from_cursorignore() -> None:
    rules = claude_deny_rules("# c\n\ndocker/envs/**/credentials.yaml\n.env\n.env.*\n!.env.example\n")
    assert rules == ["Read(/docker/envs/**/credentials.yaml)", "Read(.env)", "Read(.env.*)"]


def test_claude_rules_and_settings_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [smoke-tests]\n")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    always = (tmp_path / ".claude/rules/secrets-and-agents.md").read_text(encoding="utf-8")
    assert always.startswith(f"<!-- {MANAGED_MARKER}")
    assert "alwaysApply" not in always
    scoped = (tmp_path / ".claude/rules/smoke-tests.md").read_text(encoding="utf-8")
    assert scoped.startswith('---\npaths:\n  - "pyproject.toml"\n')

    settings = json.loads((tmp_path / ".claude/settings.json").read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]
    assert "Read(/docker/envs/**/credentials.yaml)" in deny
    assert "Read(.env.local)" in deny
    assert not any("!" in r for r in deny)
    assert inspect_status().ready


def test_settings_merge_keeps_project_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    settings_path = tmp_path / ".claude/settings.json"
    settings_path.parent.mkdir()
    project = {
        "permissions": {"allow": ["Bash(uv run dk dev ps)"], "deny": ["Read(./secret.txt)"]},
        "env": {"FOO": "1"},
    }
    settings_path.write_text(json.dumps(project), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["env"] == {"FOO": "1"}
    assert merged["permissions"]["allow"] == ["Bash(uv run dk dev ps)"]
    assert merged["permissions"]["deny"][0] == "Read(./secret.txt)"
    assert "Read(.env)" in merged["permissions"]["deny"]
    assert plan_setup().settings == ()

    apply_remove(plan_remove())
    assert json.loads(settings_path.read_text(encoding="utf-8")) == project


def test_unreadable_settings_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    settings_path = tmp_path / ".claude/settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text("{ not json", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = plan_setup(force=True)
    assert settings_path in plan.skipped
    assert plan.settings == ()
    apply_setup(plan)
    assert settings_path.read_text(encoding="utf-8") == "{ not json"


def test_deleting_the_marker_keeps_the_file_and_status_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    rule = tmp_path / ".cursor/rules/secrets-and-agents.mdc"
    kept = "\n".join(
        line for line in rule.read_text(encoding="utf-8").splitlines() if MANAGED_MARKER not in line
    ) + "\nlocal addition\n"
    rule.write_text(kept, encoding="utf-8")

    assert rule in plan_setup().skipped
    assert inspect_status().ready

    rule.unlink()  # a missing file is still a failure
    assert not inspect_status().ready


def _deny(root: Path) -> list[str]:
    return json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))["permissions"][
        "deny"
    ]


def test_deny_rules_follow_a_project_owned_cursorignore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    (tmp_path / ".cursorignore").write_text(
        "deploy/envs/**/credentials.yaml\n.env\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    assert _deny(tmp_path) == ["Read(/deploy/envs/**/credentials.yaml)", "Read(.env)"]
    assert inspect_status().ready

    # --force replaces the owned .cursorignore with the bundle, and the rules follow it
    apply_setup(plan_setup(force=True))
    deny = _deny(tmp_path)
    assert "Read(/docker/envs/**/credentials.yaml)" in deny
    assert "Read(/deploy/envs/**/credentials.yaml)" not in deny


def test_remove_keeps_deny_entries_the_project_already_had(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    settings_path = tmp_path / ".claude/settings.json"
    settings_path.parent.mkdir()
    project = {"permissions": {"deny": ["Read(.env)"]}}
    settings_path.write_text(json.dumps(project), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    record = json.loads((tmp_path / ".claude/setup-agents.json").read_text(encoding="utf-8"))
    assert "Read(.env)" not in record["deny"]  # the project's, not ours
    assert "Read(.env.local)" in record["deny"]

    apply_remove(plan_remove())
    assert json.loads(settings_path.read_text(encoding="utf-8")) == project
    assert not (tmp_path / ".claude/setup-agents.json").exists()


def test_remove_deletes_settings_left_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    apply_remove(plan_remove())
    assert not (tmp_path / ".claude").exists()


def test_stale_recorded_entry_is_dropped_on_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    # an older tooling version added a pattern the bundle no longer has
    record_path = tmp_path / ".claude/setup-agents.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["deny"].append("Read(.env.old)")
    record_path.write_text(json.dumps(record), encoding="utf-8")
    settings_path = tmp_path / ".claude/settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["permissions"]["deny"].append("Read(.env.old)")
    settings_path.write_text(json.dumps(settings), encoding="utf-8")

    assert not inspect_status().ready
    apply_setup(plan_setup())
    assert "Read(.env.old)" not in _deny(tmp_path)
    assert "Read(.env.old)" not in record_path.read_text(encoding="utf-8")
    assert inspect_status().ready


def test_settings_keep_non_ascii_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    settings_path = tmp_path / ".claude/settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text(json.dumps({"env": {"GREETING": "olá…"}}, ensure_ascii=False))
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    assert "olá…" in settings_path.read_text(encoding="utf-8")


def test_unreadable_settings_is_not_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    (tmp_path / ".claude/settings.json").write_text("{ not json", encoding="utf-8")
    assert not inspect_status().ready


# --- Claude Code worktree hooks, installed with the worktrees rule --------------------------


def _hooks(root: Path) -> dict:
    return json.loads((root / ".claude/settings.json").read_text(encoding="utf-8")).get("hooks", {})


def _hook_commands(root: Path, event: str) -> list[str]:
    return [h["command"] for g in _hooks(root).get(event, []) for h in g["hooks"]]


def test_worktrees_rule_installs_claude_worktree_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [worktrees]\n")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    for event, command in CLAUDE_WORKTREE_HOOKS.items():
        assert _hook_commands(tmp_path, event) == [command]
    record = json.loads((tmp_path / ".claude/setup-agents.json").read_text(encoding="utf-8"))
    assert record["hooks"] == CLAUDE_WORKTREE_HOOKS
    # alwaysApply carries over: the Claude rule has no paths, so it loads every session
    assert not (tmp_path / ".claude/rules/worktrees.md").read_text(encoding="utf-8").count("paths:")
    assert inspect_status().ready
    assert plan_setup().settings == ()


def test_no_worktree_hooks_without_the_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    assert _hooks(tmp_path) == {}
    record = json.loads((tmp_path / ".claude/setup-agents.json").read_text(encoding="utf-8"))
    assert "hooks" not in record


def test_worktree_hooks_keep_project_hooks_and_leave_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [worktrees]\n")
    settings_path = tmp_path / ".claude/settings.json"
    settings_path.parent.mkdir()
    project = {
        "hooks": {
            "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "fmt"}]}],
            "WorktreeCreate": [{"hooks": [{"type": "command", "command": "project-own"}]}],
        }
    }
    settings_path.write_text(json.dumps(project), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    assert _hooks(tmp_path)["PostToolUse"] == project["hooks"]["PostToolUse"]
    assert _hook_commands(tmp_path, "WorktreeCreate") == [
        "project-own",
        CLAUDE_WORKTREE_HOOKS["WorktreeCreate"],
    ]

    apply_remove(plan_remove())
    assert json.loads(settings_path.read_text(encoding="utf-8")) == project


def test_dropping_the_worktrees_rule_removes_its_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [worktrees]\n")
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())

    _write_repo(tmp_path)
    assert not inspect_status().ready
    apply_setup(plan_setup())
    assert _hooks(tmp_path) == {}
    assert not (tmp_path / ".claude/rules/worktrees.md").exists()
    record = json.loads((tmp_path / ".claude/setup-agents.json").read_text(encoding="utf-8"))
    assert "hooks" not in record
    assert inspect_status().ready


def test_hook_already_in_settings_stays_the_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path, agents="agents:\n  rules: [worktrees]\n")
    settings_path = tmp_path / ".claude/settings.json"
    settings_path.parent.mkdir()
    command = CLAUDE_WORKTREE_HOOKS["WorktreeRemove"]
    project = {"hooks": {"WorktreeRemove": [{"hooks": [{"type": "command", "command": command}]}]}}
    settings_path.write_text(json.dumps(project), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())
    assert _hook_commands(tmp_path, "WorktreeRemove") == [command]
    record = json.loads((tmp_path / ".claude/setup-agents.json").read_text(encoding="utf-8"))
    assert "WorktreeRemove" not in record["hooks"]

    apply_remove(plan_remove())
    assert json.loads(settings_path.read_text(encoding="utf-8")) == project


def test_shipped_text_names_dk_fetch_not_only_native_fetch() -> None:
    """`native fetch db` is deprecated for `dk fetch db`; shipped hints and the skill must say so (#279)."""
    from importlib import resources

    root = resources.files("catalpa_tooling")
    skill = (root / "share/agents/skills/dk-stack/SKILL.md").read_text(encoding="utf-8")
    assert "`dk fetch`" in skill
    native_cli = (root / "native_cli.py").read_text(encoding="utf-8")
    assert "uv run native fetch db" not in native_cli


def _patterns(root: Path) -> list[str]:
    lines = (root / ".cursorignore").read_text(encoding="utf-8").splitlines()
    return [ln for ln in lines if ln and not ln.startswith("#")]


def test_dump_paths_and_suffixes_are_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    wanted = ["docker/postgres/dumps/db.custom", "docker/postgres/dumps/**", *DUMP_SUFFIX_PATTERNS]
    patterns = _patterns(tmp_path)
    assert set(wanted) <= set(patterns)
    assert "*.sql" not in patterns
    deny = _deny(tmp_path)
    assert {claude_deny_rules(p)[0] for p in wanted} <= set(deny)
    assert "Read(/docker/postgres/dumps/db.custom)" in deny
    assert "Read(*.custom)" in deny


def test_metabase_dump_is_ignored_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    text = (tmp_path / "tooling.yaml").read_text(encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        text.replace(
            "  fetch_db_dump: docker/postgres/dumps/db.custom\n",
            "  fetch_db_dump: docker/postgres/dumps/db.custom\n"
            "  fetch_metabase_db_dump: docker/mb/mb.custom\n",
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    assert {"docker/mb/mb.custom", "docker/mb/**"} <= set(_patterns(tmp_path))
    assert {"Read(/docker/mb/mb.custom)", "Read(/docker/mb/**)"} <= set(_deny(tmp_path))


def test_dump_at_repo_root_does_not_ignore_the_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    text = (tmp_path / "tooling.yaml").read_text(encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        text.replace("docker/postgres/dumps/db.custom", "db.custom"), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    apply_setup(plan_setup())

    patterns = _patterns(tmp_path)
    assert "db.custom" in patterns
    assert not {"**", "/**", "./**"} & set(patterns)
    assert not any(p.endswith("/**") and p.startswith("docker/postgres") for p in patterns)


def test_status_reports_missing_dump_lines_as_outdated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    assert inspect_status().ready

    # An install from before the dump lines: managed file and settings without them.
    dump_lines = set(dump_patterns(load_project_config(tmp_path)))
    ignore = tmp_path / ".cursorignore"
    kept = [ln for ln in ignore.read_text(encoding="utf-8").splitlines() if ln not in dump_lines]
    ignore.write_text("\n".join(kept) + "\n", encoding="utf-8")
    dump_rules = {claude_deny_rules(p)[0] for p in dump_lines}
    settings_path = tmp_path / ".claude/settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["permissions"]["deny"] = [
        r for r in settings["permissions"]["deny"] if r not in dump_rules
    ]
    settings_path.write_text(json.dumps(settings), encoding="utf-8")

    assert not inspect_status().ready
    plan = plan_setup()
    assert ignore in [f.path for f in plan.writes]
    apply_setup(plan)
    assert inspect_status().ready
    assert "docker/postgres/dumps/db.custom" in _patterns(tmp_path)


def test_dump_lines_removed_with_remove(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    apply_setup(plan_setup())
    assert "docker/postgres/dumps/db.custom" in _patterns(tmp_path)
    assert "Read(/docker/postgres/dumps/db.custom)" in _deny(tmp_path)

    apply_remove(plan_remove())

    assert not (tmp_path / ".cursorignore").exists()
    assert not (tmp_path / ".claude/settings.json").exists()


def test_dump_patterns_exact(tmp_path: Path) -> None:
    _write_repo(tmp_path)
    assert dump_patterns(load_project_config(tmp_path)) == [
        "docker/postgres/dumps/db.custom",
        "docker/postgres/dumps/**",
        "*.custom",
        "*.dump",
        "*.sql.gz",
        "*.pgdump",
    ]
    text = (tmp_path / "tooling.yaml").read_text(encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        text.replace(
            "  fetch_db_dump: docker/postgres/dumps/db.custom\n",
            "  fetch_db_dump: docker/postgres/dumps/db.custom\n"
            "  fetch_metabase_db_dump: docker/mb/mb.custom\n",
        ),
        encoding="utf-8",
    )
    assert dump_patterns(load_project_config(tmp_path)) == [
        "docker/postgres/dumps/db.custom",
        "docker/postgres/dumps/**",
        "docker/mb/mb.custom",
        "docker/mb/**",
        "*.custom",
        "*.dump",
        "*.sql.gz",
        "*.pgdump",
    ]


def test_configured_dump_path_is_normalised(tmp_path: Path) -> None:
    _write_repo(tmp_path)
    text = (tmp_path / "tooling.yaml").read_text(encoding="utf-8")
    (tmp_path / "tooling.yaml").write_text(
        text.replace("docker/postgres/dumps/db.custom", "./docker/pg//db.custom"),
        encoding="utf-8",
    )
    patterns = dump_patterns(load_project_config(tmp_path))
    assert patterns[:2] == ["docker/pg/db.custom", "docker/pg/**"]
    assert claude_deny_rules(patterns[0]) == ["Read(/docker/pg/db.custom)"]


def test_unmarked_copy_of_plain_bundled_cursorignore_is_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    raw = (
        files("catalpa_tooling").joinpath("share/agents/cursorignore").read_text(encoding="utf-8")
    )
    (tmp_path / ".cursorignore").write_text(raw, encoding="utf-8")

    apply_setup(plan_setup())

    assert MANAGED_MARKER in (tmp_path / ".cursorignore").read_text(encoding="utf-8")
    assert set(dump_patterns(load_project_config(tmp_path))) <= set(_patterns(tmp_path))


def test_unmarked_different_cursorignore_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".cursorignore").write_text(".env\n", encoding="utf-8")

    plan = plan_setup()

    assert tmp_path / ".cursorignore" in plan.skipped
    apply_setup(plan)
    assert (tmp_path / ".cursorignore").read_text(encoding="utf-8") == ".env\n"


def test_owned_cursorignore_keeps_its_own_patterns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".cursorignore").write_text("secret.txt\n", encoding="utf-8")

    apply_setup(plan_setup())

    assert (tmp_path / ".cursorignore").read_text(encoding="utf-8") == "secret.txt\n"
    assert _deny(tmp_path) == ["Read(secret.txt)"]
