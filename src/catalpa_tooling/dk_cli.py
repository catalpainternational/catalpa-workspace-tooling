"""argparse entrypoint for dk: build/push stack images, or Docker Compose per docker/envs/<env>."""

import argparse
import os
import sys
from pathlib import Path

from catalpa_tooling.cli.completion import activate, argcomplete_active
from catalpa_tooling.cli.dk_argv import (
    build_implicit_compose_namespace,
    is_implicit_compose_argv,
    normalize_dk_env_argv,
    normalize_dk_root_argv,
    _split_env_flags,
    peel_worktree_flag,
    unknown_env_subcommand,
    unknown_env_subcommand_message,
)
from catalpa_tooling.cli_interrupt import run_cli
from catalpa_tooling.config import ProjectConfig, load_project_config
from catalpa_tooling.context_cli import cmd_context
from catalpa_tooling.local_compose import _cmd_build
from catalpa_tooling.build_push import _cmd_push
from catalpa_tooling.clean_images import clean_images
from catalpa_tooling.dk_transfer import cmd_transfer
from catalpa_tooling.dk_fetch import cmd_fetch
from catalpa_tooling.dk_parser import build_dk_parser
from catalpa_tooling.doctl_cli import dispatch_digoc
from catalpa_tooling.env_handlers import handle_env_command
from catalpa_tooling.env_parser import RESERVED_DK_TOP_COMMANDS
from catalpa_tooling.local_proxy_cli import cmd_proxy
from catalpa_tooling.cut_release import cut_release_beta, cut_release_final, next_branch
from catalpa_tooling.remote_deploy import list_dk_env_names, list_deploy_env_names, resolve_deploy_env_name
from catalpa_tooling.repo_paths import repo_root_from_cwd
from catalpa_tooling.worktree import resolve_worktree_root
from catalpa_tooling.worktree_cli import cmd_worktree
from catalpa_tooling.worktree_overlay import WorktreeOverlayError, WORKTREES_DIRNAME


def _parse_dk(config: ProjectConfig, argv: list[str], parser: argparse.ArgumentParser) -> argparse.Namespace:
    root_argv = normalize_dk_root_argv(argv)
    if not root_argv:
        parser.print_help()
        raise SystemExit(1)

    first = root_argv[0]
    # An env named like a top-level command gets no subparser (env_parser), so never route to it.
    envs = set(list_dk_env_names(config)) - RESERVED_DK_TOP_COMMANDS

    if first in envs:
        env_argv = normalize_dk_env_argv(root_argv)
        if env_argv == ["--help"]:
            env_name = root_argv[0]
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    env_parser = action.choices.get(env_name)
                    if env_parser is not None:
                        env_parser.print_help()
                        raise SystemExit(0)
            parser.print_help()
            raise SystemExit(0)
        if is_implicit_compose_argv(root_argv) and not argcomplete_active():
            return build_implicit_compose_namespace(root_argv)
        if not argcomplete_active():
            unknown = unknown_env_subcommand(root_argv)
            if unknown is not None:
                print(unknown_env_subcommand_message(first, unknown), file=sys.stderr)
                raise SystemExit(2)
        return _parse_env_argv(parser, env_argv)

    return parser.parse_args(root_argv)


