"""Default and explicit S3 bucket names (#166)."""

from __future__ import annotations

import dataclasses

import pytest

from catalpa_tooling.bucket_names import BucketNameError, default_bucket_name, validate_bucket_name
from catalpa_tooling.dc_backup.provision import GarageProvisionError, garage_backup_defaults
from catalpa_tooling.doctl_spaces_provision import EnvSpacesError, spaces_backup_defaults


def _named(config, name: str):
    return dataclasses.replace(config, meta=dataclasses.replace(config.meta, name=name))


def test_default_bucket_name_cleans_underscores_and_case() -> None:
    assert default_bucket_name("birth_registration", "-backups") == "birth-registration-backups"
    assert default_bucket_name("Birth_Registration") == "birth-registration"
    assert default_bucket_name("my.app_x!") == "my.app-x"


def test_default_bucket_name_keeps_a_valid_dotted_name() -> None:
    """A project `foo.bar` defaulted to the valid `foo.bar-backups` before; a different name would
    be a different, empty bucket."""
    assert default_bucket_name("foo.bar", "-backups") == "foo.bar-backups"
    assert default_bucket_name("foo..bar-.baz") == "foo.bar.baz"
    assert default_bucket_name("a-.-b") == "a.b"


def test_validate_rejects_dot_next_to_hyphen() -> None:
    for bad in ("my.-site", "my-.site", "my..site"):
        with pytest.raises(BucketNameError):
            validate_bucket_name(bad)


def test_default_bucket_name_hyphen_only_is_unchanged() -> None:
    assert default_bucket_name("my-site", "-backups") == "my-site-backups"
    assert default_bucket_name("my-site") == "my-site"


def test_default_bucket_name_fits_length_and_ends_cleanly() -> None:
    name = default_bucket_name("a" * 30 + "-" + "b" * 60, "-backups")
    assert len(name) <= 63
    assert name.endswith("-backups")
    assert default_bucket_name("a" * 62 + "-b").endswith("a")


def test_default_bucket_name_unusable_project_is_an_error() -> None:
    with pytest.raises(BucketNameError):
        default_bucket_name("___")


@pytest.mark.parametrize("bad", ["birth_registration", "Upper", "-lead", "trail-", "ab", "a" * 64, "a..b", "10.0.0.1"])
def test_validate_bucket_name_rejects(bad: str) -> None:
    with pytest.raises(BucketNameError):
        validate_bucket_name(bad)


@pytest.mark.parametrize("good", ["abc", "birth-registration", "my.bucket-1"])
def test_validate_bucket_name_accepts(good: str) -> None:
    assert validate_bucket_name(good) == good


def test_garage_default_bucket_is_sanitised(minimal_project) -> None:
    d = garage_backup_defaults(_named(minimal_project, "birth_registration"), "prod")
    assert d.bucket == "birth-registration-backups"
    assert d.key_name == "birth_registration-prod-backup"


def test_garage_explicit_bucket_is_rejected_not_rewritten(minimal_project) -> None:
    with pytest.raises(GarageProvisionError, match="--bucket"):
        garage_backup_defaults(minimal_project, "prod", bucket="Bad_Name")
    assert garage_backup_defaults(minimal_project, "prod", bucket="good-name").bucket == "good-name"


def test_spaces_default_bucket_is_sanitised(minimal_project) -> None:
    d = spaces_backup_defaults(_named(minimal_project, "birth_registration"), "prod")
    assert d.bucket == "birth-registration"
    assert d.write_key_name == "birth-registration-prod-write"


def test_spaces_hyphen_only_project_unaffected(minimal_project) -> None:
    assert spaces_backup_defaults(_named(minimal_project, "my-site"), "prod").bucket == "my-site"


def test_spaces_explicit_bucket_is_rejected(minimal_project) -> None:
    info = minimal_project.deploy_envs_dir / "prod" / "info.yaml"
    info.parent.mkdir(parents=True, exist_ok=True)
    info.write_text("spaces:\n  bucket: Bad_Name\n", encoding="utf-8")
    with pytest.raises(EnvSpacesError, match="digitalocean.spaces.bucket"):
        spaces_backup_defaults(minimal_project, "prod")
    info.write_text("spaces:\n  bucket: good-name\n", encoding="utf-8")
    assert spaces_backup_defaults(minimal_project, "prod").bucket == "good-name"
