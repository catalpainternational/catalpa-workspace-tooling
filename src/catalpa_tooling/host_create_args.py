"""The options of ``dk <env> host create``, declared once (#162).

Two commands share the name: a compose host (cloud-config droplet) and a rendered host
(``runtime: quadlet``, Ignition droplet). Which one runs depends on the env's ``info.yaml``, which
the argument parser can't read, so ``dk <env> host create -h`` and shell completion show the union
(each option says which hosts it is for), while each command still parses only its own options with
``add_host_create_arguments(parser, runtime)``: one declaration, so the three can't drift.
"""

from __future__ import annotations

import argparse
from typing import Any, NoReturn

#: (flags, dest, add_argument kwargs, {runtime: help}). ``compose`` or ``quadlet`` missing from
#: the help dict: the option is not for that host.
_OPTIONS: list[tuple[tuple[str, ...], str, dict[str, Any], dict[str, str]]] = [
    (
        ("--project",), "project", {"metavar": "NAME|UUID"},
        {"compose": "Project name or UUID (default: digitalocean.* in tooling.yaml)",
         "quadlet": "Project name or UUID (default: digitalocean.* in tooling.yaml)"},
    ),
    (
        ("--size",), "size", {"metavar": "SIZE"},
        {"compose": "Droplet size slug (default: info.yaml digitalocean.size, then tooling.yaml)",
         "quadlet": "Droplet size slug (default: info.yaml digitalocean.size, then tooling.yaml)"},
    ),
    (
        ("--image",), "image", {"metavar": "IMAGE"},
        {"union": "Image: a slug (compose host) or the account's Fedora CoreOS image ID (rendered host); default: info.yaml digitalocean.image, then tooling.yaml",
         "compose": "Image slug (default: info.yaml digitalocean.image, then tooling.yaml, then ubuntu-24-04-x64)",
         "quadlet": "The account's Fedora CoreOS image ID (default: digitalocean.image in info.yaml, then tooling.yaml)"},
    ),
    (
        ("--region",), "region", {"metavar": "REGION"},
        {"compose": "Region slug (default: info.yaml digitalocean.region, then tooling.yaml)",
         "quadlet": "Region slug (default: info.yaml digitalocean.region, then tooling.yaml)"},
    ),
    (
        ("--ssh-key",), "ssh_keys",
        {"action": "append", "default": [], "metavar": "ID|FINGERPRINT"},
        {"union": "SSH key ID or fingerprint (repeatable; default: the account's keys)",
         "compose": "SSH key ID or fingerprint (repeatable; default: all keys from host doctl)",
         "quadlet": "DigitalOcean requires one; it gets no login (Ignition sets the keys). Default: the account's (repeatable)"},
    ),
    (
        ("--timezone",), "timezone", {"metavar": "TZ"},
        {"compose": "IANA timezone (default: {tz} or digitalocean.timezone)"},
    ),
    (
        ("--context",), "context", {"metavar": "CONTEXT"},
        {"compose": "doctl authentication context", "quadlet": "doctl authentication context"},
    ),
    (
        ("--dry-run",), "dry_run", {"action": "store_true"},
        {"union": "Print the plan and create nothing (compose: cloud-config and doctl command too)",
         "compose": "Print the plan (cloud-config, doctl command, and the steps after the droplet exists); create and patch nothing",
         "quadlet": "Show the plan; create nothing"},
    ),
    (
        ("--no-monitoring",), "no_monitoring", {"action": "store_true"},
        {"compose": "Omit --enable-monitoring (default: install DO metrics agent)"},
    ),
    (
        ("--no-reuse-existing",), "no_reuse_existing", {"action": "store_true"},
        {"compose": "Fail if the env droplet already exists instead of finishing provisioning"},
    ),
    (
        ("--no-start",), "no_start", {"action": "store_true"},
        {"quadlet": "Provision but don't start the stack: restore the database and media first, "
                    "then `host provision` starts it"},
    ),
    (
        ("--no-provision",), "no_provision", {"action": "store_true"},
        {"quadlet": "Stop once the droplet and DNS exist"},
    ),
    (
        ("--no-dns",), "no_dns", {"action": "store_true"},
        {"quadlet": "Do everything except the DNS records (and the host-key alias for a hostname "
                    "docker_host), so a live name keeps pointing where it does (pre-building a host); "
                    "an IP docker_host still follows the new droplet. `dk <env> host --sync-dns` does the rest later"},
    ),
    (
        ("--empty",), "empty", {"action": "store_true"},
        {"quadlet": "Start with no data even on a new volume: don't restore backups (a new env, a clean test)"},
    ),
    # Hidden: refused by `cmd_env_host_create` with its own message ("always waits"), as before #162.
    (("--wait",), "wait", {"action": "store_true"}, {"hidden": argparse.SUPPRESS}),
    (("--no-wait",), "no_wait", {"action": "store_true"}, {"hidden": argparse.SUPPRESS}),
]  # fmt: skip

