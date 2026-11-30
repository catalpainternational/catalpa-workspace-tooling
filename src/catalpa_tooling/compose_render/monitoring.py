"""The Zabbix agent of a compose host as committed files (``monitoring: zabbix``).

What ``dk <env> zabbix install`` writes today: the agent's systemd unit, its userparameters file
and its env file. The unit and userparameters are plain committed files. The env file is
*merged*: the render owns the named keys it lists and ``apply`` overwrites those, keeping any
other key on the host (a host-made ``ZBX_*`` setting, a comment). Credential values (the TLS PSK
and its identity) never enter the render: they go in a second, pushed ``zabbix-agent2.secret.env``
that the unit reads after the first."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.quadlets import SECRET_MARK, has_secret
from catalpa_tooling.fcos.render import RenderError

HEADER = "# Managed by dk (docs/M7_COMPOSE_RENDER.md): the keys listed here are set by `dk <env> apply`;\n# other keys on the host are kept.\n"
SECRET_PREFIX = SECRET_MARK.split("{")[0]


@dataclass
class MonitoringFiles:
    files: dict[str, str] = field(default_factory=dict)
    install: list[dict] = field(default_factory=list)
    merge_env: dict[str, dict] = field(default_factory=dict)
    """Host path → ``{"file": render path, "mode": "0600"}``: merged on the host, not copied."""
    secret_files: dict[str, dict] = field(default_factory=dict)
    services: list[str] = field(default_factory=list)
    service_files: dict[str, list[str]] = field(default_factory=dict)
    """Service → the host paths it reads: it restarts when one of them changes."""


def parse_env_text(text: str) -> dict[str, str]:
    keys: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, _, v = s.partition("=")
            keys[k.strip()] = v.strip()
    return keys


def merge_env_text(host: str | None, owned: dict[str, str]) -> str:
    """``host`` with each owned key set to its value, in place when present, appended when not.
    Every other line (keys, comments, order) is kept."""
    if host is None:
        return "".join(f"{k}={v}\n" for k, v in owned.items())
    seen: set[str] = set()
    out = []
    for line in host.splitlines():
        s = line.strip()
        key = s.partition("=")[0].strip() if s and not s.startswith("#") and "=" in s else None
        if key in owned:
            if key not in seen:
                out.append(f"{key}={owned[key]}")
                seen.add(key)
            continue  # a repeated owned key is dropped
        out.append(line)
    out += [f"{k}={v}" for k, v in owned.items() if k not in seen]
    return "\n".join(out) + "\n"


def monitoring_files(
    config: ProjectConfig,
    env: dict[str, str],
    zbx_env: dict[str, str],
    *,
    config_dir: str,
    restic_secret_file: str | None = None,
) -> MonitoringFiles:
    from catalpa_tooling import zabbix_systemd as z

    if not config.has_ops or config.ops.zabbix is None:
        raise RenderError(
            "monitoring: zabbix, but tooling.yaml has no ops.zabbix (the agent's unit and "
            "userparams file names)"
        )
    gid_raw = (zbx_env.get("ZABBIX_DOCKER_GROUP_GID") or "").strip()
    if not gid_raw.isdigit():
        raise RenderError(
            "monitoring: zabbix needs the host's docker group id, which a render can't look up: "
            "set `zabbix_docker_group_gid: <gid>` under `env:` in info.yaml "
            "(`getent group docker` on the host)"
        )
    site_host = z.hostname_from_site_origin(env.get("SITE_ORIGIN"))
    hostname = (zbx_env.get("ZBX_HOSTNAME") or "").strip() or site_host
    if not hostname:
        raise RenderError("monitoring: zabbix needs zbx_hostname (or a site_origin to take it from)")

    owned = {
        "ZBX_SERVER_HOST": (zbx_env.get("ZBX_SERVER_HOST") or "").strip() or z.DEFAULT_ZBX_SERVER_HOST,
        "ZBX_HOSTNAME": hostname,
        "ZBX_ACTIVE_ALLOW": "true" if z._active_allow_from_env(zbx_env) else "false",
    }
    secret_keys: list[str] = []
    for key, value in sorted(zbx_env.items()):
        if not key.startswith("ZBX_") or key in z.ZBX_ENV_RESERVED_FOR_MERGE:
            continue
        if SECRET_PREFIX in value:
            if not value.startswith(SECRET_PREFIX) or not value.endswith("@@") or value.count(SECRET_PREFIX) != 1:
                raise RenderError(f"{key}: a credential inside a longer value can't be a secret")
            secret_keys.append(key)
        else:
            owned[key] = value
    if "ZBX_TLSPSK" in secret_keys and "ZBX_TLSPSKIDENTITY" in secret_keys and "ZBX_TLSCONNECT" not in owned:
        owned["ZBX_TLSCONNECT"] = "psk"
    z.ensure_zbx_metadata_tokens(owned, target="app")

    z._apply_config_globals(config)
    unit_name = z.UNIT_NAME
    env_dest = str(z.ENV_FILE)
    secret_dest = str(z.ENV_DIR / "zabbix-agent2.secret.env")
    userparams_dest = str(z.USERPARAMS_FILE)
    unit_dest = f"/etc/systemd/system/{unit_name}"
    image = (zbx_env.get("ZABBIX_IMAGE") or "").strip() or z.DEFAULT_IMAGE

    out = MonitoringFiles()
    unit = z._unit_file_content(
        image=image,
        docker_group_gid=int(gid_raw),
        secret_env_file=Path(secret_dest) if secret_keys else None,
    )
    userparams = _userparams(
        z.render_userparams_conf({**env, **zbx_env}, target="app"),
        restic_env_file=z.DEFAULT_ZABBIX_RESTIC_DOCKER_ENV_FILE,
        restic_secret_file=restic_secret_file,
    )
    for file, dest, text in (
        (f"zabbix/{unit_name}", unit_dest, unit),
        (f"zabbix/{Path(userparams_dest).name}", userparams_dest, userparams),
    ):
        out.files[file] = text
        out.install.append({"file": file, "dest": dest, "owner": "root", "mode": "0644"})
    env_file = "zabbix/zabbix-agent2.docker.env"
    out.files[env_file] = HEADER + "".join(f"{k}={v}\n" for k, v in sorted(owned.items()))
    out.merge_env[env_dest] = {"file": env_file, "mode": "0600"}
    reads = [unit_dest, userparams_dest, env_dest]
    if secret_keys:
        out.secret_files[secret_dest] = {"kind": "zabbix", "mode": "0600", "keys": secret_keys}
        reads.append(secret_dest)
    out.services.append(unit_name)
    out.service_files[unit_name] = reads
    return out


def _userparams(text: str, *, restic_env_file: str, restic_secret_file: str | None) -> str:
    """The userparameters file as a rendered host has it: its header says who manages it, and the
    restic item reads the pushed secret file too (the repository and password are no longer in
    the committed env file)."""
    out = []
    for line in text.splitlines():
        if line.startswith("# Managed by `uv run dk <env> zabbix install`."):
            line = "# Managed by dk (docs/M7_COMPOSE_RENDER.md): `dk <env> render` and `apply`."
        elif line.startswith("# Regenerate after changing"):
            continue
        elif restic_secret_file and line.startswith("UserParameter=restic.snapshots,"):
            line = line.replace(
                f"--env-file {restic_env_file} ", f"--env-file {restic_env_file} --env-file {restic_secret_file} ", 1
            )
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def secret_keys_marked(values: dict[str, str]) -> list[str]:
    return sorted(k for k, v in values.items() if has_secret(v))
