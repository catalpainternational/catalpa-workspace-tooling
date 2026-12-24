"""Rendered-host commands: ``dk <env> render|check|diff|apply``, ``dk <env> host
ignition|provision``, ``dk <env> secrets push`` (and the deprecated ``dk <env> fcos …``)."""

from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

import yaml

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.render import (
    Render,
    RenderError,
    compare_render,
    declared_secret_problems,
    generated_dir,
    render_env,
    required_secret_problems,
    write_render,
)

HOST_COMMANDS = ("diff", "apply", "secrets", "provision")


#: ``dk <env> <verb>`` for a rendered host (tooling 2.0): the verbs ``dk <env> fcos …`` had.
RENDER_VERBS = ("render", "check", "diff", "apply")
#: ``dk <env> host <verb>``: a new host from the render.
HOST_VERBS = ("ignition", "provision", "login")


def _flag(sp: argparse.ArgumentParser, *names: str, help: str) -> None:
    """A boolean flag that doesn't reset the env-level one: ``dk <env> --dry-run diff`` and
    ``dk <env> diff --dry-run`` both work (a subparser's default would overwrite the first)."""
    sp.add_argument(*names, action="store_true", default=argparse.SUPPRESS, help=help)


def _host_arg(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "--host",
        metavar="ADDRESS",
        help="SSH to this address instead of docker_host's (a new droplet before DNS moves).",
    )
    _flag(sp, "--dry-run", help="Show what would happen; change nothing.")


def add_render_verbs(sub: argparse._SubParsersAction) -> None:
    """render, check, diff, apply."""
    r = sub.add_parser(
        "render",
        help="Write docker/envs/<env>/generated/ from compose + info.yaml (commit the result).",
    )
    _flag(r, "--dry-run", help="List what would change; write nothing.")
    sub.add_parser(
        "check",
        help=(
            "Fail if the committed render differs from a fresh one, if plain compose would "
            "start without a credential, or if credentials.yaml has a secret `host provision` "
            "would refuse (checked only when sops is on PATH and a credentials.yaml exists; "
            "otherwise says it was not checked)."
        ),
    )
    d = sub.add_parser(
        "diff",
        help="Compare the host's files, data directories, timers and secret names with the render.",
    )
    _host_arg(d)
    d.add_argument("--names-only", action="store_true", help="List what differs, without the diff.")
    a = sub.add_parser(
        "apply",
        help=(
            "Install what differs (as core, with sudo), reload systemd, restart only the units "
            "that read a changed file. A bare `dk <env>` does this and also pulls new images."
        ),
    )
    _host_arg(a)
    a.add_argument("--no-restart", action="store_true", help="Install and reload; restart nothing.")
    _flag(a, "--yes", "-y", help="Don't ask before changing the host.")
    a.add_argument(
        "--force",
        action="store_true",
        help="Change core's keys even when none of your public keys stays in fcos.admin_keys.",
    )


def add_host_verbs(sub: argparse._SubParsersAction) -> None:
    """ignition, provision (under ``host``)."""
    i = sub.add_parser(
        "ignition",
        help="Compile the rendered host.bu to Ignition (droplet user data) with Butane.",
    )
    i.add_argument("-o", "--output", metavar="FILE", help="Write here (default: stdout).")
    pv = sub.add_parser(
        "provision",
        help=(
            "After a droplet booted from the Ignition: check its files, push the secrets, pull "
            "the images (logging in for the pull only, unless fcos.auto_update), start the stack."
        ),
    )
    _host_arg(pv)
    pv.add_argument(
        "--no-start",
        action="store_true",
        help="Don't start the stack (restoring: the database must be restored first).",
    )
    lg = sub.add_parser(
        "login",
        help=(
            "An fcos.auto_update env: log the account in to the image registry again, from "
            "registry_user/registry_token in sops (`dk secrets`), after rotating the bot's token."
        ),
    )
    _host_arg(lg)


def add_secrets_push(sub: argparse._SubParsersAction) -> None:
    """push (under ``secrets``)."""
    sp = sub.add_parser(
        "push",
        help="Stream the render's secrets from credentials.yaml (sops) into Podman secrets on the host.",
    )
    _host_arg(sp)
    sp.add_argument("names", nargs="*", metavar="NAME", help="Only these secrets (default: all).")
    sp.add_argument(
        "--restart", action="store_true", help="Restart the units that use a pushed secret."
    )