_RUNTIME_NAME = {"compose": "compose hosts", "quadlet": "rendered hosts (runtime: quadlet)"}


def _union_help(helps: dict[str, str]) -> str:
    if "hidden" in helps:
        return argparse.SUPPRESS
    if "union" in helps:
        return helps["union"]
    helps = {r: t for r, t in helps.items() if r in _RUNTIME_NAME}
    if len(helps) == 1:
        (runtime, text), = helps.items()
        return f"{text} [{_RUNTIME_NAME[runtime]} only]"
    if len(set(helps.values())) == 1:
        return next(iter(helps.values()))
    return "; ".join(f"{_RUNTIME_NAME[r]}: {t}" for r, t in helps.items()).replace("%", "%%")


def add_host_create_arguments(
    parser: argparse.ArgumentParser, runtime: str | None = None, *, prefix: str = ""
) -> None:
    """Add the options for ``runtime`` (``"compose"``, ``"quadlet"``), or all of them (``None``).

    ``prefix`` goes before every ``dest``, for a parser whose namespace is shared (the ``dk``
    env parser)."""
    for flags, dest, kwargs, helps in _OPTIONS:
        if runtime is not None and runtime not in helps:
            continue  # (the hidden --wait/--no-wait are in the union only)
        text = _union_help(helps) if runtime is None else helps[runtime]
        if "{tz}" in text:
            from catalpa_tooling.cloud_config.render import DEFAULT_TIMEZONE

            text = text.replace("{tz}", DEFAULT_TIMEZONE)
        parser.add_argument(*flags, dest=f"{prefix}{dest}", help=text, **kwargs)


class HostCreateParser(argparse.ArgumentParser):
    """Keeps the hidden ``--wait`` / ``--no-wait`` out of an "ambiguous option" message.

    They still match an abbreviation, as before; they are only not offered as a candidate."""

    _HIDDEN = frozenset(f for flags, _d, _k, helps in _OPTIONS if "hidden" in helps for f in flags)

    def error(self, message: str) -> NoReturn:
        head, sep, tail = message.partition(" could match ")
        if sep and head.startswith("ambiguous option: "):
            shown = [m for m in tail.split(", ") if m not in self._HIDDEN]
            if len(shown) > 1:
                message = head + sep + ", ".join(shown)
        super().error(message)


def host_create_argv(ns: argparse.Namespace, *, prefix: str = "host_create_") -> list[str]:
    """The ``host create`` command line a parsed namespace stands for: what each runtime's own
    parser reads (``cmd_env_host_create`` takes an argv, as ``dk digoc droplets create`` also
    passes one)."""
    out: list[str] = []
    for flags, dest, kwargs, _helps in _OPTIONS:
        value = getattr(ns, f"{prefix}{dest}", None)
        if kwargs.get("action") == "store_true":
            if value:
                out.append(flags[0])
        elif kwargs.get("action") == "append":
            for item in value or []:
                out.extend([flags[0], item])
        elif value is not None:
            out.extend([flags[0], value])
    return out
