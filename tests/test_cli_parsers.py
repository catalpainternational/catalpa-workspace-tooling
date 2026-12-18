"""Parser tree tests for autocomplete refactor."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pytest

from catalpa_tooling.cli.dk_argv import (
    build_implicit_compose_namespace,
    normalize_dk_env_argv,
    normalize_dk_root_argv,
)
from catalpa_tooling.config import load_project_config
from catalpa_tooling.native_parser import build_native_parser
from catalpa_tooling.dk_parser import build_dk_parser
from catalpa_tooling.test_parser import build_test_parser, parse_test_args
from tests.helpers import write_minimal_tooling_tree


@pytest.fixture
def tooling_repo(tmp_path: Path) -> Path:
    write_minimal_tooling_tree(tmp_path)
    for env in ("local", "staging"):
        d = tmp_path / "docker" / "envs" / env
        d.mkdir(parents=True)
        (d / "info.yaml").write_text(f"name: {env}\n", encoding="utf-8")
    return tmp_path


def test_dev_parser_fetch_db(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser, _ = build_native_parser(config)
    ns = parser.parse_args(["fetch", "db", "--env", "staging"])
    assert ns.command == "fetch"
    assert ns.resource == "db"
    assert ns.env == "staging"


def test_test_parser_workspace_remainder() -> None:
    parser = build_test_parser()
    ns = parser.parse_args(["workspace", "tests/test_foo.py", "-k", "bar"])
    assert ns.command == "workspace"
    assert ns.pytest_args == ["tests/test_foo.py", "-k", "bar"]


def test_test_parser_backend_takes_pytest_args() -> None:
    parser = build_test_parser()
    ns = parse_test_args(parser, ["backend", "-k", "foo", "-n", "4", "path"])
    assert ns.command == "backend"
    assert ns.pytest_args == ["-k", "foo", "-n", "4", "path"]

    ns = parse_test_args(parser, ["backend"])
    assert ns.command == "backend"
    assert ns.pytest_args == []


def test_test_parser_compliance_flags() -> None:
    parser = build_test_parser()
    ns = parser.parse_args(["compliance", "--check-only", "--ci"])
    assert ns.command == "compliance"
    assert ns.check_only is True
    assert ns.ci is True
    assert ns.sbom_only is False


def test_dk_parser_build_services(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    ns = parser.parse_args(["build", "db"])
    assert ns.dk_command == "build"
    assert ns.services == ["db"]


def test_dk_parser_implicit_compose(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    ns = build_implicit_compose_namespace(["local", "up", "-d"])
    assert ns.env_name == "local"
    assert ns.env_command is None
    assert ns.implicit_compose_argv == ["up", "-d"]


def test_dk_parser_explicit_compose(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    ns = parser.parse_args(["local", "compose", "logs", "web"])
    assert ns.env_command == "compose"
    assert ns.compose_argv == ["logs", "web"]


def test_dk_parser_explicit_docker(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    ns = parser.parse_args(["local", "docker", "volume", "ls"])
    assert ns.env_command == "docker"
    assert ns.docker_argv == ["volume", "ls"]


def test_is_implicit_compose_does_not_swallow_docker() -> None:
    from catalpa_tooling.cli.dk_argv import is_implicit_compose_argv

    assert is_implicit_compose_argv(["prod", "docker", "ps"]) is False
    assert is_implicit_compose_argv(["prod", "compose", "ps"]) is False
    assert is_implicit_compose_argv(["prod", "ps"]) is True


def test_dk_parser_env_flags_after_env_name(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    argv = normalize_dk_env_argv(["staging", "--tag", "v9", "info"])
    ns = parser.parse_args(argv)
    assert ns.env_name == "staging"
    assert ns.tag == "v9"
    assert ns.env_command == "info"


def test_dk_root_dry_run_before_env(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    argv = normalize_dk_root_argv(["--dry-run", "local", "info"])
    ns = parser.parse_args(argv)
    assert ns.env_name == "local"
    assert ns.dry_run is True
    assert ns.env_command == "info"


def test_dk_parser_skips_digoc_env_name_conflict(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    digoc_env = tooling_repo / "docker" / "envs" / "digoc"
    digoc_env.mkdir(parents=True, exist_ok=True)
    (digoc_env / "info.yaml").write_text("name: digoc\n", encoding="utf-8")
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    ns = parser.parse_args(["digoc", "cloud-config", "print"])
    assert ns.dk_command == "digoc"
    assert ns.digoc_command == "cloud-config"


def test_normalize_dk_env_argv_trailing_yes() -> None:
    assert normalize_dk_env_argv(["demo", "wipe", "--yes"]) == ["demo", "--yes", "wipe"]


@pytest.mark.parametrize(
    ("argv", "attr", "value"),
    [
        (
            ["staging", "db", "restore", "--yes", "--", "--type=immediate"],
            "pgbackrest_restore_args",
            ["--", "--type=immediate"],
        ),
        (
            ["staging", "db", "restore", "--dry-run", "-y", "--", "--delta"],
            "pgbackrest_restore_args",
            ["--", "--delta"],
        ),
        (
            ["staging", "bkp_db", "restore", "--yes", "--", "--type=immediate"],
            "pgbackrest_restore_args",
            ["--", "--type=immediate"],
        ),
        (["staging", "files", "restore", "-y", "abc123"], "snapshot", "abc123"),
        (["staging", "bkp_files", "restore", "abc123", "--yes"], "snapshot", "abc123"),
        (
            ["staging", "bkp_files", "push", "--yes", "--source", "/srv/media"],
            "source",
            "/srv/media",
        ),
        (["staging", "--tag", "v9", "files", "restore", "--yes", "abc123"], "snapshot", "abc123"),
        (["staging", "--tag=v9", "files", "restore", "--yes", "abc123"], "snapshot", "abc123"),
        (["staging", "--dry-run", "files", "restore", "--yes", "abc123"], "snapshot", "abc123"),
        # host create parses its own options, so a --yes among them is dk's, not a passthrough's.
        (
            ["staging", "host", "create", "--yes", "--size", "s-1vcpu-1gb"],
            "host_create_size",
            "s-1vcpu-1gb",
        ),
    ],
)
def test_dk_parser_accepts_yes_before_double_dash(
    tooling_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    attr: str,
    value: object,
) -> None:
    """The no-TTY refusals say "Pass --yes", so dk's own commands take it anywhere before ``--``."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, argv, build_dk_parser(config))
    assert ns.yes is True
    assert getattr(ns, attr) == value


