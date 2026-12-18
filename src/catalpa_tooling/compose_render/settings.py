"""``render:`` in an env's ``info.yaml``: whether a compose env's host files are rendered."""

from __future__ import annotations

from typing import Any

from catalpa_tooling.fcos.settings import FcosConfigError, runtime_of


class RenderSettingError(ValueError):
    pass


def render_enabled(info: dict[str, Any]) -> bool:
    """True when this compose env opted in with ``render: true``.

    False when absent. A quadlet env's host is always rendered, so the key is refused there."""
    raw = info.get("render")
    try:
        runtime = runtime_of(info)
    except FcosConfigError as exc:
        raise RenderSettingError(str(exc)) from exc
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise RenderSettingError(f"render: {raw!r} isn't a value it takes: use true or false")
    if runtime == "quadlet":
        raise RenderSettingError(
            "render: isn't a setting on a `runtime: quadlet` env: its host is always rendered"
        )
    return raw