def attach_fcos_parser(cmd_sub: argparse._SubParsersAction) -> None:
    """``dk <env> fcos …``: deprecated; the same commands as plain env verbs (``fcos_alias``)."""
    p = cmd_sub.add_parser(
        "fcos",
        help="Deprecated: use `dk <env> render|check|diff|apply`, `host ignition|provision`, `secrets push`.",
    )
    sub = p.add_subparsers(dest="fcos_command", required=True)
    add_render_verbs(sub)
    s = sub.add_parser("secrets", help="Podman secrets on the host.")
    add_secrets_push(s.add_subparsers(dest="fcos_secrets_command", required=True))
    add_host_verbs(sub)


def new_name(env_name: str, fcos_command: str) -> str:
    """The tooling 2.0 spelling of ``dk <env> fcos <fcos_command>``."""
    if fcos_command in HOST_VERBS:
        return f"dk {env_name} host {fcos_command}"
    if fcos_command == "secrets":
        return f"dk {env_name} secrets push"
    return f"dk {env_name} {fcos_command}"


def route(ns: argparse.Namespace, config: ProjectConfig, env_name: str, runtime: str) -> int | None:
    """Run a rendered-host command, or None when ``ns`` isn't one.

    ``dk <env> render|check|diff|apply``, ``host ignition|provision`` and ``secrets push``, and
    the deprecated ``dk <env> fcos …`` they replace."""
    cmd = getattr(ns, "env_command", None)
    rc = route_app_copy(ns, config, env_name)
    if rc is not None:
        return rc
    if cmd in RENDER_VERBS:
        fcos_command = cmd
    elif cmd == "host" and getattr(ns, "host_command", None) in HOST_VERBS:
        fcos_command = ns.host_command
    elif cmd == "secrets" and getattr(ns, "secrets_command", None) == "push":
        fcos_command = "secrets"
        ns.fcos_secrets_command = "push"
    elif cmd == "fcos":
        print(
            f"note: `dk {env_name} fcos {ns.fcos_command}` is now "
            f"`{new_name(env_name, ns.fcos_command)}`; the `fcos` spelling will go.",
            file=sys.stderr,
        )
        return handle_fcos_command(ns, config, env_name)
    else:
        return None
    if runtime != "quadlet":
        print(
            f"dk {env_name}: `{new_name(env_name, fcos_command)}` is for envs whose host is rendered "
            f"(info.yaml `runtime: quadlet`); {env_name} runs compose. Compose hosts aren't "
            "rendered yet (tooling 2.0, docs/TOOLING_2.md M7).",
            file=sys.stderr,
        )
        return 2
    ns.fcos_command = fcos_command
    return handle_fcos_command(ns, config, env_name)