@pytest.mark.parametrize(
    "tail",
    [
        ["--type=immediate", "--yes", "--delta"],
        ["--type=immediate", "--yes"],
        ["--yes", "--type=immediate"],
    ],
)
def test_dk_parser_leaves_yes_after_double_dash_to_pgbackrest(
    tooling_repo: Path, monkeypatch: pytest.MonkeyPatch, tail: list[str]
) -> None:
    """Everything after ``--`` is pgBackRest's, wherever ``--yes`` sits in it."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, ["staging", "db", "restore", "--", *tail], build_dk_parser(config))
    assert ns.yes is False
    assert ns.pgbackrest_restore_args == ["--", *tail]


def test_dk_parser_keeps_env_level_yes(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    parser = build_dk_parser(load_project_config(tooling_repo))
    ns = parser.parse_args(normalize_dk_env_argv(["staging", "--yes", "db", "restore"]))
    assert ns.yes is True


@pytest.mark.parametrize(
    "argv",
    [
        ["dev", "docker", "run", "alpine", "apk", "add", "-y", "curl"],
        ["dev", "compose", "run", "web", "pip", "uninstall", "-y", "foo"],
        ["dev", "manage", "somecommand", "--yes", "--verbosity", "2"],
        ["dev", "db", "pgdump", "--yes", "-t", "x"],
    ],
)
def test_normalize_dk_env_argv_leaves_another_programs_yes(argv: list[str]) -> None:
    """A ``-y`` in the middle of arguments for compose, docker, manage or pg_dump is theirs."""
    assert normalize_dk_env_argv(argv) == argv


def test_dk_parser_still_takes_trailing_yes_from_compose_down(
    tooling_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scripts end a wipe with ``compose down -v --yes``; the wipe guard needs that ``--yes``."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, ["staging", "compose", "down", "-v", "--yes"], build_dk_parser(config))
    assert ns.yes is True
    assert ns.compose_argv == ["down", "-v"]


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("argcomplete"),
    reason="argcomplete not installed",
)
def test_dev_parser_has_completer_on_fetch_env(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser, _ = build_native_parser(config)
    fetch_db = None
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            fetch = action.choices.get("fetch")
            if fetch is None:
                continue
            for sub in fetch._actions:
                if isinstance(sub, argparse._SubParsersAction):
                    db = sub.choices.get("db")
                    if db is not None:
                        for a in db._actions:
                            if a.dest == "env":
                                fetch_db = a
    assert fetch_db is not None
    assert getattr(fetch_db, "completer", None) is not None


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("argcomplete"),
    reason="argcomplete not installed",
)
def test_dk_argcomplete_env_subcommands(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Regression: activate() must run before empty-argv help exit."""
    import subprocess

    monkeypatch.chdir(tooling_repo)
    out = tmp_path / "completions"
    env = os.environ.copy()
    env["_ARGCOMPLETE"] = "1"
    env["COMP_LINE"] = "dk local i"
    env["COMP_POINT"] = "9"
    env["COMP_TYPE"] = "9"
    env["_ARGCOMPLETE_STDOUT_FILENAME"] = str(out)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.argv = ['dk']; from catalpa_tooling.dk_cli import _main_impl; _main_impl()",
        ],
        cwd=tooling_repo,
        env=env,
        check=False,
    )
    assert result.returncode == 0
    words = out.read_text(encoding="utf-8").split("\013")
    assert "info" in words
    assert "compose" in words