def _passthrough_dest(parser: argparse.ArgumentParser, ns: argparse.Namespace) -> str | None:
    """Name of the REMAINDER argument of the subcommand ``ns`` selected, if it has one."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            chosen = action.choices.get(getattr(ns, action.dest, None))
            if chosen is not None:
                return _passthrough_dest(chosen, ns)
            return None
    for action in parser._actions:
        if action.nargs == argparse.REMAINDER:
            return action.dest
    return None


def _without_dashdash_after_host_create(env_argv: list[str]) -> list[str]:
    """Drop the ``--`` in ``dk <env> host create -- --size x``. ``host create`` once took the rest
    of the line as a passthrough, so QUICKSTART told people to put its options after ``--``; it is
    a real subparser now (#162), where argparse would read what follows ``--`` as operands."""
    if len(env_argv) < 4:
        return env_argv
    _, rest = _split_env_flags(env_argv[1:])
    if rest[:2] != ["host", "create"] or "--" not in rest:
        return env_argv
    j = next(i for i in range(len(env_argv) - 1) if env_argv[i : i + 2] == ["host", "create"])
    return env_argv[: j + 2] + [tok for tok in env_argv[j + 2 :] if tok != "--"]


def _parse_env_argv(parser: argparse.ArgumentParser, env_argv: list[str]) -> argparse.Namespace:
    """Parse ``<env> …``, giving a passthrough subcommand the options argparse left over.

    argparse gives a REMAINDER positional nothing that starts with ``-`` when it comes first,
    so ``dk staging host create --ssh-key aa`` or ``dk staging docker --version`` were refused
    as unrecognised (#154). Those leftovers always precede what the REMAINDER did take, so
    they go back on its front; a subcommand without a passthrough still rejects them, and so
    does an option that is not directly after the passthrough's name.
    """
    env_argv = _without_dashdash_after_host_create(env_argv)
    ns, unknown = parser.parse_known_args(env_argv)
    if unknown:
        dest = _passthrough_dest(parser, ns)
        forwarded = unknown + list(getattr(ns, dest) or []) if dest is not None else []
        # Only options sitting directly after the passthrough's name are its own; one from any
        # other level of the line (`dk staging --dryrun compose up`) belongs nowhere (#161).
        if dest is None or forwarded != env_argv[len(env_argv) - len(forwarded) :]:
            message = "unrecognized arguments: " + " ".join(unknown)
            if "--dry-run" in unknown and env_argv and not env_argv[0].startswith("-"):
                rest = [a for a in env_argv[1:] if a != "--dry-run"]
                message += (
                    f"\n--dry-run goes after the env name: dk {env_argv[0]} --dry-run {' '.join(rest)}".rstrip()
                )
            parser.error(message)
        setattr(ns, dest, forwarded)
    return ns


def _load_config_for_argv(argv: list[str]) -> tuple[ProjectConfig, list[str], str | None]:
    """Peel ``--worktree`` / ``-W``, optionally chdir into that worktree, load config.

    Returns ``(config, remaining_argv, worktree_slug_or_none)``.
    """
    try:
        worktree_slug, rest = peel_worktree_flag(argv)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc

    if worktree_slug is None:
        return ProjectConfig.from_cwd(), rest, None

    # create always targets the main checkout
    if len(rest) >= 2 and rest[0] == "worktree" and rest[1] == "create":
        print(
            "dk: --worktree cannot be combined with `worktree create` "
            "(create always runs from the main checkout).",
            file=sys.stderr,
        )
        raise SystemExit(2)

    try:
        cwd_root = repo_root_from_cwd()
        wt_root = resolve_worktree_root(cwd_root, worktree_slug)
    except (FileNotFoundError, WorktreeOverlayError) as exc:
        print(f"dk: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    try:
        rel = wt_root.relative_to(cwd_root.resolve())
    except ValueError:
        # cwd was already a worktree; show path relative to main if possible
        rel = Path(WORKTREES_DIRNAME) / wt_root.name

    print(f"worktree: targeting {rel}", file=sys.stderr)
    os.chdir(wt_root)
    return load_project_config(wt_root), rest, worktree_slug


def _main_impl() -> None:
    argv = sys.argv[1:]
    if argv[:1] == ["host"]:
        # A server shared by several projects lives in a folder of its own (a hosts repo, or
        # docker/hosts/<host>): no project, no tooling.yaml needed.
        from catalpa_tooling.fcos.cli import main_shared_host

        sys.exit(main_shared_host(argv[1:]))
    if argv and argv[0] == "--version":
        # Needs no project: answer before looking for tooling.yaml (#241).
        from catalpa_tooling.dk_parser import tooling_version

        print(f"dk {tooling_version()}")
        sys.exit(0)
    config, argv, _worktree_slug = _load_config_for_argv(argv)
    parser = build_dk_parser(config)
    # Must run before custom argv routing: argcomplete uses COMP_LINE while sys.argv is often bare ``dk``.
    activate(parser)

    if argv and argv[0] in ("-h", "--help"):
        parser.print_help()
        sys.exit(0)

    try:
        ns = _parse_dk(config, argv, parser)
    except SystemExit as exc:
        if exc.code == 0:
            raise
        envs = list_dk_env_names(config)
        envs_dir = config.paths.deploy.envs_dir if config.has_deploy_paths else "docker/envs"
        first = argv[0] if argv else ""
        if first and first not in (
            "build",
            "push",
            "clean-images",
            "transfer",
            "fetch",
            "digoc",
            "proxy",
            "cut-release",
            "next-branch",
            "worktree",
            "context",
            "secrets",
            "host",
        ) and first not in envs:
            print(
                f"dk: unknown command or environment {first!r}. "
                f"Use `dk build`, `dk push`, `dk clean-images`, `dk transfer`, `dk fetch`, "
                f"`dk digoc`, `dk proxy`, `dk cut-release`, `dk next-branch`, `dk worktree`, "
                f"`dk context`, `dk secrets`, `dk host`, or a name with {envs_dir}/<name>/info.yaml.",
                file=sys.stderr,
            )
            if envs:
                print("Available environments:", ", ".join(envs), file=sys.stderr)
            else:
                print(
                    f"No environments found (add {envs_dir}/<name>/info.yaml).",
                    file=sys.stderr,
                )
        raise

    cmd = ns.dk_command

    if cmd == "build":
        sys.exit(_cmd_build(config.compose_prod, argparse.Namespace(services=ns.services), config))
    if cmd == "push":
        sys.exit(_cmd_push(config.compose_prod, ns, config))
    if cmd == "clean-images":
        delete_untagged = None
        if ns.delete_untagged is not None:
            delete_untagged = ns.delete_untagged == "true"
        sys.exit(
            clean_images(
                config,
                apply=ns.apply,
                yes=ns.yes,
                keep_n_tagged=ns.keep_n_tagged,
                older_than=ns.older_than,
                delete_untagged=delete_untagged,
                package=ns.package,
                token=ns.token,
            )
        )
    if cmd == "transfer":
        sys.exit(cmd_transfer(ns, config))
    if cmd == "fetch":
        sys.exit(cmd_fetch(ns, config))
    if cmd == "digoc":
        sys.exit(dispatch_digoc(ns))
    if cmd == "proxy":
        sys.exit(cmd_proxy(ns))
    if cmd == "cut-release":
        sub = ns.cut_release_command
        if sub == "final":
            sys.exit(
                cut_release_final(
                    repo_root=config.repo_root,
                    submodule=ns.submodule_path,
                    execute=ns.execute,
                    yes=ns.yes,
                    allow_dirty=ns.allow_dirty,
                )
            )
        if sub == "beta":
            sys.exit(
                cut_release_beta(
                    repo_root=config.repo_root,
                    beta_w=ns.beta_w,
                    tag=ns.tag,
                    submodule=ns.submodule_path,
                    execute=ns.execute,
                    yes=ns.yes,
                    allow_dirty=ns.allow_dirty,
                )
            )
        print(f"dk cut-release: unknown subcommand {sub!r}", file=sys.stderr)
        sys.exit(1)
    if cmd == "next-branch":
        sys.exit(
            next_branch(
                repo_root=config.repo_root,
                spec=ns.spec,
                set_default=ns.set_default,
                submodule=ns.submodule_path,
                execute=ns.execute,
                yes=ns.yes,
                allow_dirty=ns.allow_dirty,
            )
        )
    if cmd == "worktree":
        sys.exit(cmd_worktree(ns, config))
    if cmd == "context":
        sys.exit(cmd_context(ns, config))
    if cmd == "secrets":
        from catalpa_tooling.project_credentials import cmd_project_secrets

        sys.exit(cmd_project_secrets(config, dry_run=ns.dry_run))

    if getattr(ns, "env_name", None):
        sys.exit(handle_env_command(ns, config))

    print("dk: internal error (no handler matched)", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    run_cli(_main_impl, label="dk")