def _check(config: ProjectConfig, env_name: str, render: Render, *, strict: bool) -> int:
    gen_dir = generated_dir(config, env_name)
    rel = gen_dir.relative_to(config.repo_root)
    rc = 0
    diffs = compare_render(gen_dir, render.files)
    if diffs:
        print(
            f"{rel} differs from a fresh render (run `dk {env_name} render` and commit):",
            file=sys.stderr,
        )
        for line in diffs:
            print(f"  {line}", file=sys.stderr)
        rc = 1
    problems = required_secret_problems(config, render)
    if problems:
        print("credentials that plain `docker compose up` would run without:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        if strict:
            rc = 1
    if Path(render.compose_file).is_file():
        declared = declared_secret_problems(config, render.compose_file, render.env, allow_file=False)
        if declared:
            print("compose secrets without a usable source:", file=sys.stderr)
            for p in declared:
                print(f"  - {p}", file=sys.stderr)
            rc = 1
    if strict and not diffs:
        # Only a committed render is what `host provision` reads; with a diff, rc is already 1.
        cred_rc, cred_checked = _credentials_check(config, env_name, gen_dir)
        rc = max(rc, cred_rc)
    else:
        cred_checked = False
    if rc == 0 and strict:
        tail = "" if cred_checked else " credentials.yaml was not checked (see above)."
        print(
            f"{rel}: matches a fresh render; every credential is required and every declared "
            f"secret has a source.{tail}",
            file=sys.stderr,
        )
    return rc


def _credentials_check(config: ProjectConfig, env_name: str, gen_dir: Path) -> tuple[int, bool]:
    """`check` applies the rule `host provision` (and `host create`'s preflight) applies to
    credentials.yaml: the same function, so the same refusals and fix text (#375).

    Runs only where it can: sops on PATH and a credentials file to read. Otherwise one fixed line
    says it was not checked, and the exit code is unchanged. Returns (exit code, whether it ran).
    Nothing but problems is printed."""
    import shutil

    from catalpa_tooling.fcos import host as h
    from catalpa_tooling.fcos.host_create import _secrets_problem
    from catalpa_tooling.project_credentials import env_credentials_path, project_credentials_path

    label = f"dk {env_name} check"
    if not any(p.is_file() for p in (project_credentials_path(config), env_credentials_path(config, env_name))):
        print(f"{label}: credentials not checked: there is no credentials.yaml to read.", file=sys.stderr)
        return 0, False
    if shutil.which("sops") is None:
        print(f"{label}: credentials not checked: sops is not installed, so credentials.yaml was not read.", file=sys.stderr)
        return 0, False
    try:
        c = h.load_committed(gen_dir)
    except h.HostError:
        return 0, False  # the render diff above already says what is wrong
    refusal, _made = _secrets_problem(config, env_name, c, label=label)
    if refusal:
        print(refusal, file=sys.stderr)
        return 1, True
    return 0, True


def handle_fcos_command(ns: argparse.Namespace, config: ProjectConfig, env_name: str) -> int:
    command = ns.fcos_command
    gen_dir = generated_dir(config, env_name)
    rel = gen_dir.relative_to(config.repo_root)

    if command in ("ignition", "provision") and _shared_host_of(gen_dir):
        print(
            f"{new_name(env_name, command)}: {env_name} is on the shared server "
            f"{_shared_host_of(gen_dir)}, made by `dk host <its folder> ignition`. Put the env on "
            f"it with `dk {env_name} secrets push`, then `dk {env_name}`.",
            file=sys.stderr,
        )
        return 2
    if command == "ignition":
        # Compiles what is committed; no fresh render needed (Butane reads only these files).
        return _ignition(ns, gen_dir)

    try:
        render = render_env(config, env_name)
    except RenderError as exc:
        print(f"{new_name(env_name, command)}: {exc}", file=sys.stderr)
        return 1

    if command == "render":
        if getattr(ns, "dry_run", False):
            for line in compare_render(gen_dir, render.files) or ["(no changes)"]:
                print(line)
            return 0
        changed = write_render(gen_dir, render.files)
        for line in changed:
            print(line)
        print(
            f"{rel}: {len(render.files)} files, {len(changed)} changed. Commit them; "
            f"`dk {env_name} check` compares them with a fresh render.",
            file=sys.stderr,
        )
        for p in required_secret_problems(config, render):
            print(f"warning: {p}", file=sys.stderr)
        return 0

    if command == "check":
        return _check(config, env_name, render, strict=True)

    # Host commands: only ever put on a host what is committed and matches a fresh render.
    if _check(config, env_name, render, strict=False) != 0:
        print(f"{new_name(env_name, command)}: not touching the host until the render is committed.", file=sys.stderr)
        return 1
    from catalpa_tooling.fcos.host import HostError

    try:
        return _host_command(ns, config, env_name, gen_dir)
    except HostError as exc:
        print(f"{new_name(env_name, command)}: {exc}", file=sys.stderr)
        return 1


def _shared_host_of(gen_dir: Path) -> str | None:
    import json

    path = gen_dir / "manifest.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("host")


def _ignition(ns: argparse.Namespace, gen_dir: Path) -> int:
    from catalpa_tooling.fcos.host import HostError, compile_ignition

    if not (gen_dir / "host.bu").is_file():
        print(f"{gen_dir / 'host.bu'} is missing: run `dk <env> render`", file=sys.stderr)
        return 1
    out = getattr(ns, "output", None)
    if not out and sys.stdout.isatty():
        print("host ignition: pass -o FILE, or redirect stdout", file=sys.stderr)
        return 1
    try:
        ign = compile_ignition(gen_dir)
    except HostError as exc:
        print(f"host ignition: {exc}", file=sys.stderr)
        return 1
    if out:
        Path(out).write_bytes(ign)
        print(f"{out}: {len(ign)} bytes (DigitalOcean user data: 64 KiB at most)", file=sys.stderr)
    else:
        sys.stdout.buffer.write(ign)
    return 0


def _host_command(
    ns: argparse.Namespace, config: ProjectConfig, env_name: str, gen_dir: Path
) -> int:
    from catalpa_tooling.fcos import host as h

    info_path = config.deploy_envs_dir / env_name / "info.yaml"
    info = yaml.safe_load(info_path.read_text(encoding="utf-8")) or {}
    c = h.load_committed(gen_dir)
    target = h.host_from_docker_host(info.get("docker_host"), getattr(ns, "host", None))
    dry_run = bool(getattr(ns, "dry_run", False))
    command = ns.fcos_command
    if not dry_run and command != "provision":  # provision waits for SSH and does this itself
        from catalpa_tooling.ssh_known_hosts import ensure_known_host

        if ensure_known_host(target.address, port=target.port, recovery_env_name=env_name) != 0:
            return 1

    if not dry_run:
        h.check_account(target, c)
    if command == "secrets":
        return _secrets_push(ns, config, env_name, c, target, dry_run=dry_run)
    if command == "login":
        return _login(ns, config, env_name, c, target, dry_run=dry_run)
    if command == "provision":
        return _provision(ns, config, env_name, c, target, dry_run=dry_run)

    state = h.read_host(target, c)
    plan = h.make_plan(c, state)
    lines = h.describe(plan, show_diff=not getattr(ns, "names_only", False))

    if command == "diff":
        for line in lines:
            print(line)
        sys.stdout.flush()
        if plan.files_in_sync and plan.secrets_in_sync:
            print(f"{target.address}: matches the render.", file=sys.stderr)
            return 0
        return 1

    # apply
    if plan.files_in_sync:
        for line in lines:
            print(line)
        sys.stdout.flush()
        print(f"{target.address}: files match the render; nothing to apply.", file=sys.stderr)
        return 0 if plan.secrets_in_sync else 1
    rc, _restarted = apply_plan(
        c, target, plan, lines, env_name,
        dry_run=dry_run, yes=bool(getattr(ns, "yes", False)),
        force=bool(getattr(ns, "force", False)), no_restart=bool(getattr(ns, "no_restart", False)),
    )  # fmt: skip
    if rc == 0 and not dry_run and not plan.secrets_in_sync:
        print(f"Secrets are missing: `dk {env_name} secrets push`.", file=sys.stderr)
    return rc


def apply_plan(
    c, target, plan, lines: list[str], env_name: str,
    *, dry_run: bool, yes: bool, force: bool, no_restart: bool, more_follows: bool = False,
) -> tuple[int, list[str]]:  # fmt: skip
    """Show ``plan``, ask, install it as root and restart what it affects.

    A change to comments only is installed but restarts nothing (a header reworded by a newer
    dk shouldn't restart the stack). ``more_follows``: the caller has more to do after a dry
    run, so don't end with "nothing changed".

    Returns (exit code, the account units it restarted). What ``dk <env> apply`` and a bare
    ``dk <env>`` share."""
    from catalpa_tooling.fcos import host as h

    restarts = h.restarts_for(c, [ch.dest for ch in plan.changes if ch.restarts] + plan.remove)
    for line in lines:
        print(line)
    # The plan goes to stdout, the rest to stderr: flush so a pipe keeps them in order.
    sys.stdout.flush()
    _print_restarts(restarts, no_restart=no_restart)
    if plan.changes and not any(ch.restarts for ch in plan.changes) and not plan.remove:
        print("Comments only: nothing to restart.", file=sys.stderr)
    lockout = h.lockout_problem(c, plan, h.local_public_keys())
    if lockout:
        print(f"{'warning' if force else 'refused'}: {lockout}", file=sys.stderr)
        if not force and not dry_run:
            print("Pass --force if that is what you want.", file=sys.stderr)
            return 1, []
    if dry_run:
        if not more_follows:
            print("dry-run: nothing changed.", file=sys.stderr)
        return 0, []
    if not yes:
        from catalpa_tooling.cli_confirm import confirm_yes_default_no

        if not confirm_yes_default_no(f"Apply this to {target.address} ({env_name})? [y/N]: "):
            print("Nothing changed.", file=sys.stderr)
            return 1, []
    root_after, user_after = h.restart_commands(c, plan, restarts, restart=not no_restart)
    target.root_script(h.apply_script(c, plan) + root_after + "\n")
    if user_after:
        target.ssh(c.user, "set -e\n" + user_after)
    print(
        f"{target.address}: {len(plan.changes)} files installed, {len(plan.remove)} removed.",
        file=sys.stderr,
    )
    restarted = [] if no_restart else [*restarts.user, *(f"{s}.service" for s in restarts.sockets)]
    return 0, restarted


def _print_restarts(r, *, no_restart: bool) -> None:
    units = (
        r.user
        + [f"{s}.socket" for s in r.sockets]
        + sorted(r.user_timers)
        + [f"{u} (system)" for u in r.system]
    )
    if units:
        verb = "Would restart (--no-restart: not restarted)" if no_restart else "Restarts"
        print(f"{verb}: {', '.join(units)}", file=sys.stderr)
    for note in r.notes:
        print(f"note: {note}", file=sys.stderr)


def _credentials(config: ProjectConfig, env_name: str) -> dict:
    """The project's ``credentials.yaml``, then the env's on top."""
    from catalpa_tooling.project_credentials import credentials_for_env

    return credentials_for_env(config, env_name)


def _registry_login(c, target, creds: dict, *, force: bool, label: str) -> int:
    """Log the account in to each private registry its images come from.

    With ``registry_user``/``registry_token`` in the credentials (project or env), non-interactive:
    the token goes over SSH's stdin, never on a command line. Without them, ``podman login``
    asks on a terminal. ``force``: log in again even when already logged in (a rotated token)."""
    from catalpa_tooling.fcos import host as h
    from catalpa_tooling.project_credentials import registry_login

    stored = registry_login(creds)
    for registry in h.private_registries(c):
        if not force and h.logged_in(target, c, registry):
            print(f"  {registry}: logged in", file=sys.stderr)
            continue
        if stored:
            user, token = stored
            print(f"  {registry}: logging in as {user} (registry_token from sops)", file=sys.stderr)
            rc = h.login(target, c, registry, user, token)
            if rc != 0:
                print(
                    f"{label}: podman login to {registry} failed (the token expired?).",
                    file=sys.stderr,
                )
                return rc
            continue
        cmd = f"podman login --authfile {shlex.quote(h.auth_file(c))} {shlex.quote(registry)}"
        hint = (
            "To skip this next time, keep the bot's login in sops: `dk secrets` (the project's "
            "credentials.yaml), keys registry_user and registry_token."
        )
        if not sys.stdin.isatty():
            print(
                f"Log in to {registry}, then run this again:\n  ssh -t {c.user}@{target.address} "
                f"'{cmd}'\n{hint}",
                file=sys.stderr,
            )
            return 1
        print(f"Log in to {registry} as {c.user} (the bot's token). {hint}", file=sys.stderr)
        if target.interactive(c.user, cmd) != 0:
            return 1
    return 0


def _pull_images(c, target, creds: dict, *, env_name: str, label: str) -> int:
    """``host provision``'s pull of every account image, with the env's kind of login."""
    from catalpa_tooling.fcos import deploy
    from catalpa_tooling.fcos import host as h
    from catalpa_tooling.fcos.registry import RegistryLoginError, keeps_login

    if keeps_login(c):
        rc = _registry_login(c, target, creds, force=False, label=label)
        if rc != 0:
            return rc
    else:
        stored = shlex.quote(h.auth_file(c))
        r = target.ssh(c.user, f"[ -f {stored} ] && rm -f {stored} && echo removed || true", check=False)
        if b"removed" in (r.stdout or b""):
            print(
                f"  removed the stored registry login ({h.auth_file(c)}): {env_name} has no "
                "fcos.auto_update, so dk logs in for each pull and the host keeps none.",
                file=sys.stderr,
            )
    images = sorted(deploy.account_images(c))
    print(f"Pulling {len(images)} images …", file=sys.stderr)
    try:
        deploy.pull(target, c, images, creds, env_name=env_name)
    except RegistryLoginError as exc:
        print(f"{label}: {exc}", file=sys.stderr)
        return 1
    except h.HostError as exc:
        print(f"{label}: pulling the images failed: {exc}", file=sys.stderr)
        if " failed (255): " in str(exc):
            print("The pull is safe to run again: re-run the same command.", file=sys.stderr)
        return 1
    return 0


def _login(ns, config, env_name: str, c, target, *, dry_run: bool) -> int:
    """``dk <env> host login``: log in again from sops (after rotating the bot's token). Only an
    ``auto_update`` env keeps a login."""
    from catalpa_tooling.fcos import host as h
    from catalpa_tooling.fcos.registry import keeps_login

    registries = h.private_registries(c)
    if not registries:
        print(f"dk {env_name} host login: every image is public; no login needed.", file=sys.stderr)
        return 0
    if not keeps_login(c):
        print(
            f"dk {env_name} host login: {env_name} keeps no registry login (no fcos.auto_update): "
            f"dk logs in for each pull (`host provision`, a bare `dk {env_name}`). Nothing to do.",
            file=sys.stderr,
        )
        return 0
    if dry_run:
        print(f"dry-run: would log {c.user} in to {', '.join(registries)}", file=sys.stderr)
        return 0
    creds = _credentials(config, env_name)
    rc = _registry_login(c, target, creds, force=True, label=f"dk {env_name} host login")
    if rc != 0:
        return rc
    for registry in registries:
        r = target.ssh(
            c.user,
            f"podman login --get-login --authfile {shlex.quote(h.auth_file(c))} {shlex.quote(registry)}",
            check=False,
        )
        who = r.stdout.decode().strip() if r.returncode == 0 else "not logged in"
        print(f"{target.address}: {registry}: {who}", file=sys.stderr)
        if r.returncode != 0:
            return 1
    return 0


def _secrets_push(ns, config, env_name, c, target, *, dry_run: bool) -> int:
    from catalpa_tooling.fcos import host as h

    values, problems = h.secret_values(c, _credentials(config, env_name), ns.names or None)
    if problems:
        for p in problems:
            print(f"secrets push: {p}", file=sys.stderr)
        return 1
    if dry_run:
        for name, _value, system in values:
            print(f"dry-run: would push {'system ' if system else ''}secret {name}", file=sys.stderr)
        return 0
    h.push_secrets(target, c, values)
    r = h.restarts_for(c, [], secrets=[n for n, _v, _s in values])
    if ns.restart:
        if r.system:
            target.ssh("core", "sudo systemctl restart " + " ".join(r.system))
        if r.user:
            target.ssh(c.user, "systemctl --user restart " + " ".join(r.user))
        _print_restarts(r, no_restart=False)
    elif r.user or r.system:
        print(
            "Running containers keep the old values until restarted: "
            + ", ".join(r.user + [f"{u} (system)" for u in r.system])
            + " (or pass --restart)",
            file=sys.stderr,
        )
    return 0


def _provision(ns, config, env_name, c, target, *, dry_run: bool) -> int:
    from catalpa_tooling.fcos import host as h
    from catalpa_tooling.ssh_known_hosts import ensure_known_host

    if dry_run:
        user_units, system_units = h.stack_units(c)
        print(
            f"dry-run: on {target.address}: check the files match, push "
            f"{len(c.manifest.get('secrets') or {}) + len(c.manifest.get('composed_secrets') or {})} secrets and "
            f"{len(c.manifest.get('system_secrets') or {})} system secrets, pull the images"
            + (
                f" ({'stored login' if c.manifest.get('auto_update') else 'a login for this pull only'}: "
                f"{', '.join(h.private_registries(c))})"
                if h.private_registries(c) else ""
            )
            + ("" if ns.no_start else f", start {', '.join(user_units + system_units)}"),
            file=sys.stderr,
        )
        return 0
    if ensure_known_host(target.address, port=target.port, recovery_env_name=env_name) != 0:
        return 1

    # 1. Ignition placed the files: anything else means the droplet booted another render.
    plan = h.make_plan(c, h.read_host(target, c))
    if not plan.files_in_sync:
        for line in h.describe(plan, show_diff=False):
            print(line)
        print(
            f"{target.address} doesn't match the render (booted from an older Ignition?): "
            f"`dk {env_name} apply` first.",
            file=sys.stderr,
        )
        return 1
    for line in plan.dir_problems:
        print(f"! {line}", file=sys.stderr)

    # 2. Secrets.
    creds = _credentials(config, env_name)
    values, problems = h.secret_values(c, creds, None)
    if problems:
        for p in problems:
            print(f"host provision: {p}", file=sys.stderr)
        return 1
    print(f"Pushing {len(values)} secrets to {target.address}:", file=sys.stderr)
    h.push_secrets(target, c, values)

    # 3. The images, before anything starts or is restored (the restore's one-offs run the db
    #    image). An auto_update env keeps a registry login in the account's home (host.bu points
    #    REGISTRY_AUTH_FILE there); any other logs in for this pull only and keeps none.
    rc = _pull_images(c, target, creds, env_name=env_name, label=f"dk {env_name} host provision")
    if rc != 0:
        return rc

    if ns.no_start:
        print(
            getattr(ns, "no_start_note", None)
            or (
                "Not started (--no-start). Restore the database and media, then "
                f"`dk {env_name} host provision` again to start the stack."
            ),
            file=sys.stderr,
        )
        return 0
    return start_stack(c, target)


def start_stack(c, target) -> int:
    """``host provision``'s last step: start the stack and show each unit's state."""
    from catalpa_tooling.fcos import host as h

    # The units tried at boot, before the secrets: clear their failures first.
    user_units, system_units = h.stack_units(c)
    if system_units:
        target.ssh(
            "core",
            "sudo systemctl reset-failed; sudo systemctl restart " + " ".join(system_units),
        )
    print(f"Starting {', '.join(user_units)} (first start pulls the images)…", file=sys.stderr)
    target.ssh(c.user, "systemctl --user reset-failed; systemctl --user start " + " ".join(user_units))
    r = target.ssh(
        c.user, "systemctl --user is-active " + " ".join(user_units), check=False
    )
    states = r.stdout.decode().split()
    for unit, state in zip(user_units, states, strict=False):
        print(f"  {unit}: {state}", file=sys.stderr)
    return 0 if r.returncode == 0 else 1


def shared_host_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dk host",
        description=(
            "A server shared by several envs, possibly of several projects. DIR is its folder "
            "(a host.yaml; each env names it with info.yaml `host:`). render writes "
            "DIR/generated/ (commit it), check compares it with a fresh render, ignition "
            "compiles generated/host.bu for the server's first boot. Every account is made "
            "then: a new account means a new server."
        ),
    )
    p.add_argument("host_dir", metavar="DIR", help="The server's folder, e.g. docker/hosts/shared-1.")
    sub = p.add_subparsers(dest="shared_host_command", required=True)
    sub.add_parser("render", help="Write DIR/generated/ from host.yaml.")
    sub.add_parser("check", help="Fail if DIR/generated/ differs from a fresh render.")
    ign = sub.add_parser("ignition", help="Compile DIR/generated/host.bu with Butane.")
    ign.add_argument("-o", "--output", metavar="FILE", help="Write here (default: stdout).")
    return p