@pytest.mark.parametrize(
    ("argv", "dest", "expected"),
    [
        (
            ["staging", "host", "create", "--ssh-key", "aa:bb", "--size", "s-4vcpu-8gb"],
            "host_create_ssh_keys",
            ["aa:bb"],
        ),
        (
            ["staging", "--dry-run", "host", "create", "--ssh-key=aa:bb", "--size=s-4vcpu-8gb"],
            "host_create_size",
            "s-4vcpu-8gb",
        ),
        # The same leading-option refusal hit every other passthrough (#154 review).
        (["staging", "compose", "-f", "x.yml", "up"], "compose_argv", ["-f", "x.yml", "up"]),
        (["staging", "docker", "--version"], "docker_argv", ["--version"]),
        (["staging", "manage", "--settings", "x"], "manage_args", ["--settings", "x"]),
        # A passthrough's own words are not a `host create` of ours.
        (
            ["staging", "docker", "run", "alpine", "host", "create", "-x"],
            "docker_argv",
            ["run", "alpine", "host", "create", "-x"],
        ),
        (
            ["staging", "manage", "shell", "host", "create", "--foo"],
            "manage_args",
            ["shell", "host", "create", "--foo"],
        ),
    ],
)
def test_dk_passthrough_receives_its_options(
    tooling_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    dest: str,
    expected: list[str],
) -> None:
    """#154: options right after a passthrough's name reached the top-level parser, which
    refused them, so `host create --ssh-key` could never be given."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, argv, build_dk_parser(config))
    assert getattr(ns, dest) == expected


def test_dk_unknown_option_without_passthrough_is_still_refused(
    tooling_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    with pytest.raises(SystemExit) as exc:
        dk_cli._parse_dk(config, ["staging", "info", "--bogus"], build_dk_parser(config))
    assert exc.value.code == 2
    assert "unrecognized arguments: --bogus" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["staging", "--bogus", "docker", "ps"],
        ["staging", "--dryrun", "compose", "up"],
        ["staging", "host", "--bogus", "create", "--ssh-key", "aa"],
    ],
)
def test_dk_option_not_after_passthrough_name_is_refused(
    tooling_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, argv: list[str]
) -> None:
    """#161: an option that belongs to no level of the line was forwarded to the passthrough."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    with pytest.raises(SystemExit) as exc:
        dk_cli._parse_dk(config, argv, build_dk_parser(config))
    assert exc.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["dev", "manage", "flush", "--yes"],
        ["dev", "manage", "somecommand", "-y"],
        ["dev", "compose", "exec", "web", "apt-get", "install", "-y"],
        ["dev", "compose", "run", "web", "pip", "uninstall", "foo", "-y"],
        ["dev", "docker", "run", "alpine", "apk", "add", "curl", "-y"],
        ["dev", "exec", "web", "apt-get", "install", "-y"],
    ],
)
def test_normalize_dk_env_argv_leaves_trailing_yes_of_container_command(argv: list[str]) -> None:
    """#164: a trailing ``-y`` after a command run in a container is that command's."""
    assert normalize_dk_env_argv(argv) == argv


def test_dk_parser_passes_trailing_yes_to_manage(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, ["staging", "manage", "flush", "--yes"], build_dk_parser(config))
    assert not ns.yes
    assert ns.manage_args == ["flush", "--yes"]
    ns = dk_cli._parse_dk(config, ["staging", "--yes", "manage", "flush", "-y"], build_dk_parser(config))
    assert ns.yes is True
    assert ns.manage_args == ["flush", "-y"]


