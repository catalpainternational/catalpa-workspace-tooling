"""Render bundled DigitalOcean cloud-config templates."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from catalpa_tooling.config import DEFAULT_BUILD_TIME_ZONE

DEFAULT_TIMEZONE = DEFAULT_BUILD_TIME_ZONE

#: The ID of the ``docker`` group on a droplet this cloud-config builds. System range (below 1000),
#: and far from the top, where the system IDs of packages are handed out downwards from 999 (a
#: fresh Ubuntu 24.04 droplet's Docker group got 987 to 999). ``host create`` records it in
#: ``info.yaml`` (``docker_group_gid``) so a render knows it; changing this number changes only
#: hosts built afterwards.
DOCKER_GROUP_GID = 900


def bootstrap_template_path() -> Path:
    """Path to the shipped ``droplet-bootstrap.yaml`` template."""
    return Path(files("catalpa_tooling").joinpath("cloud_config/droplet-bootstrap.yaml"))


def render_droplet_bootstrap(*, timezone: str = DEFAULT_TIMEZONE) -> str:
    """Return cloud-config user-data for a standard Docker deploy droplet."""
    tz = timezone.strip()
    if not tz:
        raise ValueError("timezone must be non-empty")
    template = bootstrap_template_path().read_text(encoding="utf-8")
    if "{timezone}" not in template:
        raise RuntimeError("droplet-bootstrap.yaml must contain {timezone} placeholder")
    if "{docker_gid}" not in template:
        raise RuntimeError("droplet-bootstrap.yaml must contain {docker_gid} placeholder")
    rendered = template.replace("{timezone}", tz).replace("{docker_gid}", str(DOCKER_GROUP_GID))
    first_line = rendered.splitlines()[0] if rendered else ""
    if first_line.strip() != "#cloud-config":
        raise RuntimeError("droplet-bootstrap.yaml must start with #cloud-config")
    return rendered