def main_shared_host(argv: list[str]) -> int:
    """``dk host <dir> render|check|ignition``: needs no project (no tooling.yaml)."""
    from catalpa_tooling.fcos.shared_host import HostConfigError, load_host, render_host

    ns = shared_host_parser().parse_args(argv)
    host_dir = Path(ns.host_dir).resolve()
    command = ns.shared_host_command
    label = f"dk host {ns.host_dir} {command}"
    try:
        host = load_host(host_dir)
    except HostConfigError as exc:
        print(f"{label}: {exc}", file=sys.stderr)
        return 1
    gen_dir = host.generated_dir
    if command == "ignition":
        return _ignition(ns, gen_dir)
    files = render_host(host)
    if command == "render":
        changed = write_render(gen_dir, files)
        for line in changed:
            print(line)
        print(
            f"{ns.host_dir}/generated: {len(files)} files, {len(changed)} changed. Commit them; "
            f"the server gets them at its first boot only (`dk host {ns.host_dir} ignition`).",
            file=sys.stderr,
        )
        return 0
    diffs = compare_render(gen_dir, files)
    if diffs:
        print(
            f"{ns.host_dir}/generated differs from a fresh render "
            f"(run `dk host {ns.host_dir} render` and commit):",
            file=sys.stderr,
        )
        for line in diffs:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"{ns.host_dir}/generated: matches a fresh render.", file=sys.stderr)
    return 0