def test_implicit_compose_exec_keeps_yes_after_command(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from catalpa_tooling.cli.dk_argv import build_implicit_compose_namespace

    ns = build_implicit_compose_namespace(["dev", "exec", "web", "apt-get", "install", "-y", "curl"])
    assert ns.implicit_compose_argv == ["exec", "web", "apt-get", "install", "-y", "curl"]
    assert not ns.yes
    ns = build_implicit_compose_namespace(["dev", "--yes", "run", "--rm", "web", "pip", "uninstall", "foo", "-y"])
    assert ns.yes is True
    assert ns.implicit_compose_argv == ["run", "--rm", "web", "pip", "uninstall", "foo", "-y"]
    ns = build_implicit_compose_namespace(["dev", "exec", "web", "ls", "--dry-run"])
    assert ns.dry_run is False


def test_manage_allocates_tty_only_for_a_terminal(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#320: redirected stdin or stdout must give ``exec -T``; a real terminal must not."""
    from catalpa_tooling import dk_cli, env_handlers

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    seen: list[list[str]] = []

    class _Done:
        returncode = 0

    monkeypatch.setattr(env_handlers, "_compose", lambda _f, *a, **_k: seen.append(list(a)) or _Done())
    for stdin_tty, stdout_tty, expect_T in [(True, True, False), (False, True, True), (True, False, True)]:
        seen.clear()
        monkeypatch.setattr(sys.stdin, "isatty", lambda v=stdin_tty: v, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda v=stdout_tty: v, raising=False)
        ns = dk_cli._parse_dk(config, ["local", "manage", "shell"], build_dk_parser(config))
        assert env_handlers.handle_env_command(ns, config) == 0
        assert len(seen) == 1 and ("-T" in seen[0]) is expect_T, (stdin_tty, stdout_tty, seen)


# --- `host create` is a real subparser (#162) ---------------------------------------------------


def _host_create_parser(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch) -> argparse.ArgumentParser:
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    env = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices["staging"]
    host = next(a for a in env._actions if isinstance(a, argparse._SubParsersAction)).choices["host"]
    return next(a for a in host._actions if isinstance(a, argparse._SubParsersAction)).choices["create"]


def test_host_create_subparser_lists_the_real_options(tooling_repo, monkeypatch, capsys) -> None:
    create = _host_create_parser(tooling_repo, monkeypatch)
    flags = {f for a in create._actions for f in a.option_strings}
    assert {
        "--ssh-key", "--size", "--image", "--region", "--project", "--context", "--dry-run",
        "--timezone", "--no-monitoring", "--no-reuse-existing",
        "--no-start", "--no-provision", "--no-dns", "--empty", "-h",
    } <= flags  # fmt: skip
    assert not any(a.nargs == argparse.REMAINDER for a in create._actions)
    with pytest.raises(SystemExit) as exc:
        create.parse_args(["-h"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--ssh-key" in out and "--no-dns" in out and "rendered hosts" in out


def test_host_create_options_are_declared_once() -> None:
    """The union parser and both commands' own parsers come from one declaration."""
    from catalpa_tooling.deploy_do_link import _host_create_parser as compose_parser
    from catalpa_tooling.fcos.host_create import _parser as quadlet_parser

    def flags(p: argparse.ArgumentParser) -> set[str]:
        return {f for a in p._actions for f in a.option_strings}

    union = argparse.ArgumentParser()
    from catalpa_tooling.host_create_args import add_host_create_arguments

    add_host_create_arguments(union)
    # (--wait/--no-wait are hidden in the union only: cmd_env_host_create refuses them itself.)
    assert flags(union) - {"--wait", "--no-wait"} == flags(compose_parser("e")) | flags(quadlet_parser("e"))


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["staging", "host", "create"], []),
        (
            ["staging", "host", "create", "--ssh-key", "a", "--ssh-key", "b", "--size", "s", "--no-dns"],
            ["--size", "s", "--ssh-key", "a", "--ssh-key", "b", "--no-dns"],
        ),
        # The old QUICKSTART spelling: options after `--`.
        (["staging", "host", "create", "--", "--size", "s"], ["--size", "s"]),
        # --dry-run in either place.
        (["staging", "host", "create", "--dry-run", "--project", "P"], ["--project", "P", "--dry-run"]),
    ],
)
def test_host_create_namespace_round_trips_to_argv(tooling_repo, monkeypatch, argv, expected) -> None:
    from catalpa_tooling import dk_cli
    from catalpa_tooling.host_create_args import host_create_argv

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, argv, build_dk_parser(config))
    assert host_create_argv(ns) == expected


