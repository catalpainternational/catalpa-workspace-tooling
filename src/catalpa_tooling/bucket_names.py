"""S3-style bucket names (AWS S3, DigitalOcean Spaces, Garage): derive a default, validate a given one."""

from __future__ import annotations

import re

BUCKET_NAME_MIN_LEN = 3
BUCKET_NAME_MAX_LEN = 63

_VALID_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$")
_IPV4_LIKE_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


class BucketNameError(ValueError):
    """A bucket name S3-compatible stores would refuse."""


def validate_bucket_name(name: str, *, source: str = "bucket name") -> str:
    """Return ``name`` when S3 accepts it, else raise ``BucketNameError`` (never rewrites it)."""
    problem = None
    if not BUCKET_NAME_MIN_LEN <= len(name) <= BUCKET_NAME_MAX_LEN:
        problem = f"must be {BUCKET_NAME_MIN_LEN}-{BUCKET_NAME_MAX_LEN} characters long"
    elif not _VALID_BUCKET_RE.fullmatch(name):
        problem = (
            "may only contain lowercase letters, digits, '-' and '.' "
            "(no underscores) and must start and end with a letter or digit"
        )
    elif ".." in name or ".-" in name or "-." in name or _IPV4_LIKE_RE.fullmatch(name):
        problem = "must not contain '..', '.-' or '-.', or look like an IP address"
    if problem:
        raise BucketNameError(f"Invalid {source} {name!r}: {problem}.")
    return name


def default_bucket_name(project: str, suffix: str = "") -> str:
    """A valid bucket name derived from the project name: ``<project><suffix>``.

    Cleaned like volume names: lowercase, ``_`` to ``-``, other invalid characters dropped, but
    a ``.`` is kept (a project ``foo.bar`` always defaulted to the valid ``foo.bar-backups``, and
    a different bucket would be a different, empty repository). A run of hyphens and dots with
    a dot in it becomes one dot, other runs one hyphen. The project part is cut so the whole
    name fits S3's length limit. A name that is already valid (lowercase letters, digits, hyphens
    and single dots) comes back as ``project + suffix``.
    """
    base = re.sub(r"[^a-z0-9.-]", "", project.strip().lower().replace("_", "-"))
    base = re.sub(r"[.-]*\.[.-]*", ".", base)
    base = re.sub(r"-+", "-", base).strip("-.")
    base = base[: BUCKET_NAME_MAX_LEN - len(suffix)].rstrip("-.")
    return validate_bucket_name(f"{base}{suffix}", source=f"default bucket name for project {project!r}")