# --- a copy of an app that ships its own units (info.yaml app_copy:) ----------------------

#: ``dk <env> <verb>`` that only a copy of an app has.
APP_COPY_VERBS = ("deploy", "refresh-data")


def add_app_copy_verbs(sub: argparse._SubParsersAction) -> None:
    d = sub.add_parser("deploy", help="An app_copy env: send the commit and (re)start the copy.")
    d.add_argument(
        "--wait", type=int, default=60, metavar="MINUTES", help="How long to wait for its health page (default 60).",
    )  # fmt: skip
    f = sub.add_parser(
        "refresh-data",
        help="An app_copy env: replace its data with a fresh copy of its source, with the app's own "
        "refresh-data, then start it.",
    )
    f.add_argument(
        "--wait", type=int, default=60, metavar="MINUTES", help="How long to wait for its health page (default 60).",
    )  # fmt: skip
    _flag(f, "--yes", "-y", help="Don't ask.")


def route_app_copy(ns: argparse.Namespace, config: ProjectConfig, env_name: str) -> int | None:
    """An app_copy env's commands, or None when ``ns`` isn't one of them. Its own verbs are
    refused on every other env."""
    path = config.deploy_envs_dir / env_name / "info.yaml"
    info = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    cmd = getattr(ns, "env_command", None)
    if not isinstance(info, dict) or info.get("app_copy") is None:
        if cmd not in APP_COPY_VERBS:
            return None
        print(f"dk {env_name} {cmd}: only for a copy of an app (info.yaml `app_copy:`).", file=sys.stderr)
        return 2
    argv: list[str] = []
    if cmd in (None, "compose"):
        argv = list(getattr(ns, "implicit_compose_argv", None) or getattr(ns, "compose_argv", None) or [])
        cmd, argv = (argv[0], argv[1:]) if argv else (None, [])
    if cmd in ("info", "secrets") and getattr(ns, "secrets_command", None) != "push":
        return None  # info.yaml and credentials.yaml themselves: the same on every env
    if cmd not in ("deploy", "refresh-data", "ps", "logs"):
        print(
            f"dk {env_name}: an app_copy env runs `dk {env_name} deploy`, `refresh-data`, `ps` and `logs [unit…]` "
            "(deploy sends the secrets too).",
            file=sys.stderr,
        )
        return 2
    return _app_copy_command(ns, config, env_name, info, cmd, argv)