def test_host_create_dry_run_before_and_after_both_reach_the_command(tooling_repo, monkeypatch) -> None:
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    before = dk_cli._parse_dk(config, ["staging", "--dry-run", "host", "create"], build_dk_parser(config))
    after = dk_cli._parse_dk(config, ["staging", "host", "create", "--dry-run"], build_dk_parser(config))
    assert before.dry_run is True and not before.host_create_dry_run
    assert after.dry_run is False and after.host_create_dry_run is True


def test_host_create_unknown_option_is_refused(tooling_repo, monkeypatch, capsys) -> None:
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    with pytest.raises(SystemExit) as exc:
        dk_cli._parse_dk(config, ["staging", "host", "create", "--bogus"], build_dk_parser(config))
    assert exc.value.code == 2
    assert "--bogus" in capsys.readouterr().err


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("argcomplete"),
    reason="argcomplete not installed",
)
def test_dk_argcomplete_offers_host_create_options(tooling_repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import subprocess

    monkeypatch.chdir(tooling_repo)
    out = tmp_path / "completions"
    env = os.environ.copy()
    env["_ARGCOMPLETE"] = "1"
    line = "dk staging host create --s"
    env["COMP_LINE"] = line
    env["COMP_POINT"] = str(len(line))
    env["COMP_TYPE"] = "9"
    env["_ARGCOMPLETE_STDOUT_FILENAME"] = str(out)
    result = subprocess.run(
        [sys.executable, "-c", "import sys; sys.argv = ['dk']; from catalpa_tooling.dk_cli import _main_impl; _main_impl()"],
        cwd=tooling_repo, env=env, check=False,
    )  # fmt: skip
    assert result.returncode == 0
    words = out.read_text(encoding="utf-8").split("\013")
    assert "--size" in words


@pytest.mark.parametrize("flag", ["--wait", "--no-wait"])
def test_host_create_wait_flags_still_reach_the_command_and_its_message(tooling_repo, monkeypatch, capsys, flag) -> None:
    """They parse (hidden), so `cmd_env_host_create` can say it always waits, as before #162."""
    from catalpa_tooling import dk_cli
    from catalpa_tooling.deploy_do_link import cmd_env_host_create
    from catalpa_tooling.host_create_args import host_create_argv

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    ns = dk_cli._parse_dk(config, ["staging", "host", "create", flag], build_dk_parser(config))
    argv = host_create_argv(ns)
    assert argv == [flag]
    assert cmd_env_host_create(config, "staging", argv) == 1
    assert "always waits for the droplet" in capsys.readouterr().err


def test_host_create_help_has_metavars_not_raw_dests(tooling_repo, monkeypatch, capsys) -> None:
    create = _host_create_parser(tooling_repo, monkeypatch)
    with pytest.raises(SystemExit):
        create.parse_args(["-h"])
    out = capsys.readouterr().out
    assert "HOST_CREATE_" not in out and "--size SIZE" in out and "--wait" not in out


def test_host_create_abbreviations_follow_argparse(tooling_repo, monkeypatch, capsys) -> None:
    """Unknown options fail up front, and in the union `--no` / `--s` are ambiguous."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    for abbrev in ("--no", "--s"):
        with pytest.raises(SystemExit) as exc:
            dk_cli._parse_dk(config, ["staging", "host", "create", abbrev], build_dk_parser(config))
        assert exc.value.code == 2
        assert "ambiguous" in capsys.readouterr().err


def test_host_create_ambiguity_message_omits_hidden_no_wait(tooling_repo, monkeypatch, capsys) -> None:
    """`--no` lists the options a user can see, not the hidden --no-wait (#362); `--no-w` still parses."""
    from catalpa_tooling import dk_cli

    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    with pytest.raises(SystemExit):
        dk_cli._parse_dk(config, ["staging", "host", "create", "--no"], build_dk_parser(config))
    err = capsys.readouterr().err
    assert "ambiguous option: --no could match" in err and "--no-dns" in err
    assert "--no-wait" not in err
    ns = dk_cli._parse_dk(config, ["staging", "host", "create", "--no-w"], build_dk_parser(config))
    assert ns.host_create_no_wait is True


def test_zabbix_help_does_not_hardcode_a_directory_or_unit(
    tooling_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The help is built before config is applied, so it must not name a path or unit (#332)."""
    monkeypatch.chdir(tooling_repo)
    config = load_project_config(tooling_repo)
    parser = build_dk_parser(config)
    with pytest.raises(SystemExit):
        parser.parse_args(["staging", "zabbix", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "/etc/indmo" not in out
    assert "zabbix-agent2.service" not in out
    assert "configured Zabbix agent unit" in out
