"""``dk <env> render`` for a compose env that opted in (``render: true``).

Slice 1 of M7: the manifest and the host's storage section (``storage.volumes``). Nothing in
it is a secret, so it is the same whoever renders it and can be committed and compared byte
for byte."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.fcos.render import MANIFEST, Render, RenderError
from catalpa_tooling.storage_config import StorageConfigError, parse_storage_volumes_from_info

#: Under ``docker/envs/<env>/``, beside ``generated/fcos`` for a rendered quadlet host.
GENERATED_DIR = "generated/compose"
#: Bumped when the manifest's shape changes, so an old dk refuses a newer render.
MANIFEST_VERSION = 1


def generated_dir(config: ProjectConfig, env_name: str) -> Path:
    return config.deploy_envs_dir / env_name / GENERATED_DIR


def render_compose_env(config: ProjectConfig, env_name: str) -> Render:
    path = config.deploy_envs_dir / env_name / "info.yaml"
    if not path.is_file():
        raise RenderError(f"Missing {path}")
    info = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        specs = parse_storage_volumes_from_info(info, config)
    except StorageConfigError as exc:
        raise RenderError(str(exc)) from exc
    volumes = {}
    for key, spec in sorted(specs.items()):
        entry: dict = {"path": spec.path}
        if spec.digitalocean is not None:
            do = spec.digitalocean
            entry["digitalocean"] = {
                k: v
                for k, v in (("name", do.name), ("size_gib", do.size_gib), ("filesystem", do.filesystem))
                if v is not None
            }
        volumes[key] = entry
    manifest = {
        "version": MANIFEST_VERSION,
        "runtime": "compose",
        "env": env_name,
        "storage": {"volumes": volumes},
        "install": [],
    }
    return Render(files={MANIFEST: json.dumps(manifest, indent=2) + "\n"}, compose_file="")