def _app_copy_command(
    ns, config: ProjectConfig, env_name: str, info: dict, cmd: str, argv: list[str]
) -> int:
    from catalpa_tooling.fcos import app_copy as ac
    from catalpa_tooling.fcos import host as h
    from catalpa_tooling.fcos.shared_host import PORTS_PER_SLOT, HostConfigError, load_host
    from catalpa_tooling.ssh_known_hosts import ensure_known_host

    label = f"dk {env_name} {cmd}"
    try:
        app = ac.parse_app_copy(info)
        if not info.get("host"):
            raise ac.AppCopyError("an app_copy env lives on a shared server: info.yaml needs host:")
        host = load_host((config.repo_root / str(info["host"])).resolve())
        account = host.accounts_of(config.meta.name, env_name).get("env")
        if account is None:
            raise ac.AppCopyError(f"{host.dir}/host.yaml has no account (role env) for {config.meta.name} {env_name}")
        if not account.names:
            raise ac.AppCopyError(f"{host.dir}/host.yaml gives account {account.name} no names")
        target = h.host_from_docker_host(info.get("docker_host"), getattr(ns, "host", None))
        dry_run = bool(getattr(ns, "dry_run", False))
        if cmd == "deploy":
            creds = _credentials(config, env_name)
            secrets = ac.secret_values(app, creds)
            registries = _follow_logins(app, creds, open_registries=host.insecure_registries)
            commit = ac.resolve_commit(config.repo_root, app.ref)
            declared = ac.read_declaration(config.repo_root, commit, app)
            app = ac.check_declaration(app, declared, secrets, account.names[0])
            tree = ac.archive(config.repo_root, commit)
            ac.check_ports(app, tree, range(account.port(0), account.port(PORTS_PER_SLOT - 1) + 1))
            if dry_run:
                print(
                    f"dry-run: would deploy {app.ref} ({commit[:12]}) as {app.target} to "
                    f"{account.name}@{target.address}, with secrets {', '.join(n for n, _v in secrets)}",
                    file=sys.stderr,
                )
                return 0
            command = ""
        elif cmd == "ps":
            command, follow = ac.ps_command(app), False
        elif cmd == "refresh-data":
            command, follow = ac.refresh_command(app), False
        else:
            command, follow = ac.logs_command(app, argv, prog=label)
        if command and dry_run:
            print(f"dry-run: would run as {account.name}@{target.address}: {command}", file=sys.stderr)
            return 0
        if ensure_known_host(target.address, port=target.port, recovery_env_name=env_name) != 0:
            return 1
        wait_s = max(0, int(getattr(ns, "wait", 60))) * 60
        if cmd == "refresh-data":
            from catalpa_tooling.cli_confirm import confirm_yes_default_no

            if not getattr(ns, "yes", False) and not confirm_yes_default_no(
                f"Replace the data of {app.set} copy {app.copy} on {target.address} (it stops meanwhile)? [y/N]: "
            ):
                return 1
            return ac.refresh_data(
                target, account.name, app, account_port=account.port(), name=account.names[0], wait_s=wait_s
            )
        if command:
            return target.stream(account.name, command, tty=follow and sys.stdin.isatty() and sys.stdout.isatty())
        return ac.deploy(
            target, account.name, app,
            account_uid=account.uid, account_port=account.port(), name=account.names[0],
            tree=tree, commit=commit,
            secrets=secrets, registries=registries, wait_s=wait_s,
        )  # fmt: skip
    except (ac.AppCopyError, HostConfigError, h.HostError) as exc:
        print(f"{label}: {exc}", file=sys.stderr)
        return 1


def _follow_logins(app, creds: dict, *, open_registries: tuple[str, ...]) -> dict[str, tuple[str, str]]:
    """{registry: (user, token)} for the images the copy follows. Docker Hub's public images and
    a test registry host.yaml lists under insecure_registries need none, but a login that is
    given is used there too."""
    from catalpa_tooling.fcos.app_copy import AppCopyError
    from catalpa_tooling.project_credentials import registry_login

    private = [r for r in app.follow_registries if r != "docker.io"]
    need = [r for r in private if r not in open_registries]
    login = registry_login(creds)
    if not need and login is not None:
        need = private
    if not need:
        return {}
    if login is None:
        raise AppCopyError(
            f"follow_images pulls from {', '.join(need)}: credentials.yaml needs registry_user and "
            "registry_token (one that can only read packages: it stays on the server)"
        )
    if len(need) > 1:
        raise AppCopyError(f"follow_images names {len(need)} registries ({', '.join(need)}), and there is one login")
    return {need[0]: login}
