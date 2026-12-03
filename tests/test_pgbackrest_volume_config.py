"""Tests for pgbackrest_volume_config (run: uv run python -m unittest discover -s tests -v)."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from catalpa_tooling.config import load_project_config
from catalpa_tooling.pgbackrest_volume_config import (
    _compose_db_platform_args,
    _docker_run_volume_work_args,
    _image_platform,
    PgbackrestRepoSettings,
    caddy_data_volume_name,
    conflict_error_message,
    db_compose_volume_names,
    django_media_volume_name,
    ensure_db_compose_volumes,
    ensure_pgbackrest_conf_before_restore,
    ensure_postgres_data_volume,
    expected_pgbackrest_repo_settings,
    external_stack_volume_names,
    materialize_configs,
    minimal_pgbackrest_baseline,
    PgbackrestProbeUnavailable,
    pgbackrest_managed_conf_materialized,
    pgbackrest_stanza_exists_in_repo,
    pgdata_volume_mount,
    read_managed_pgbackrest_repo_settings,
    postgres_data_volume_name,
    remove_all_external_stack_volumes,
    remove_wipe_data_volumes,
    postgres_image_from_env,
    render_pgbackrest_ini,
    render_postgres_archive_conf,
    repo_settings_match,
    resolve_mode,
    run_pgbackrest_stanza_create,
    stanza_create_allowed,
    volume_names,
    _parse_pgbackrest_managed_ini,
)

_MINIMAL_CONFIG = load_project_config(
    Path(__file__).resolve().parent / "fixtures" / "minimal_project"
)


def _sample_read_env() -> dict[str, str]:
    return {
        "COMPOSE_PROJECT_NAME": "app_compose",
        "PGBR_S3_READ_BUCKET": "backups",
        "PGBR_S3_READ_REGION": "sgp1",
        "PGBR_S3_READ_KEY": "key",
        "PGBR_S3_READ_SECRET": "secret",
        "PGBR_S3_READ_REPO_PATH": "/app/prod/pgbackrest",
        "PGBR_S3_READ_STANZA": "main",
    }


class TestPgbackrestVolumeConfig(unittest.TestCase):
    def test_resolve_mode_none(self) -> None:
        self.assertEqual(resolve_mode({}), "none")
        self.assertEqual(resolve_mode({"PGBR_S3_WRITE_BUCKET": ""}), "none")

    def test_resolve_mode_write(self) -> None:
        self.assertEqual(
            resolve_mode({"PGBR_S3_WRITE_BUCKET": "b"}),
            "write",
        )

    def test_resolve_mode_read(self) -> None:
        self.assertEqual(
            resolve_mode({"PGBR_S3_READ_BUCKET": "b"}),
            "read",
        )

    def test_stanza_create_allowed_write_only(self) -> None:
        self.assertFalse(stanza_create_allowed({}))
        self.assertFalse(stanza_create_allowed({"PGBR_S3_READ_BUCKET": "b"}))
        self.assertFalse(
            stanza_create_allowed(
                {"PGBR_S3_WRITE_BUCKET": "w", "PGBR_S3_READ_BUCKET": "r"}
            )
        )
        self.assertTrue(stanza_create_allowed({"PGBR_S3_WRITE_BUCKET": "b"}))

    def test_conflict_error_message(self) -> None:
        self.assertIsNone(conflict_error_message({}))
        self.assertIsNone(
            conflict_error_message({"PGBR_S3_WRITE_BUCKET": "x"})
        )
        msg = conflict_error_message(
            {
                "PGBR_S3_WRITE_BUCKET": "w",
                "PGBR_S3_READ_BUCKET": "r",
            }
        )
        self.assertIsNotNone(msg)
        assert msg is not None
        self.assertIn("mutually exclusive", msg)

    def test_volume_names(self) -> None:
        cfg = _MINIMAL_CONFIG
        self.assertEqual(
            volume_names({}, config=cfg),
            ("app_compose_postgres_conf", "app_compose_pgbackrest_conf"),
        )
        self.assertEqual(
            volume_names({"COMPOSE_PROJECT_NAME": "myproj"}, config=cfg),
            ("myproj_postgres_conf", "myproj_pgbackrest_conf"),
        )

    def test_postgres_data_volume_name(self) -> None:
        cfg = _MINIMAL_CONFIG
        self.assertEqual(
            postgres_data_volume_name({}, config=cfg),
            "app_compose_postgres_data",
        )
        self.assertEqual(
            postgres_data_volume_name(
                {"COMPOSE_PROJECT_NAME": "app_compose_local_deploy"}, config=cfg
            ),
            "app_compose_local_deploy_postgres_data",
        )

    def test_postgres_data_volume_name_custom_key(self) -> None:
        from catalpa_tooling.config import PgbackrestOpsConfig

        cfg = MagicMock()
        cfg.ops.pgbackrest = PgbackrestOpsConfig(
            postgres_conf="x.conf",
            pgbackrest_conf="y.conf",
            default_registry="ghcr.io/example",
            restore_temp_prefix="pfx_",
            data_volume="db_data",
            pg1_path="/var/lib/postgresql/18/docker",
        )
        self.assertEqual(
            postgres_data_volume_name({"COMPOSE_PROJECT_NAME": "myproj"}, config=cfg),
            "myproj_db_data",
        )

    def test_django_media_and_caddy_volume_names(self) -> None:
        cfg = _MINIMAL_CONFIG
        self.assertEqual(
            django_media_volume_name({}, config=cfg),
            "app_compose_django_media",
        )
        self.assertEqual(
            django_media_volume_name({"COMPOSE_PROJECT_NAME": "myproj"}, config=cfg),
            "myproj_django_media",
        )
        self.assertEqual(caddy_data_volume_name({}, config=cfg), "app_compose_caddy_data")
        self.assertEqual(
            caddy_data_volume_name({"COMPOSE_PROJECT_NAME": "myproj"}, config=cfg),
            "myproj_caddy_data",
        )

    def test_external_stack_volume_names(self) -> None:
        cfg = _MINIMAL_CONFIG
        self.assertEqual(
            external_stack_volume_names({}, config=cfg),
            (
                "app_compose_postgres_data",
                "app_compose_django_media",
                "app_compose_caddy_data",
                "app_compose_postgres_conf",
                "app_compose_pgbackrest_conf",
            ),
        )

    def test_postgres_image_from_env(self) -> None:
        cfg = _MINIMAL_CONFIG
        self.assertEqual(
            postgres_image_from_env({}, config=cfg),
            "ghcr.io/example/app/app-db:latest",
        )
        self.assertEqual(
            postgres_image_from_env(
                {"STACK_IMAGE_REGISTRY": "reg.example/x", "STACK_IMAGE_TAG": "v1"},
                config=cfg,
            ),
            "reg.example/x/app-db:v1",
        )
        self.assertEqual(
            postgres_image_from_env({"Postgres_IMAGE": "custom:local"}, config=cfg),
            "custom:local",
        )

    def test_render_pgbackrest_write(self) -> None:
        vm = {
            "BUCKET": "mybucket",
            "REGION": "eu-west-1",
            "KEY": "k",
            "SECRET": "s",
            "REPO_PATH": "/repo",
            "STANZA": "main",
            "ENDPOINT": "https://s3.example.com",
        }
        text = render_pgbackrest_ini("write", vm, {})
        self.assertIn("repo1-type=s3", text)
        self.assertIn("repo1-s3-bucket=mybucket", text)
        self.assertIn("repo1-s3-endpoint=https://s3.example.com", text)
        self.assertNotIn("repo1-s3-uri-style", text)
        self.assertNotIn("repo1-storage-verify-tls", text)
        self.assertIn("repo1-bundle=y", text)
        self.assertIn("repo1-block=y", text)
        self.assertIn("process-max=2", text)
        self.assertIn("archive-async=y", text)
        self.assertIn("repo1-retention-full-type=time", text)
        self.assertIn("repo1-retention-full=30", text)
        self.assertIn("[global:archive-push]", text)
        self.assertIn("compress-level=3", text)
        self.assertIn("[main]", text)
        self.assertIn("pg1-path=/var/lib/postgresql/18/docker", text)

    def test_render_pgbackrest_write_uri_style_and_verify_tls(self) -> None:
        vm = {
            "BUCKET": "indmo-backups",
            "REGION": "garage",
            "KEY": "k",
            "SECRET": "s",
            "REPO_PATH": "/indmo/prod/pgbackrest",
            "STANZA": "main",
            "ENDPOINT": "s3.backup.internal",
            "URI_STYLE": "path",
            "VERIFY_TLS": "n",
        }
        text = render_pgbackrest_ini("write", vm, {})
        self.assertIn("repo1-s3-endpoint=s3.backup.internal", text)
        self.assertIn("repo1-s3-uri-style=path", text)
        self.assertIn("repo1-storage-verify-tls=n", text)

    def test_render_pgbackrest_write_retention_override(self) -> None:
        vm = {
            "BUCKET": "b",
            "REGION": "r",
            "KEY": "k",
            "SECRET": "s",
            "REPO_PATH": "/p",
            "STANZA": "main",
            "RETENTION_FULL": "14",
        }
        text = render_pgbackrest_ini("write", vm, {})
        self.assertIn("repo1-retention-full=14", text)

    def test_render_pgbackrest_tuning_env_override(self) -> None:
        vm = {
            "BUCKET": "b",
            "REGION": "r",
            "KEY": "k",
            "SECRET": "s",
            "REPO_PATH": "/p",
            "STANZA": "main",
        }
        text = render_pgbackrest_ini(
            "write",
            vm,
            {"PGBR_PROCESS_MAX": "8", "PGBR_REPO1_BUNDLE": "no"},
        )
        self.assertIn("process-max=8", text)
        self.assertIn("repo1-bundle=n", text)

    def test_render_pgbackrest_start_fast_only_when_asked_for(self) -> None:
        vm = {"BUCKET": "b", "REGION": "r", "KEY": "k", "SECRET": "s", "REPO_PATH": "/p", "STANZA": "main"}
        self.assertNotIn("start-fast", render_pgbackrest_ini("write", vm, {}))
        self.assertNotIn("start-fast", render_pgbackrest_ini("write", vm, {"PGBR_START_FAST": "no"}))
        self.assertIn("start-fast=y", render_pgbackrest_ini("write", vm, {"PGBR_START_FAST": "y"}))

    def test_render_pgbackrest_read_includes_tuning_defaults(self) -> None:
        vm = {
            "BUCKET": "b",
            "REGION": "r",
            "KEY": "k",
            "SECRET": "s",
            "REPO_PATH": "/p",
            "STANZA": "st",
        }
        text = render_pgbackrest_ini("read", vm, {})
        self.assertIn("repo1-retention-full=30", text)
        self.assertIn("compress-level=3", text)

    def test_render_postgres_archive(self) -> None:
        self.assertIn(
            "archive_command = 'pgbackrest --stanza=main archive-push %p'",
            render_postgres_archive_conf("main"),
        )

    def test_minimal_baseline(self) -> None:
        self.assertIn("[global]", minimal_pgbackrest_baseline())

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_ensure_postgres_data_volume_skips_create_when_present(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0)
        self.assertEqual(ensure_postgres_data_volume({}, config=_MINIMAL_CONFIG), 0)
        mock_run.assert_called_once()
        self.assertEqual(mock_run.call_args[0][0][:3], ["docker", "volume", "inspect"])

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_ensure_postgres_data_volume_creates_when_missing(self, mock_run: MagicMock) -> None:
        mock_run.side_effect = [
            MagicMock(returncode=1),
            MagicMock(returncode=0),
        ]
        env = {"COMPOSE_PROJECT_NAME": "jid-full"}
        self.assertEqual(ensure_postgres_data_volume(env, config=_MINIMAL_CONFIG), 0)
        self.assertEqual(mock_run.call_count, 2)
        create_cmd = mock_run.call_args_list[1][0][0]
        self.assertEqual(create_cmd[:3], ["docker", "volume", "create"])
        self.assertIn(
            "com.docker.compose.project=jid-full",
            create_cmd,
        )
        self.assertIn(
            "com.docker.compose.volume=postgres_data",
            create_cmd,
        )
        self.assertEqual(create_cmd[-1], "jid-full_postgres_data")

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_ensure_postgres_data_volume_returns_1_on_create_failure(self, mock_run: MagicMock) -> None:
        mock_run.side_effect = [
            MagicMock(returncode=1),
            subprocess.CalledProcessError(1, ["docker", "volume", "create"]),
        ]
        self.assertEqual(ensure_postgres_data_volume({}, config=_MINIMAL_CONFIG), 1)

    def test_db_compose_volume_names(self) -> None:
        env = {"COMPOSE_PROJECT_NAME": "jid-full"}
        self.assertEqual(
            db_compose_volume_names(env),
            (
                "jid-full_postgres_data",
                "jid-full_postgres_conf",
                "jid-full_pgbackrest_conf",
            ),
        )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_ensure_db_compose_volumes_inspects_all_db_mounts(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0)
        env = {"COMPOSE_PROJECT_NAME": "jid-full"}
        self.assertEqual(ensure_db_compose_volumes(env), 0)
        inspected = [c[0][0][3] for c in mock_run.call_args_list]
        self.assertEqual(
            inspected,
            [
                "jid-full_postgres_data",
                "jid-full_postgres_conf",
                "jid-full_pgbackrest_conf",
            ],
        )


class TestPgbackrestManagedConfMaterialized(unittest.TestCase):
    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_true_when_probe_succeeds(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0)
        env = {"PGBR_S3_READ_STANZA": "main", "PGBR_S3_READ_BUCKET": "b"}
        self.assertTrue(pgbackrest_managed_conf_materialized(env, config=_MINIMAL_CONFIG))

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_false_when_probe_fails(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=1)
        env = {"PGBR_S3_READ_STANZA": "main", "PGBR_S3_READ_BUCKET": "b"}
        self.assertFalse(pgbackrest_managed_conf_materialized(env, config=_MINIMAL_CONFIG))

    def test_false_in_none_mode(self) -> None:
        self.assertFalse(pgbackrest_managed_conf_materialized({}, config=_MINIMAL_CONFIG))

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_raises_when_docker_cannot_run_the_probe(self, mock_run: MagicMock) -> None:
        """Exit 125 is docker failing to start, not an answer about the volume.

        Reading it as "file absent" is what made a missing image report itself as missing
        pgBackRest config.
        """
        mock_run.return_value = MagicMock(
            returncode=125, stderr=b"docker: Error response from daemon: manifest unknown"
        )
        env = {"PGBR_S3_READ_STANZA": "main", "PGBR_S3_READ_BUCKET": "b"}
        with self.assertRaises(PgbackrestProbeUnavailable) as ctx:
            pgbackrest_managed_conf_materialized(env, config=_MINIMAL_CONFIG)
        self.assertIn("manifest unknown", str(ctx.exception))

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_read_settings_raises_when_docker_cannot_run(self, mock_run: MagicMock) -> None:
        """The `cat` probe conflated 125 with a real answer too."""
        mock_run.return_value = MagicMock(returncode=125, stderr="no such image")
        with self.assertRaises(PgbackrestProbeUnavailable):
            read_managed_pgbackrest_repo_settings(_sample_read_env(), config=_MINIMAL_CONFIG)


class TestParsePgbackrestManagedIni(unittest.TestCase):
    def test_parses_global_and_stanza(self) -> None:
        ini = render_pgbackrest_ini(
            "read",
            {
                "BUCKET": "backups",
                "REGION": "sgp1",
                "KEY": "k",
                "SECRET": "s",
                "REPO_PATH": "/app/prod/pgbackrest",
                "STANZA": "main",
            },
            {},
            pg1_path="/var/lib/postgresql/18/docker",
        )
        parsed = _parse_pgbackrest_managed_ini(ini)
        assert parsed is not None
        self.assertEqual(parsed.stanza, "main")
        self.assertEqual(parsed.repo_path, "/app/prod/pgbackrest")
        self.assertEqual(parsed.bucket, "backups")
        self.assertEqual(parsed.pg1_path, "/var/lib/postgresql/18/docker")

    def test_expected_from_read_env(self) -> None:
        expected = expected_pgbackrest_repo_settings(_sample_read_env())
        assert expected is not None
        self.assertEqual(expected.repo_path, "/app/prod/pgbackrest")


class TestEnsurePgbackrestConfBeforeRestore(unittest.TestCase):
    @patch(
        "catalpa_tooling.pgbackrest_volume_config.read_managed_pgbackrest_repo_settings",
    )
    @patch(
        "catalpa_tooling.pgbackrest_volume_config.expected_pgbackrest_repo_settings",
    )
    @patch("catalpa_tooling.pgbackrest_volume_config.resolve_mode", return_value="read")
    def test_skips_when_volume_matches_credentials(
        self,
        _mode: MagicMock,
        mock_expected: MagicMock,
        mock_read: MagicMock,
    ) -> None:
        settings = expected_pgbackrest_repo_settings(_sample_read_env())
        assert settings is not None
        mock_expected.return_value = settings
        mock_read.return_value = settings
        self.assertEqual(
            ensure_pgbackrest_conf_before_restore(_sample_read_env(), config=_MINIMAL_CONFIG),
            0,
        )

    @patch(
        "catalpa_tooling.pgbackrest_volume_config.materialize_configs",
        return_value=0,
    )
    @patch(
        "catalpa_tooling.cli_confirm.confirm_yes_default_no",
        return_value=True,
    )
    @patch(
        "catalpa_tooling.pgbackrest_volume_config.read_managed_pgbackrest_repo_settings",
        return_value=None,
    )
    @patch("catalpa_tooling.pgbackrest_volume_config.resolve_mode", return_value="read")
    def test_runs_configure_after_yes(
        self,
        _mode: MagicMock,
        _mock_read: MagicMock,
        _confirm: MagicMock,
        mock_mat_cfg: MagicMock,
    ) -> None:
        env = _sample_read_env()
        self.assertEqual(ensure_pgbackrest_conf_before_restore(env, config=_MINIMAL_CONFIG), 0)
        mock_mat_cfg.assert_called_once()

    @patch(
        "catalpa_tooling.pgbackrest_volume_config.read_managed_pgbackrest_repo_settings",
        return_value=None,
    )
    @patch(
        "catalpa_tooling.cli_confirm.confirm_yes_default_no",
        return_value=False,
    )
    @patch("catalpa_tooling.pgbackrest_volume_config.resolve_mode", return_value="read")
    def test_cancelled_when_user_declines(
        self,
        _mode: MagicMock,
        _confirm: MagicMock,
        _mock_read: MagicMock,
    ) -> None:
        env = _sample_read_env()
        self.assertEqual(ensure_pgbackrest_conf_before_restore(env, config=_MINIMAL_CONFIG), 1)

    @patch(
        "catalpa_tooling.pgbackrest_volume_config.materialize_configs",
        return_value=0,
    )
    @patch(
        "catalpa_tooling.pgbackrest_volume_config.read_managed_pgbackrest_repo_settings",
    )
    @patch("catalpa_tooling.pgbackrest_volume_config.resolve_mode", return_value="read")
    def test_rematerializes_when_repo_path_stale(
        self,
        _mode: MagicMock,
        mock_read: MagicMock,
        mock_mat_cfg: MagicMock,
    ) -> None:
        expected = expected_pgbackrest_repo_settings(_sample_read_env())
        assert expected is not None
        stale = PgbackrestRepoSettings(
            stanza=expected.stanza,
            repo_path="/old/path",
            bucket=expected.bucket,
            region=expected.region,
            endpoint=expected.endpoint,
            pg1_path=expected.pg1_path,
        )
        mock_read.return_value = stale
        self.assertEqual(
            ensure_pgbackrest_conf_before_restore(
                _sample_read_env(), skip_configure_confirm=True, config=_MINIMAL_CONFIG
            ),
            0,
        )
        mock_mat_cfg.assert_called_once()

    @patch(
        "catalpa_tooling.pgbackrest_volume_config.read_managed_pgbackrest_repo_settings",
        return_value=None,
    )
    @patch(
        "catalpa_tooling.pgbackrest_volume_config.materialize_configs",
        return_value=0,
    )
    @patch("catalpa_tooling.pgbackrest_volume_config.resolve_mode", return_value="read")
    def test_auto_configure_with_skip_confirm(
        self,
        _mode: MagicMock,
        mock_mat_cfg: MagicMock,
        _mock_read: MagicMock,
    ) -> None:
        env = _sample_read_env()
        self.assertEqual(
            ensure_pgbackrest_conf_before_restore(
                env, skip_configure_confirm=True, config=_MINIMAL_CONFIG
            ),
            0,
        )
        mock_mat_cfg.assert_called_once()

    @patch(
        "catalpa_tooling.pgbackrest_volume_config.materialize_configs",
        return_value=0,
    )
    @patch(
        "catalpa_tooling.pgbackrest_volume_config.read_managed_pgbackrest_repo_settings",
        side_effect=PgbackrestProbeUnavailable("could not run the check"),
    )
    @patch("catalpa_tooling.pgbackrest_volume_config.resolve_mode", return_value="read")
    def test_unreadable_probe_aborts_without_rewriting_config(
        self,
        _mode: MagicMock,
        _mock_read: MagicMock,
        mock_mat_cfg: MagicMock,
    ) -> None:
        """When the probe cannot run, fail loudly — never offer to rewrite unread config.

        The dangerous variant: a wrong-branch image makes the probe answer about the wrong
        container, and good config gets silently overwritten.
        """
        rc = ensure_pgbackrest_conf_before_restore(
            _sample_read_env(), skip_configure_confirm=True, config=_MINIMAL_CONFIG
        )
        self.assertEqual(rc, 1)
        mock_mat_cfg.assert_not_called()


class TestMaterializeConfigsClearsDropIns(unittest.TestCase):
    @patch("catalpa_tooling.pgbackrest_volume_config._docker_run_rm")
    @patch("catalpa_tooling.pgbackrest_volume_config._docker_run_cp")
    @patch("catalpa_tooling.pgbackrest_volume_config._ensure_volume")
    @patch("catalpa_tooling.pgbackrest_volume_config._docker_run_rm_other_confs")
    def test_fails_when_stale_confs_cannot_be_cleared(
        self,
        mock_rm_others: MagicMock,
        _mock_vol: MagicMock,
        mock_cp: MagicMock,
        _mock_rm: MagicMock,
    ) -> None:
        """A failure to clear stale ``*.conf`` drop-ins used to pass unnoticed.

        pgBackRest then merges duplicate keys from the leftover file, which is silent and
        produces a config nobody wrote.
        """
        mock_rm_others.return_value = 1
        rc = materialize_configs(_sample_read_env(), dry_run=False, config=_MINIMAL_CONFIG)
        self.assertEqual(rc, 1)
        mock_cp.assert_not_called()

    @patch("catalpa_tooling.pgbackrest_volume_config._docker_run_rm")
    @patch("catalpa_tooling.pgbackrest_volume_config._docker_run_cp")
    @patch("catalpa_tooling.pgbackrest_volume_config._ensure_volume")
    @patch(
        "catalpa_tooling.pgbackrest_volume_config._docker_run_rm_other_confs",
        return_value=0,
    )
    def test_succeeds_when_clearing_works(
        self,
        _mock_rm_others: MagicMock,
        _mock_vol: MagicMock,
        mock_cp: MagicMock,
        _mock_rm: MagicMock,
    ) -> None:
        rc = materialize_configs(_sample_read_env(), dry_run=False, config=_MINIMAL_CONFIG)
        self.assertEqual(rc, 0)
        mock_cp.assert_called()


class TestRepoSettingsMatch(unittest.TestCase):
    def test_match_requires_all_fields(self) -> None:
        a = expected_pgbackrest_repo_settings(_sample_read_env())
        b = expected_pgbackrest_repo_settings(_sample_read_env())
        assert a is not None and b is not None
        self.assertTrue(repo_settings_match(a, b))
        stale = PgbackrestRepoSettings(
            stanza=a.stanza,
            repo_path="/other",
            bucket=a.bucket,
            region=a.region,
            endpoint=a.endpoint,
            pg1_path=a.pg1_path,
        )
        self.assertFalse(repo_settings_match(stale, a))


class TestPgdataVolumeMount(unittest.TestCase):
    def test_pg18_mounts_parent_tree(self) -> None:
        self.assertEqual(
            pgdata_volume_mount("/var/lib/postgresql/18/docker"),
            "/var/lib/postgresql",
        )

    def test_legacy_data_mounts_directly(self) -> None:
        self.assertEqual(
            pgdata_volume_mount("/var/lib/postgresql/data"),
            "/var/lib/postgresql/data",
        )


class RemoveExternalStackVolumesTests(unittest.TestCase):
    """Issue #64: Compose never deletes ``external:`` volumes, so a wipe must finish the job."""

    _ENV = {"COMPOSE_PROJECT_NAME": "swlt_dev_ds_180"}

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_removes_every_external_volume(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        self.assertEqual(
            remove_all_external_stack_volumes(self._ENV, config=_MINIMAL_CONFIG), 0
        )
        removed = [c[0][0][3] for c in mock_run.call_args_list]
        self.assertEqual(
            removed, list(external_stack_volume_names(self._ENV, config=_MINIMAL_CONFIG))
        )
        # The reported orphans, by name — PGDATA above all.
        self.assertIn("swlt_dev_ds_180_postgres_data", removed)
        self.assertIn("swlt_dev_ds_180_caddy_data", removed)
        self.assertIn("swlt_dev_ds_180_pgbackrest_conf", removed)
        for call in mock_run.call_args_list:
            self.assertEqual(call[0][0][:3], ["docker", "volume", "rm"])

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_missing_volume_is_success(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(
            returncode=1, stdout="", stderr="Error: No such volume: x"
        )
        self.assertEqual(
            remove_all_external_stack_volumes(self._ENV, config=_MINIMAL_CONFIG), 0
        )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_real_failure_returns_1(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(
            returncode=1, stdout="", stderr="volume is in use - [abc123]"
        )
        self.assertEqual(
            remove_all_external_stack_volumes(self._ENV, config=_MINIMAL_CONFIG), 1
        )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_one_stuck_volume_does_not_hide_the_others(self, mock_run: MagicMock) -> None:
        """Every volume is attempted even when one fails.

        Stopping at the first failure left the remaining volumes unexamined, so the user could
        not tell whether they were orphaned too — in a command whose whole purpose is to leave
        nothing behind unnoticed.
        """
        names = list(external_stack_volume_names(self._ENV, config=_MINIMAL_CONFIG))
        stuck = names[0]

        def fake_run(cmd, **_kwargs):
            if cmd[3] == stuck:
                return MagicMock(returncode=1, stdout="", stderr="volume is in use - [abc]")
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = fake_run
        self.assertEqual(
            remove_all_external_stack_volumes(self._ENV, config=_MINIMAL_CONFIG), 1
        )
        attempted = [c[0][0][3] for c in mock_run.call_args_list]
        self.assertEqual(attempted, names)

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_dry_run_removes_nothing(self, mock_run: MagicMock) -> None:
        self.assertEqual(
            remove_all_external_stack_volumes(
                self._ENV, config=_MINIMAL_CONFIG, dry_run=True
            ),
            0,
        )
        mock_run.assert_not_called()

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_dev_wipe_still_keeps_the_conf_volumes(self, mock_run: MagicMock) -> None:
        """``dev wipe`` leaves a reusable env; only ``remove_all_*`` destroys the namespace."""
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        self.assertEqual(remove_wipe_data_volumes(self._ENV, config=_MINIMAL_CONFIG), 0)
        removed = [c[0][0][3] for c in mock_run.call_args_list]
        self.assertEqual(
            removed, ["swlt_dev_ds_180_postgres_data", "swlt_dev_ds_180_django_media"]
        )


class TestDbImagePlatformArgs(unittest.TestCase):
    """#111: one-off ``docker run`` helpers must match the image, not a hardcoded amd64."""

    def setUp(self) -> None:
        _image_platform.cache_clear()

    def tearDown(self) -> None:
        _image_platform.cache_clear()

    @staticmethod
    def _inspect(stdout: str, returncode: int = 0) -> MagicMock:
        return MagicMock(returncode=returncode, stdout=stdout, stderr="")

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_amd64_image_keeps_the_legacy_flag(self, mock_run: MagicMock) -> None:
        """A project that still pins amd64 must see the exact command it saw before #111."""
        mock_run.return_value = self._inspect("linux/amd64\n")
        self.assertEqual(
            _compose_db_platform_args("ghcr.io/x/pg:tag", {}),
            ["--platform", "linux/amd64"],
        )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_arm64_image_requests_arm64(self, mock_run: MagicMock) -> None:
        """An unpinned project builds native; asking for amd64 is what broke it."""
        mock_run.return_value = self._inspect("linux/arm64\n")
        self.assertEqual(
            _compose_db_platform_args("ghcr.io/x/pg:tag", {}),
            ["--platform", "linux/arm64"],
        )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_inspect_failure_falls_back_to_legacy(self, mock_run: MagicMock) -> None:
        """Image absent locally: keep the old constant rather than change behaviour."""
        mock_run.return_value = self._inspect("", returncode=1)
        self.assertEqual(
            _compose_db_platform_args("ghcr.io/x/pg:tag", {}),
            ["--platform", "linux/amd64"],
        )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_malformed_inspect_output_falls_back(self, mock_run: MagicMock) -> None:
        """Never hand docker a value it will reject."""
        for junk in ("", "garbage", "linux/", "/amd64", "a/b/c"):
            with self.subTest(junk=junk):
                _image_platform.cache_clear()
                mock_run.return_value = self._inspect(junk)
                self.assertEqual(
                    _compose_db_platform_args("ghcr.io/x/pg:tag", {}),
                    ["--platform", "linux/amd64"],
                )

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_docker_host_is_part_of_the_cache_key(self, mock_run: MagicMock) -> None:
        """The same tag can be a different arch on a local engine and a remote ssh:// one."""
        mock_run.side_effect = [
            self._inspect("linux/arm64\n"),
            self._inspect("linux/amd64\n"),
        ]
        local = _compose_db_platform_args("ghcr.io/x/pg:tag", {})
        remote = _compose_db_platform_args(
            "ghcr.io/x/pg:tag", {"DOCKER_HOST": "ssh://root@example"}
        )
        self.assertEqual(local, ["--platform", "linux/arm64"])
        self.assertEqual(remote, ["--platform", "linux/amd64"])
        self.assertEqual(mock_run.call_count, 2)

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_repeated_calls_inspect_once(self, mock_run: MagicMock) -> None:
        """Eight call sites share one answer per (image, engine)."""
        mock_run.return_value = self._inspect("linux/amd64\n")
        for _ in range(5):
            _compose_db_platform_args("ghcr.io/x/pg:tag", {})
        self.assertEqual(mock_run.call_count, 1)

    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_volume_work_args_keep_user_root(self, mock_run: MagicMock) -> None:
        """Threading the image through must not disturb the --user 0 the helpers rely on."""
        mock_run.return_value = self._inspect("linux/arm64\n")
        self.assertEqual(
            _docker_run_volume_work_args("ghcr.io/x/pg:tag", {}),
            ["--platform", "linux/arm64", "--user", "0"],
        )


class TestPgbackrestOneOffsRunAsPostgres(unittest.TestCase):
    """pgBackRest refuses to run as root; an image with no ``USER postgres`` runs as root (#269)."""

    ENV = {"COMPOSE_PROJECT_NAME": "app", "PGBR_S3_WRITE_BUCKET": "b", "PGBR_S3_WRITE_STANZA": "main"}
    IMAGE = "img:tag"

    def _assert_runs_as_postgres(self, argv: list[str]) -> None:
        self.assertIn("--user", argv)
        at = argv.index("--user")
        self.assertEqual(argv[at + 1], "postgres")
        self.assertLess(at, argv.index(self.IMAGE), "--user must come before the image")

    @patch("catalpa_tooling.pgbackrest_volume_config._compose_db_platform_args", return_value=[])
    @patch("catalpa_tooling.pgbackrest_volume_config._pgdata_has_control_file", return_value=True)
    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_stanza_create_runs_as_postgres(self, mock_run: MagicMock, _pgdata: MagicMock, _plat: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0)
        rc = run_pgbackrest_stanza_create(self.ENV, image=self.IMAGE, config=_MINIMAL_CONFIG)
        self.assertEqual(rc, 0)
        argv = mock_run.call_args[0][0]
        self.assertTrue(any("stanza-create" in a for a in argv))
        self._assert_runs_as_postgres(argv)

    @patch("catalpa_tooling.pgbackrest_volume_config._compose_db_platform_args", return_value=[])
    @patch("catalpa_tooling.pgbackrest_volume_config.run_cmd")
    def test_stanza_health_probes_run_as_postgres(self, mock_run: MagicMock, _plat: MagicMock) -> None:
        # The JSON probe fails without output, so the plain-text retry runs too: both must name the user.
        mock_run.side_effect = [
            MagicMock(returncode=1, stdout="", stderr="boom"),
            MagicMock(returncode=0, stdout="stanza: main\n    status: ok\n", stderr=""),
        ]
        self.assertTrue(pgbackrest_stanza_exists_in_repo(self.ENV, image=self.IMAGE, config=_MINIMAL_CONFIG))
        self.assertEqual(mock_run.call_count, 2)
        for call in mock_run.call_args_list:
            self._assert_runs_as_postgres(call[0][0])


if __name__ == "__main__":
    unittest.main()
