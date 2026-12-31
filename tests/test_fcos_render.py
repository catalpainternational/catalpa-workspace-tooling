"""``dk <env> fcos render`` / ``check`` (issue #182).

Golden renders of three synthetic projects shaped like catalpa-site, the Bero family and swlt
(``tests/fixtures/fcos/README.md``). Compose is resolved by the real ``docker compose config``;
``caddy adapt`` is faked (it runs the edge image). ``UPDATE_GOLDEN=1`` rewrites ``expected/``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

import pytest

from catalpa_tooling.config import load_project_config
from catalpa_tooling.fcos.caddy_json import CaddyJsonError, rewrite_listeners
from catalpa_tooling.fcos.quadlets import (
    SECRET_MARK,
    ComposeNotSupported,
    RenderInputs,
    quadlets_from_compose,
    qualify_image,
)
from catalpa_tooling.fcos.render import (
    Render,
    RenderError,
    compare_render,
    declared_secret_problems,
    render_env,
    required_secret_problems,
    write_render,
)
from catalpa_tooling.fcos.settings import FcosConfigError, FcosSettings, parse_fcos_settings

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fcos"
needs_compose = pytest.mark.skipif(
    shutil.which("docker") is None, reason="needs the docker CLI (docker compose config)"
)


def _fake_adapter(entrypoint: list[str] | None = None, *, calls: list | None = None):
    def adapt(image, env, caddyfile, platform):
        if calls is not None:
            calls.append((image, dict(env), caddyfile, platform))
        site = env.get("CADDY_SITE_ADDRESS", "localhost")
        return (
            {
                "apps": {
                    "http": {
                        "servers": {
                            "srv0": {
                                "listen": [":443"],
                                "routes": [
                                    {
                                        "match": [{"host": [site]}],
                                        "handle": [
                                            {
                                                "handler": "reverse_proxy",
                                                "upstreams": [{"dial": "django:8000"}],
                                            }
                                        ],
                                    }
                                ],
                            }
                        }
                    }
                }
            },
            list(entrypoint or []),
        )

    return adapt


_ENTRYPOINTS = {"site": [], "bero": [], "swlt": ["/entrypoint.sh"]}


def _render(name: str, **kwargs):
    config = load_project_config(FIXTURES / name)
    return config, render_env(
        config, "staging", adapter=kwargs.pop("adapter", _fake_adapter(_ENTRYPOINTS[name]))
    )


@needs_compose
@pytest.mark.parametrize("name", ["site", "bero", "swlt"])
def test_golden_render(name: str) -> None:
    _config, render = _render(name)
    expected = FIXTURES / name / "expected"
    if os.environ.get("UPDATE_GOLDEN"):
        write_render(expected, render.files)
    assert compare_render(expected, render.files) == []


@needs_compose
def test_render_holds_no_secret_value_and_names_secrets() -> None:
    _config, render = _render("bero")
    text = "".join(render.files.values())
    assert "not-a-secret" not in text
    assert "@@dk-secret" not in text
    django = render.files["quadlets/django.container"]
    assert "Secret=django_secret_key,type=env,target=DJANGO_SECRET_KEY" in django
    # Credentials never reach a settings file, which `podman inspect` shows.
    assert "DJANGO_SECRET_KEY" not in render.files["envfiles/django.env"]


@needs_compose
@pytest.mark.parametrize("name", ["bero", "swlt"])
def test_pgbackrest_backup_unit_cannot_start_db(name: str) -> None:
    """A timer firing on a `--no-start` host must not start `db` (#330): the backup unit orders
    after `db` but does not require, want or bind it."""
    _config, render = _render(name)
    units = [t for path, t in render.files.items() if path.startswith("systemd/") and "pgbackrest-backup@" in path]
    assert len(units) == 1
    deps = [ln for ln in units[0].splitlines() if ln.split("=", 1)[0] in ("Requires", "Wants", "BindsTo", "Upholds")]
    assert deps == []
    assert "\nAfter=db.service\n" in units[0]


@needs_compose
def test_pgbr_start_fast_is_written_only_when_asked_for(monkeypatch) -> None:
    """`PGBR_START_FAST=y` adds `start-fast=y` to the pgBackRest drop-in (#250); unset, the golden
    renders (which don't have it) stay byte for byte."""
    from catalpa_tooling.fcos import render as render_mod

    _config, plain = _render("bero")
    assert "start-fast" not in plain.files["backup/pgbackrest.conf"]
    real = render_mod._read_info

    def with_start_fast(config, env_name):
        info = real(config, env_name)
        info.setdefault("env", {})["PGBR_START_FAST"] = "y"
        return info

    monkeypatch.setattr(render_mod, "_read_info", with_start_fast)
    _config, fast = _render("bero")
    assert "\nstart-fast=y\n" in fast.files["backup/pgbackrest.conf"]


@needs_compose
def test_render_is_reproducible() -> None:
    _config, first = _render("site")
    _config, second = _render("site")
    assert first.files == second.files


@needs_compose
@pytest.mark.parametrize(
    ("name", "flagged"),
    [("site", []), ("bero", []), ("swlt", ["SITE_AUTH"])],
)
def test_required_secret_check(name: str, flagged: list[str]) -> None:
    config, render = _render(name)
    problems = required_secret_problems(config, render)
    assert [p.split(":", 1)[0] for p in problems] == flagged


@needs_compose
def test_bero_unused_credential_is_not_checked() -> None:
    _config, render = _render("bero")
    # pgbr_s3_write_key is for backups, not the compose file.
    assert "PGBR_S3_WRITE_KEY" not in render.secret_keys
    assert {"POSTGRES_PASSWORD", "DJANGO_SECRET_KEY", "METABASE_DB_PASSWORD"} <= render.secret_keys


@needs_compose
def test_adapter_gets_markers_and_a_marker_in_caddy_json_is_refused() -> None:
    calls: list = []
    _render("swlt", adapter=_fake_adapter(["/entrypoint.sh"], calls=calls))
    ((image, env, caddyfile, _platform),) = calls
    assert image == "ghcr.io/example/swlt-caddy:v0.16.1"
    assert env["SITE_AUTH"] == SECRET_MARK.format(key="SITE_AUTH")
    assert caddyfile == "/etc/caddy/Caddyfile"

    def leaky(image, env, caddyfile, platform):
        cfg, ep = _fake_adapter()(image, env, caddyfile, platform)
        cfg["apps"]["http"]["servers"]["srv0"]["routes"][0]["match"][0]["host"] = [env["SITE_AUTH"]]
        return cfg, ep

    config = load_project_config(FIXTURES / "swlt")
    with pytest.raises(RenderError, match="uses a credential at adapt time"):
        render_env(config, "staging", adapter=leaky)


@needs_compose
def test_write_render_removes_stale_files_and_previous_ranges_stick(tmp_path: Path) -> None:
    src = FIXTURES / "site"
    root = tmp_path / "site"
    shutil.copytree(src, root, ignore=shutil.ignore_patterns("expected"))
    config = load_project_config(root)
    gen = root / "docker" / "envs" / "staging" / "generated" / "fcos"
    (gen / "quadlets").mkdir(parents=True)
    (gen / "quadlets" / "old.container").write_text("x")
    render = render_env(config, "staging", adapter=_fake_adapter())
    changed = write_render(gen, render.files)
    assert "- quadlets/old.container" in changed
    assert not (gen / "quadlets" / "old.container").exists()
    assert compare_render(gen, render.files) == []

    # Unpin the ranges: the committed manifest keeps each group where it was.
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    text = info.read_text().split("  id_ranges:")[0]
    info.write_text(text)
    again = render_env(config, "staging", adapter=_fake_adapter())
    assert again.files["quadlets/db.container"] == render.files["quadlets/db.container"]


@needs_compose
def test_quadlet_runtime_refuses_compose_commands() -> None:
    from catalpa_tooling.env_handlers import handle_env_command

    config = load_project_config(FIXTURES / "site")
    ns = argparse.Namespace(
        env_name="staging",
        env_command=None,
        implicit_compose_argv=["up", "-d"],
        dry_run=False,
        tag=None,
    )
    # up would start a second stack beside the quadlets (logs/ps/exec…: test_fcos_backend.py).
    assert handle_env_command(ns, config) == 2


# --- converter units (no docker) -------------------------------------------------------


def _inputs(**kw) -> RenderInputs:
    base = dict(
        env_name="t",
        project="p",
        compose_rel="compose.yml",
        proxy="caddy",
        settings=FcosSettings(),
        bind_volumes=(),
        config_dir="/etc/p",
    )
    base.update(kw)
    return RenderInputs(**base)


def _resolved(services: dict, volumes: dict | None = None) -> dict:
    services = {"caddy": {"image": "ghcr.io/x/caddy:1", "restart": "always"}, **services}
    return {"name": "p", "services": services, "volumes": volumes or {}}


def test_credential_inside_a_url_is_refused() -> None:
    url = f"postgres://app:{SECRET_MARK.format(key='DB_PASSWORD')}@db/app"
    with pytest.raises(ComposeNotSupported, match="DB_PASSWORD inside a longer value"):
        quadlets_from_compose(
            _resolved({"web": {"image": "ghcr.io/x/web:1", "environment": {"DATABASE_URL": url}}}),
            _inputs(),
        )


def test_ports_on_a_service_other_than_the_edge_are_refused_unless_dropped() -> None:
    svc = {"image": "ghcr.io/x/m:1", "ports": [{"target": 8025, "published": "8025"}]}
    with pytest.raises(ComposeNotSupported, match="only the edge is reachable"):
        quadlets_from_compose(_resolved({"mailpit": svc}), _inputs())
    s = FcosSettings(drop_ports=("mailpit",))
    quadlets_from_compose(_resolved({"mailpit": svc}), _inputs(settings=s))


def test_edge_ports_other_than_80_443_are_refused() -> None:
    resolved = _resolved({})
    resolved["services"]["caddy"]["ports"] = [{"target": 8080, "published": "8080"}]
    with pytest.raises(ComposeNotSupported, match="only 80 and 443"):
        quadlets_from_compose(resolved, _inputs())


def test_bind_mount_and_build_only_service_are_refused() -> None:
    services = {
        "web": {
            "image": "ghcr.io/x/web:1",
            "volumes": [{"type": "bind", "source": "/src", "target": "/app"}],
        },
        "builder": {"build": {"context": "."}},
    }
    with pytest.raises(ComposeNotSupported) as exc:
        quadlets_from_compose(_resolved(services), _inputs())
    assert "the host has no checkout" in str(exc.value)
    assert "service `builder`: has no image" in str(exc.value)


def test_groups_follow_writable_volumes_and_images() -> None:
    def vol(src: str, ro: bool = False) -> dict:
        return {"type": "volume", "source": src, "target": "/d", "read_only": ro}

    services = {
        "django": {"image": "ghcr.io/x/web:1", "volumes": [vol("media")]},
        "worker": {"image": "ghcr.io/x/web:1"},
        "importer": {"image": "ghcr.io/x/imp:1", "volumes": [vol("media")]},
        "redis": {"image": "redis:8"},
    }
    resolved = _resolved(services, {"media": {}})
    resolved["services"]["caddy"]["volumes"] = [vol("media", ro=True)]
    q = quadlets_from_compose(resolved, _inputs(bind_volumes=("media",)))
    ranges = q.manifest["id_ranges"]
    assert ranges["django"]["services"] == ["django", "importer", "worker"]
    assert ranges["caddy"]["services"] == ["caddy"]
    assert q.manifest["bind_volumes"]["media"]["id_range"] == "django"
    # Shared by several containers: the shared SELinux label.
    assert "Volume=/var/mnt/data/media:/d:ro,z" in q.files["quadlets/caddy.container"]
    assert "Image=docker.io/library/redis:8" in q.files["quadlets/redis.container"]


def test_previous_ranges_are_kept_and_overrides_win() -> None:
    services = {"a": {"image": "ghcr.io/x/a:1"}, "b": {"image": "ghcr.io/x/b:1"}}
    q = quadlets_from_compose(
        _resolved(services),
        _inputs(previous_ranges={"b": 50000}, settings=FcosSettings(id_ranges={"a": 40000})),
    )
    starts = {k: v["start"] for k, v in q.manifest["id_ranges"].items()}
    assert starts == {"a": 40000, "b": 50000, "caddy": 10000}


def test_overlapping_pins_are_refused() -> None:
    services = {"a": {"image": "ghcr.io/x/a:1"}}
    with pytest.raises(ComposeNotSupported, match="overlap"):
        quadlets_from_compose(
            _resolved(services),
            _inputs(settings=FcosSettings(id_ranges={"a": 10000, "caddy": 12000})),
        )


def test_qualify_image() -> None:
    assert qualify_image("redis:8") == "docker.io/library/redis:8"
    assert qualify_image("metabase/metabase:v1") == "docker.io/metabase/metabase:v1"
    assert qualify_image("ghcr.io/x/y:1") == "ghcr.io/x/y:1"
    assert qualify_image("localhost/y:1") == "localhost/y:1"


def test_settings_validation() -> None:
    assert parse_fcos_settings({}).user == "deploy"
    with pytest.raises(FcosConfigError, match="unknown fcos keys"):
        parse_fcos_settings({"fcos": {"usr": "x"}})
    with pytest.raises(FcosConfigError, match="unprivileged"):
        parse_fcos_settings({"fcos": {"user": "core"}})
    with pytest.raises(FcosConfigError, match="subordinate IDs"):
        parse_fcos_settings({"fcos": {"id_ranges": {"db": 64000}}})


# --- caddy listeners ---------------------------------------------------------------------


def test_https_only_config_gets_the_redirect_server() -> None:
    cfg = rewrite_listeners({"apps": {"http": {"servers": {"srv0": {"listen": [":443"]}}}}})
    servers = cfg["apps"]["http"]["servers"]
    assert servers["srv0"]["listen"] == ["fd/4", "fdgram/5"]
    assert servers["srv0"]["automatic_https"]["disable_redirects"] is True
    assert servers["fd_http_redirect"]["listen"] == ["fd/3"]


def test_explicit_http_server_uses_fd3_stays_plain_http_and_redirects_the_rest() -> None:
    """On fd/3 Caddy can't tell the server is port 80's: without automatic_https.disable it served
    TLS there (plain HTTP got "Client sent an HTTP request to an HTTPS server") and asked for
    certificates for the http:// site's names. Its own routes stay first; then the redirect."""
    own = {"match": [{"host": ["old.example"]}], "handle": [{"handler": "static_response", "status_code": 301}]}
    cfg = rewrite_listeners(
        {"apps": {"http": {"servers": {"a": {"listen": [":443"]}, "b": {"listen": [":80"], "routes": [own]}}}}}
    )
    servers = cfg["apps"]["http"]["servers"]
    assert servers["b"]["listen"] == ["fd/3"]
    assert servers["b"]["automatic_https"] == {"disable": True}
    assert servers["b"]["routes"][0] == own
    last = servers["b"]["routes"][-1]
    assert "match" not in last and last["handle"][0]["status_code"] == 308
    assert "fd_http_redirect" not in servers
    assert servers["a"]["automatic_https"] == {"disable_redirects": True}


def test_other_ports_cannot_be_socket_activated() -> None:
    with pytest.raises(CaddyJsonError, match="only 80 and 443"):
        rewrite_listeners({"apps": {"http": {"servers": {"a": {"listen": [":8443"]}}}}})


# --- host config, backups, monitoring (PR 2) ----------------------------------------------


@needs_compose
@pytest.mark.parametrize("name", ["site", "bero", "swlt"])
def test_host_bu_compiles_with_butane_strict(name: str, tmp_path: Path) -> None:
    import subprocess

    if os.environ.get("SKIP_BUTANE"):
        pytest.skip("SKIP_BUTANE set")
    _config, render = _render(name)
    write_render(tmp_path, render.files)
    r = subprocess.run(
        ["docker", "run", "--rm", "--security-opt", "label=disable", "-v", f"{tmp_path}:/work", "-w", "/work",
         "quay.io/coreos/butane:release", "--strict", "--files-dir", ".", "host.bu"],
        capture_output=True, text=True, timeout=300, check=False,
    )
    if r.returncode != 0 and "Cannot connect to the Docker daemon" in r.stderr:
        pytest.skip("no Docker daemon")
    assert r.returncode == 0, r.stderr
    import json

    ign = json.loads(r.stdout)
    placed = {f["path"] for f in ign["storage"]["files"]}
    manifest = json.loads(render.files["manifest.json"])
    assert {i["dest"] for i in manifest["install"]} <= placed


@needs_compose
def test_backup_repository_settings_are_secrets_not_files() -> None:
    _config, render = _render("bero")
    db = render.files["quadlets/db.container"]
    assert "Secret=pgbr_s3_write_bucket,type=env,target=PGBACKREST_REPO1_S3_BUCKET" in db
    assert "Secret=pgbr_s3_write_stanza,type=env,target=PGBACKREST_STANZA" in db
    conf = render.files["backup/pgbackrest.conf"]
    options = [line for line in conf.splitlines() if line and not line.startswith(("#", "["))]
    assert not [o for o in options if o.startswith(("repo1-s3-", "repo1-path", "stanza"))]
    assert "archive_command = 'pgbackrest archive-push %p'" in render.files["backup/postgres-archive.conf"]
    restic = render.files["quadlets/bero_shape-restic-files-backup.container"]
    assert "Secret=restic_write_repository,type=mount,target=/run/secrets/restic_repository,mode=0400" in restic
    # restic runs in the range of the services that write the media.
    assert "UIDMap=0:10000:5000" in restic


@needs_compose
def test_restic_secrets_are_files_not_environment() -> None:
    """#149 Q4: no restic credential reaches the unit's environment, only the files' paths and
    the (non-secret) region; the manifest lists every secret, the S3 keys as one composed one."""
    _config, render = _render("bero")
    unit = render.files["quadlets/bero_shape-restic-files-backup.container"]
    lines = unit.splitlines()
    assert "Secret=restic_write_password,type=mount,target=/run/secrets/restic_password,mode=0400" in lines
    assert "Environment=RESTIC_PASSWORD_FILE=/run/secrets/restic_password" in lines
    assert "Secret=restic_write_repository,type=mount,target=/run/secrets/restic_repository,mode=0400" in lines
    assert "Environment=RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository" in lines
    assert "Secret=restic_write_aws_credentials,type=mount,target=/run/secrets/aws_credentials,mode=0400" in lines
    assert "Environment=AWS_SHARED_CREDENTIALS_FILE=/run/secrets/aws_credentials" in lines
    env_secrets = [ln for ln in lines if ln.startswith("Secret=") and "type=env" in ln]
    assert env_secrets == ["Secret=restic_write_s3_default_region,type=env,target=AWS_DEFAULT_REGION"]
    assert not any("target=RESTIC_" in ln or "AWS_ACCESS_KEY_ID" in ln or "AWS_SECRET_ACCESS_KEY" in ln for ln in lines)
    manifest = json.loads(render.files["manifest.json"])
    assert {"restic_write_password", "restic_write_repository", "restic_write_s3_default_region"} <= set(manifest["secrets"])
    assert "restic_write_s3_access_key_id" not in manifest["secrets"]
    assert manifest["composed_secrets"] == {
        "restic_write_aws_credentials": {
            "format": "aws-credentials",
            "from": {
                "aws_access_key_id": "RESTIC_WRITE_S3_ACCESS_KEY_ID",
                "aws_secret_access_key": "RESTIC_WRITE_S3_SECRET_ACCESS_KEY",
            },
        }
    }
    status = render.files["backup/backup-status.sh"]
    assert "--secret restic_write_aws_credentials,type=mount" in status
    assert "restic_write_password,type=env" not in status


@needs_compose
def test_restic_without_s3_keys_has_no_composed_secret() -> None:
    """swlt's restic has a repository and a password and no S3 keys: two files, no credentials file."""
    _config, render = _render("swlt")
    unit = render.files["quadlets/swlt-restic-files-backup.container"]
    assert "type=env" not in unit
    assert "AWS_SHARED_CREDENTIALS_FILE" not in unit
    assert "composed_secrets" not in json.loads(render.files["manifest.json"])


@needs_compose
def test_restic_one_s3_key_without_the_other_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    creds = root / "docker" / "envs" / "staging" / "credentials.yaml"
    creds.write_text("\n".join(ln for ln in creds.read_text().splitlines() if not ln.startswith("restic_write_s3_secret")) + "\n")
    with pytest.raises(RenderError, match="the S3 keys are one credentials file and need both"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
@pytest.mark.parametrize("backups", ["[db, files]", "[files]"])
def test_restic_monitoring_does_not_depend_on_the_region_credential(tmp_path: Path, backups: str) -> None:
    """With monitoring on and no `restic_write_s3_default_region` (nothing left in `plan.restic`
    that is a type=env secret), restic is still monitored: UserParameter and alias, the monitor
    directory mount and its tmpfiles entry, next to the status script that writes there."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    env_dir = root / "docker" / "envs" / "staging"
    creds = env_dir / "credentials.yaml"
    lines = [ln for ln in creds.read_text().splitlines() if not ln.startswith("restic_write_s3_default_region")]
    if backups == "[files]":
        lines = [ln for ln in lines if not ln.startswith("pgbr_s3_write")]
    creds.write_text("\n".join(lines) + "\n")
    info = env_dir / "info.yaml"
    info.write_text(info.read_text().replace("backups: [db, files]", f"backups: {backups}"))
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    files = render.files
    params = files["monitoring/zabbix-userparams.conf"]
    assert "restic.snapshots" in params
    assert "Alias=backup.status.restic.mtime:vfs.file.time[/var/lib/bero_shape-monitor/restic-snapshots.json,modify]" in params
    assert ("pgbackrest.info" in params) == (backups == "[db, files]")
    assert "Volume=/var/lib/bero_shape-monitor:/var/lib/bero_shape-monitor:ro" in files["quadlets/zabbix-agent2.container"]
    assert "/var/lib/bero_shape-monitor" in files["monitoring/tmpfiles.conf"]
    assert "backup/backup-status.sh" in files
    assert "type=env" not in files["quadlets/bero_shape-restic-files-backup.container"]


@needs_compose
def test_restic_makes_a_private_label_shared() -> None:
    _config, render = _render("swlt")
    assert "/app/private_uploads:z" in render.files["quadlets/django.container"]


@needs_compose
def test_zabbix_psk_becomes_system_secrets_and_metadata_tokens() -> None:
    _config, render = _render("bero")
    agent = render.files["quadlets/zabbix-agent2.container"]
    # The PSK is a mounted file for uid 1997, never an env variable (#149, Q3).
    assert (
        "Secret=zbx_tlspsk,type=mount,target=/run/secrets/zbx_tlspsk,uid=1997,gid=1995,mode=0400\n" in agent
    )
    assert "Environment=ZBX_TLSPSKFILE=/run/secrets/zbx_tlspsk\n" in agent
    assert "target=ZBX_TLSPSK\n" not in agent and "target=ZBX_TLSPSK," not in agent
    assert not [ln for ln in agent.splitlines() if ln.startswith("Secret=zbx_tlspsk,type=env")]
    # The identity isn't the PSK; it stays an env secret (its value is encrypted at render time).
    assert "Secret=zbx_tlspskidentity,type=env,target=ZBX_TLSPSKIDENTITY" in agent
    import json

    manifest = json.loads(render.files["manifest.json"])
    assert manifest["system_secrets"]["zbx_tlspsk"] == "ZBX_TLSPSK"
    assert "Environment=ZBX_TLSCONNECT=psk" in agent
    assert "Environment=ZBX_HOSTNAME=bero-staging.example" in agent
    assert "Environment=ZBX_METADATA=docker app" in agent
    assert "quadlets/zabbix-agent2.container" not in _render("swlt")[1].files


def test_status_file_age_keys_only_for_configured_backups() -> None:
    from catalpa_tooling.fcos.monitoring import monitoring_files
    from catalpa_tooling.fcos.settings import FcosSettings

    def userparams(kinds):
        m = monitoring_files(
            settings=FcosSettings(), header="", project="p", config_dir="/etc/p",
            userparams_file="99-p.conf", zbx_env={}, hostname="h", backups=kinds,
        )  # fmt: skip
        return m.files.get("monitoring/zabbix-userparams.conf", "")

    both = userparams(("pgbackrest", "restic"))
    assert "Alias=backup.status.pgbackrest.mtime:vfs.file.time[/var/lib/p-monitor/pgbackrest-info.json,modify]" in both
    assert "Alias=backup.status.restic.mtime:vfs.file.time[/var/lib/p-monitor/restic-snapshots.json,modify]" in both
    only_db = userparams(("pgbackrest",))
    assert "restic" not in only_db and "pgbackrest.info" in only_db
    assert userparams(()) == ""


def test_a_user_set_tlspskfile_next_to_a_credential_psk_is_refused() -> None:
    import pytest

    from catalpa_tooling.fcos.monitoring import monitoring_files
    from catalpa_tooling.fcos.settings import FcosSettings

    kw = dict(settings=FcosSettings(), header="", project="p", config_dir="/etc/p",
              userparams_file="99-p.conf", hostname="h", backups=())  # fmt: skip
    psk = {"ZBX_TLSPSK": "@@dk-secret:zbx_tlspsk@@", "ZBX_TLSPSKIDENTITY": "@@dk-secret:zbx_tlspskidentity@@"}
    with pytest.raises(ValueError, match="ZBX_TLSPSKFILE"):
        monitoring_files(zbx_env={**psk, "ZBX_TLSPSKFILE": "/x"}, **kw)
    ok = monitoring_files(zbx_env=psk, **kw).files["quadlets/zabbix-agent2.container"]
    assert ok.count("ZBX_TLSPSKFILE") == 1 and "gid=1995,mode=0400" in ok


def test_zabbix_template_keys_match_the_rendered_aliases() -> None:
    import yaml

    doc = Path(__file__).resolve().parents[1] / "docs" / "zabbix" / "catalpa-backup-status-fcos.yaml"
    t = yaml.safe_load(doc.read_text())["zabbix_export"]["templates"][0]
    assert {i["key"] for i in t["items"]} == {
        "backup.status.pgbackrest.mtime",
        "backup.status.restic.mtime",
    }
    for item in t["items"]:
        for trigger in item["triggers"]:
            assert f"/{t['template']}/{item['key']}" in trigger["expression"]


@needs_compose
def test_backups_follow_info_yaml_and_timers_are_required(tmp_path: Path) -> None:
    """A required credential not set yet is still rendered (as a secret provisioning will ask
    for): the render follows `backups:`, not which credentials exist."""
    import json

    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    creds = root / "docker" / "envs" / "staging" / "credentials.yaml"
    creds.write_text(creds.read_text().replace("pgbr_s3_write_stanza:", "ignored_stanza:"))
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    assert "PGBR_S3_WRITE_STANZA" in json.loads(render.files["manifest.json"])["secrets"].values()
    tooling = root / "tooling.yaml"
    tooling.write_text(tooling.read_text().replace("      - bero_shape-restic-files-backup.timer\n", ""))
    with pytest.raises(RenderError, match="restic-files-backup.timer"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
@pytest.mark.parametrize(
    ("field", "until", "message"),
    [
        ("admin_keys", "  ssh_authorized_keys:", "admin_keys is empty"),
        ("ssh_authorized_keys", "  bind_volumes:", "ssh_authorized_keys is empty"),
    ],
)
def test_host_bu_needs_both_sets_of_keys(tmp_path: Path, field: str, until: str, message: str) -> None:
    root = tmp_path / "site"
    shutil.copytree(FIXTURES / "site", root, ignore=shutil.ignore_patterns("expected"))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    text = info.read_text()
    start = text.index(f"  {field}:")
    end = text.index(until)
    info.write_text(text[:start] + text[end:])
    with pytest.raises(RenderError, match=message):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_admin_keys_only_on_core_and_afterburn_keys_masked() -> None:
    _config, render = _render("site")
    core, deploy = render.files["ssh/core.keys"], render.files["ssh/deploy.keys"]
    assert "admin-a" in core and "ci-deploy" not in core
    assert "admin-a" in deploy and "ci-deploy" in deploy
    install = {e["file"]: e for e in __import__("json").loads(render.files["manifest.json"])["install"]}
    assert install["ssh/core.keys"]["dest"] == "/var/home/core/.ssh/authorized_keys.d/dk"
    assert install["ssh/core.keys"]["owner"] == "core"
    assert install["ssh/deploy.keys"]["mode"] == "0600"
    bu = render.files["host.bu"]
    assert "      ssh_authorized_keys:" not in bu
    assert "- name: afterburn-sshkeys@core.service\n      mask: true" in bu


def test_host_settings_validation() -> None:
    s = parse_fcos_settings({"fcos": {"update_window": {"days": ["Sun"], "start": "03:00"}}})
    assert s.update_window.start == "03:00"
    with pytest.raises(FcosConfigError, match="days"):
        parse_fcos_settings({"fcos": {"update_window": {"days": ["Sunday"]}}})
    with pytest.raises(FcosConfigError, match="not a public key"):
        parse_fcos_settings({"fcos": {"ssh_authorized_keys": ["hunter2"]}})
    with pytest.raises(FcosConfigError, match="admin_keys: not a public key"):
        parse_fcos_settings({"fcos": {"admin_keys": ["hunter2"]}})
    with pytest.raises(FcosConfigError, match="host name"):
        parse_fcos_settings({"fcos": {"hostname": "Bad_Name"}})


@needs_compose
def test_credentials_without_their_setting_stop_the_render(tmp_path: Path) -> None:
    """A prod env upgraded without `backups:` must not quietly lose its backups."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    info.write_text(info.read_text().replace("backups: [db, files]\n", "backups: [db]\n"))
    with pytest.raises(RenderError, match=r"restic write credentials .* add `backups: \[db, files\]`"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_no_backups_setting_no_backup_units(tmp_path: Path) -> None:
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    info.write_text(info.read_text().replace("backups: [db, files]\n", ""))
    creds = root / "docker" / "envs" / "staging" / "credentials.yaml"
    creds.write_text("\n".join(ln for ln in creds.read_text().splitlines() if not ln.startswith(("pgbr_s3", "restic"))) + "\n")
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    assert not any("pgbackrest" in f or "restic" in f for f in render.files if f != "manifest.json")


def test_a_render_needs_an_ssh_docker_host(tmp_path: Path) -> None:
    """Without one the env's settings are a local env's (http://, localhost) and no dk command
    could reach the host."""
    import re

    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    info.write_text(re.sub(r"(?m)^docker_host:.*\n", "", info.read_text()))
    with pytest.raises(RenderError, match="needs an ssh:// docker_host"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_project_name_from_the_shell_renders_as_a_compose_deploy_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#208: a root `name: ${PROJECT_NAME}` that direnv fills: the render, which ignores the shell,
    names the project as a compose deploy to a remote host does (compose_project_default)."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    compose = root / "compose.yaml"
    assert compose.read_text().startswith("name: bero_shape\n")
    compose.write_text(compose.read_text().replace("name: bero_shape\n", "name: ${PROJECT_NAME}\n", 1))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    info.write_text(info.read_text().replace("  compose_project_name: bero_shape\n", ""))
    monkeypatch.setenv("PROJECT_NAME", "from_the_shell")  # ignored, as everything in the shell is
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    assert compare_render(FIXTURES / "bero" / "expected", render.files) == []


@needs_compose
def test_monitoring_is_per_env_and_off_by_default(tmp_path: Path) -> None:
    """ops.zabbix alone doesn't put an agent on every host: the env opts in."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    info = root / "docker" / "envs" / "staging" / "info.yaml"
    on = info.read_text()
    assert "monitoring: zabbix\n" in on

    info.write_text(on.replace("monitoring: zabbix\n", ""))
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    assert not any(f.startswith("monitoring/") or "zabbix" in f for f in render.files)
    assert "podman-ro-proxy" not in "".join(render.files)
    import json

    assert json.loads(render.files["manifest.json"])["system_secrets"] == {}
    assert "zabbix" not in render.files["host.bu"]

    info.write_text(on.replace("monitoring: zabbix\n", "monitoring: false\n"))
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    assert "quadlets/zabbix-agent2.container" not in render.files

    info.write_text(on.replace("monitoring: zabbix\n", "monitoring: nagios\n"))
    with pytest.raises(RenderError, match="use `monitoring: zabbix`"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())

    info.write_text(on)
    tooling = root / "tooling.yaml"
    zabbix = "  zabbix:\n    unit_name: bero_shape-zabbix-agent2.service\n    userparams_file: 99-bero_shape-userparams.conf\n"
    assert zabbix in tooling.read_text()
    tooling.write_text(tooling.read_text().replace(zabbix, ""))
    with pytest.raises(RenderError, match="no ops.zabbix"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


def test_runtime_decides_how_a_host_is_set_up() -> None:
    """M6: no bootstrap:/provider: settings, and an fcos: block needs runtime: quadlet."""
    from catalpa_tooling.fcos.settings import runtime_of

    assert runtime_of({}) == "compose"
    assert runtime_of({"runtime": "quadlet", "fcos": {"user": "deploy"}}) == "quadlet"
    for key in ("bootstrap", "provider"):
        with pytest.raises(FcosConfigError, match=f"{key}: isn't a setting"):
            runtime_of({"runtime": "quadlet", key: "x"})
    with pytest.raises(FcosConfigError, match="add `runtime: quadlet`"):
        runtime_of({"fcos": {"user": "deploy"}})


# --- declared compose secrets (#149 slice 5) ---------------------------------------------------


def _declared(secrets: dict, env: dict[str, str]) -> list[str]:
    config = load_project_config(FIXTURES / "site")
    return declared_secret_problems(
        config, "compose.yml", env, resolver=lambda _root, _file, _env: {"secrets": secrets}
    )


def test_declared_secret_unset_is_refused_with_what_to_do() -> None:
    (problem,) = _declared({"tok": {"environment": "TOK_SRC"}}, {"OTHER": "x"})
    assert problem.startswith("secret tok: its source variable TOK_SRC is not defined")
    assert "define TOK_SRC" in problem and "let dk define it" in problem


def test_declared_secret_empty_or_defined_is_accepted() -> None:
    secrets = {"a": {"environment": "A_SRC"}, "b": {"environment": "B_SRC"}}
    assert _declared(secrets, {"A_SRC": "", "B_SRC": SECRET_MARK.format(key="B_SRC")}) == []


def test_optional_secret_without_a_credential_is_accepted_but_a_required_one_is_not() -> None:
    """Slice 9: the base marks a secret `x-dk-optional: true`; an env with no credential for it runs."""
    secrets = {
        "smtp": {"environment": "SMTP_PASS", "x-dk-optional": True},
        "pw": {"environment": "POSTGRES_PASSWORD"},
    }
    (problem,) = _declared(secrets, {})
    assert problem.startswith("secret pw: its source variable POSTGRES_PASSWORD is not defined")


def test_optional_marker_must_be_true_not_just_present() -> None:
    (problem,) = _declared({"s": {"environment": "S_SRC", "x-dk-optional": False}}, {})
    assert problem.startswith("secret s:")


def test_marked_secret_with_a_credential_is_checked_as_before() -> None:
    secrets = {"smtp": {"environment": "SMTP_PASS", "x-dk-optional": True}}
    assert _declared(secrets, {"SMTP_PASS": SECRET_MARK.format(key="SMTP_PASS")}) == []


def test_file_sourced_secret_is_ignored() -> None:
    assert _declared({"f": {"file": "./nowhere"}}, {}) == []


def test_file_sourced_secret_is_refused_on_a_rendered_host() -> None:
    config = load_project_config(FIXTURES / "site")
    (problem,) = declared_secret_problems(
        config,
        "compose.yml",
        {},
        resolver=lambda *_a: {"secrets": {"f": {"file": "./nowhere"}}},
        allow_file=False,
    )
    assert problem.startswith("secret f: it is read from a file in the repository")
    assert "environment: NAME" in problem


def test_check_reports_an_unset_declared_secret(monkeypatch, capsys) -> None:
    from catalpa_tooling.fcos import cli

    config = load_project_config(FIXTURES / "site")
    compose = FIXTURES / "site" / "compose.yml"
    render = Render(files={}, compose_file=str(compose), env={"A": SECRET_MARK.format(key="A"), "OFF": ""})
    secrets = {
        "ok": {"environment": "A"},
        "off": {"environment": "OFF"},
        "missing": {"environment": "NOPE"},
        "filed": {"file": "./x"},
    }
    real = cli.declared_secret_problems
    monkeypatch.setattr(
        cli,
        "declared_secret_problems",
        lambda cfg, f, e, **kw: real(cfg, f, e, resolver=lambda *_a: {"secrets": secrets}, **kw),
    )
    monkeypatch.setattr(cli, "compare_render", lambda *a: [])
    monkeypatch.setattr(cli, "required_secret_problems", lambda *a, **k: [])
    assert cli._check(config, "staging", render, strict=True) == 1
    err = capsys.readouterr().err
    assert "secret missing: its source variable NOPE is not defined" in err
    assert "secret filed: it is read from a file" in err
    assert "secret ok" not in err and "secret off" not in err


def test_no_secrets_declared_adds_no_problems() -> None:
    config = load_project_config(FIXTURES / "site")
    assert declared_secret_problems(config, "compose.yml", {}, resolver=lambda *a: {"services": {}}) == []


def test_pgbackrest_sources_are_dks_to_define() -> None:
    secrets = {"k": {"environment": "PGBR_S3_WRITE_KEY"}, "s": {"environment": "PGBR_S3_WRITE_SECRET"}}
    assert _declared(secrets, {}) == []


@needs_compose
def test_old_style_check_still_works_next_to_declared_secrets(tmp_path: Path) -> None:
    root = tmp_path / "site"
    shutil.copytree(FIXTURES / "site", root, ignore=shutil.ignore_patterns("expected"))
    compose = root / "compose.yml"
    text = compose.read_text(encoding="utf-8").replace(
        "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}", "${POSTGRES_PASSWORD:-}"
    )
    compose.write_text(text, encoding="utf-8")
    config = load_project_config(root)
    render = render_env(config, "staging", adapter=_fake_adapter(_ENTRYPOINTS["site"]))
    assert [p.split(":", 1)[0] for p in required_secret_problems(config, render)] == ["POSTGRES_PASSWORD"]
    assert declared_secret_problems(config, render.compose_file, render.env) == []


# --- compose secrets as mounts (#149 slice Q1) -------------------------------------------------


def _with_secrets(svc_secrets: list, top: dict, **kw):
    resolved = _resolved({"web": {"image": "ghcr.io/x/web:1", "secrets": svc_secrets}})
    resolved["secrets"] = top
    return quadlets_from_compose(resolved, _inputs(**kw))


def _web_unit(q) -> str:
    return q.files["quadlets/web.container"]


def test_short_form_secret_is_a_mount_named_after_the_credential() -> None:
    q = _with_secrets(
        [{"source": "db_password", "target": "/run/secrets/db_password"}],
        {"db_password": {"name": "p_db_password", "environment": "DB_PASSWORD"}},
        credentials=frozenset({"DB_PASSWORD"}),
    )
    assert "Secret=db_password,type=mount,target=/run/secrets/db_password\n" in _web_unit(q)
    assert q.manifest["secrets"] == {"db_password": "DB_PASSWORD"}
    assert "type=env" not in _web_unit(q)


def test_long_form_options_and_relative_target() -> None:
    q = _with_secrets(
        [{"source": "k", "target": "key_file", "uid": "999", "gid": "999", "mode": "0400"}],
        {"k": {"name": "p_k", "environment": "API_KEY"}},
        credentials=frozenset({"API_KEY"}),
    )
    assert "Secret=api_key,type=mount,target=/run/secrets/key_file,uid=999,gid=999,mode=0400\n" in _web_unit(q)


def test_mode_given_as_a_number_is_written_in_octal() -> None:
    q = _with_secrets(
        [{"source": "k", "target": "/x/k", "mode": 0o440}],
        {"k": {"environment": "API_KEY"}},
        credentials=frozenset({"API_KEY"}),
    )
    assert "target=/x/k,mode=0440" in _web_unit(q)


def test_credential_as_env_and_mount_is_one_podman_secret() -> None:
    resolved = _resolved(
        {
            "web": {
                "image": "ghcr.io/x/web:1",
                "environment": {"API_KEY": SECRET_MARK.format(key="API_KEY")},
                "secrets": [{"source": "k", "target": "/run/secrets/k"}],
            }
        }
    )
    resolved["secrets"] = {"k": {"environment": "API_KEY"}}
    q = quadlets_from_compose(resolved, _inputs(credentials=frozenset({"API_KEY"})))
    unit = _web_unit(q)
    assert "Secret=api_key,type=env,target=API_KEY" in unit
    assert "Secret=api_key,type=mount,target=/run/secrets/k" in unit
    assert unit.index("type=env") < unit.index("type=mount")
    assert q.manifest["secrets"] == {"api_key": "API_KEY"}


def test_task_unit_gets_the_mounts_too() -> None:
    resolved = _resolved({"web": {"image": "ghcr.io/x/web:1", "secrets": [{"source": "k", "target": "/run/secrets/k"}]}})
    resolved["secrets"] = {"k": {"environment": "API_KEY"}}
    q = quadlets_from_compose(resolved, _inputs(web="web", credentials=frozenset({"API_KEY"})))
    assert "type=mount,target=/run/secrets/k" in q.files["quadlets/web-task.container"]


def test_optional_secret_defined_empty_is_not_mounted() -> None:
    q = _with_secrets(
        [{"source": "o", "target": "/run/secrets/o"}],
        {"o": {"environment": "OPT_SRC"}},
        compose_env={"OPT_SRC": ""},
    )
    assert "type=mount" not in _web_unit(q)
    assert q.manifest["secrets"] == {}


def test_marked_optional_secret_with_no_credential_and_no_env_entry_is_not_mounted() -> None:
    q = _with_secrets(
        [{"source": "o", "target": "/run/secrets/o"}],
        {"o": {"environment": "SMTP_PASS", "x-dk-optional": True}},
    )
    assert "type=mount" not in _web_unit(q)
    assert q.manifest["secrets"] == {}


def test_marked_optional_secret_with_a_credential_is_mounted_as_any_secret() -> None:
    q = _with_secrets(
        [{"source": "o", "target": "/run/secrets/o", "uid": "999", "gid": "999"}],
        {"o": {"environment": "SMTP_PASS", "x-dk-optional": True}},
        credentials=frozenset({"SMTP_PASS"}),
    )
    assert "Secret=smtp_pass,type=mount,target=/run/secrets/o,uid=999,gid=999\n" in _web_unit(q)
    assert q.manifest["secrets"] == {"smtp_pass": "SMTP_PASS"}


def test_marked_optional_secret_still_refuses_a_value_committed_in_info_yaml() -> None:
    with pytest.raises(ComposeNotSupported, match="has a value in info.yaml"):
        _with_secrets(
            [{"source": "o", "target": "/run/secrets/o"}],
            {"o": {"environment": "SMTP_PASS", "x-dk-optional": True}},
            compose_env={"SMTP_PASS": "x"},
        )


def test_unmarked_secret_with_no_credential_is_still_refused() -> None:
    with pytest.raises(ComposeNotSupported, match="neither a credential"):
        _with_secrets(
            [{"source": "o", "target": "/run/secrets/o"}],
            {"o": {"environment": "POSTGRES_PASSWORD"}},
        )


def test_db_role_password_mount_passes_uid_gid_and_adds_no_mode() -> None:
    """Podman's own default (0444) applies unless the long form says `mode`; the Bero init script
    reads these as `postgres`, so the base sets uid/gid (and a mode if it wants 0400)."""
    q = _with_secrets(
        [{"source": "django_db_password", "uid": "999", "gid": "999"}],
        {"django_db_password": {"environment": "DJANGO_DB_PASSWORD", "x-dk-optional": True}},
        credentials=frozenset({"DJANGO_DB_PASSWORD"}),
    )
    line = "Secret=django_db_password,type=mount,target=/run/secrets/django_db_password,uid=999,gid=999\n"
    assert line in _web_unit(q)


@pytest.mark.parametrize(
    ("top", "env", "message"),
    [
        ({"f": {"file": "/repo/secret.txt"}}, {}, "read from a file in the repository"),
        ({"f": {"environment": "NOPE"}}, {}, "neither a credential"),
        ({"f": {"environment": "VALUED"}}, {"VALUED": "x"}, "has a value in info.yaml"),
        ({"f": {"external": True}}, {}, "no `environment:` source"),
    ],
)
def test_secret_sources_that_are_refused(top: dict, env: dict, message: str) -> None:
    with pytest.raises(ComposeNotSupported, match=message):
        _with_secrets([{"source": "f", "target": "/run/secrets/f"}], top, compose_env=env)


def test_two_secrets_at_one_target_are_refused() -> None:
    with pytest.raises(ComposeNotSupported, match="two secrets are mounted at /run/secrets/x"):
        _with_secrets(
            [{"source": "a", "target": "x"}, {"source": "b", "target": "/run/secrets/x"}],
            {"a": {"environment": "A"}, "b": {"environment": "B"}},
            credentials=frozenset({"A", "B"}),
        )


def test_no_secrets_leaves_the_units_as_they_were() -> None:
    plain = quadlets_from_compose(_resolved({"web": {"image": "ghcr.io/x/web:1"}}), _inputs())
    with_keys = quadlets_from_compose(
        _resolved({"web": {"image": "ghcr.io/x/web:1"}}),
        _inputs(credentials=frozenset({"A"}), compose_env={"A": "m"}),
    )
    assert plain.files == with_keys.files
    assert "Secret=" not in _web_unit(plain)


# --- pgBackRest's S3 key and secret as files (#149 slice Q5) -----------------------------------


def _bero_with_pgbackrest_secrets(tmp_path: Path, *, key: bool = True, secret: bool = True, on_db: bool = True) -> Path:
    """The bero fixture whose compose declares the two S3 credentials as compose secrets (the
    opt-in of #149 slice 1) and, unless ``on_db`` is off, lists them on ``db``."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    compose = root / "base" / "compose.yaml"
    text = compose.read_text()
    names = [n for n, on in (("pgbr_s3_write_key", key), ("pgbr_s3_write_secret", secret)) if on]
    assert "    shm_size: 256mb\n" in text
    listed = "".join(f"      - {n}\n" for n in names)
    # Compose drops a top-level secret no service lists, so "not on db" means another service has it.
    anchor, after = ("    shm_size: 256mb\n", "    shm_size: 256mb\n") if on_db else ("    restart: unless-stopped\n    command: python manage.py rqworker default\n", "    restart: unless-stopped\n    command: python manage.py rqworker default\n")
    assert anchor in text
    text = text.replace(anchor, after + "    secrets:\n" + listed, 1)
    top = "\nsecrets:\n" + "".join(
        f"  {n}:\n    environment: {n.upper()}\n" for n in names
    )
    compose.write_text(text + top)
    return root


@needs_compose
def test_pgbackrest_s3_credentials_are_files_when_the_project_opts_in(tmp_path: Path) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path)
    config = load_project_config(root)
    render = render_env(config, "staging", adapter=_fake_adapter())
    db = render.files["quadlets/db.container"].splitlines()
    # No S3 key or secret in any env line of db: not as a secret variable, not as a value.
    assert not [ln for ln in db if "PGBACKREST_REPO1_S3_KEY" in ln or "pgbr_s3_write_key,type=env" in ln]
    assert not [ln for ln in db if "pgbr_s3_write_secret,type=env" in ln]
    # Mounted by the compose-secrets render (Q1), at the compose default target.
    # Root-only by default (Podman's would be 0444), like restic's and the Zabbix PSK's.
    assert "Secret=pgbr_s3_write_key,type=mount,target=/run/secrets/pgbr_s3_write_key,mode=0400" in db
    assert "Secret=pgbr_s3_write_secret,type=mount,target=/run/secrets/pgbr_s3_write_secret,mode=0400" in db
    # Everything else is as before: the other credentials stay type=env secrets, pg1-path an Environment=.
    assert "Secret=pgbr_s3_write_bucket,type=env,target=PGBACKREST_REPO1_S3_BUCKET" in db
    assert "Secret=pgbr_s3_write_stanza,type=env,target=PGBACKREST_STANZA" in db
    assert any(ln.startswith("Environment=PGBACKREST_PG1_PATH=") for ln in db)
    # The manifest still lists both, so `secrets push` creates them.
    secrets = json.loads(render.files["manifest.json"])["secrets"]
    assert secrets["pgbr_s3_write_key"] == "PGBR_S3_WRITE_KEY"
    assert secrets["pgbr_s3_write_secret"] == "PGBR_S3_WRITE_SECRET"
    # The status script and the backup units exec into db: no secret on their command lines.
    status = render.files["backup/backup-status.sh"]
    assert "pgbr_s3_write_key" not in status and "PGBACKREST_REPO1_S3" not in status
    for path, text in render.files.items():
        if path.startswith("systemd/") and "pgbackrest" in path:
            assert "pgbr_s3_write_key" not in text and "S3_KEY" not in text
    # Nothing but the db's secrets changed against a project that didn't opt in.
    plain = render_env(load_project_config(FIXTURES / "bero"), "staging", adapter=_fake_adapter())
    changed = {p for p in render.files if render.files[p] != plain.files.get(p)}
    assert changed <= {"quadlets/db.container", "manifest.json"}, changed
    assert json.loads(render.files["manifest.json"])["pgbackrest_s3_files"] is True
    assert "pgbackrest_s3_files" not in json.loads(plain.files["manifest.json"])


@needs_compose
def test_one_off_db_containers_carry_the_mounts_not_the_keys(tmp_path: Path) -> None:
    from catalpa_tooling.fcos.backend import podman_run_args

    root = _bero_with_pgbackrest_secrets(tmp_path)
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    args = podman_run_args(render.files["quadlets/db.container"], volumes={"postgres_data.volume": "v"})
    assert "pgbr_s3_write_key,type=mount,target=/run/secrets/pgbr_s3_write_key,mode=0400" in args
    assert not [a for a in args if "S3_KEY" in a or "pgbr_s3_write_key,type=env" in a]


@needs_compose
def test_rotating_a_pgbackrest_s3_secret_finds_the_db_unit(tmp_path: Path) -> None:
    from catalpa_tooling.fcos import host as h

    for opted in (False, True):
        root = _bero_with_pgbackrest_secrets(tmp_path / str(opted)) if opted else FIXTURES / "bero"
        render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
        out = tmp_path / f"out{opted}"
        write_render(out, render.files)
        c = h.load_committed(out)
        for name in ("pgbr_s3_write_key", "pgbr_s3_write_secret"):
            r = h.restarts_for(c, [], secrets=[name])
            assert "db.service" in r.user + r.system, (opted, name)


@needs_compose
@pytest.mark.parametrize("which", ["key", "secret"])
def test_declaring_only_one_pgbackrest_s3_secret_is_refused(tmp_path: Path, which: str) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path, key=which == "key", secret=which == "secret")
    with pytest.raises(RenderError, match="declare both pgBackRest S3 credentials as secrets"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_pgbackrest_s3_secrets_not_listed_on_db_are_refused(tmp_path: Path) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path, on_db=False)
    with pytest.raises(RenderError, match="doesn't list the secret"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


def _edit_bero(root: Path, *, info=None, drop_credentials: tuple[str, ...] = (), compose=None) -> None:
    envdir = root / "docker" / "envs" / "staging"
    if info:
        (envdir / "info.yaml").write_text(info((envdir / "info.yaml").read_text()))
    if drop_credentials:
        creds = envdir / "credentials.yaml"
        creds.write_text("".join(ln for ln in creds.read_text().splitlines(True) if not ln.startswith(drop_credentials)))
    if compose:
        f = root / "base" / "compose.yaml"
        f.write_text(compose(f.read_text()))


@needs_compose
def test_opted_in_env_without_backups_renders_with_no_s3_lines(tmp_path: Path) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path)
    _edit_bero(root, info=lambda t: t.replace("backups: [db, files]", ""), drop_credentials=("pgbr_s3_write_", "restic_write_"))
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    db = render.files["quadlets/db.container"]
    assert "pgbr_s3_write" not in db and "S3_KEY" not in db
    assert "pgbackrest_s3_files" not in json.loads(render.files["manifest.json"])


@needs_compose
def test_opted_in_files_only_with_leftover_write_credentials_is_refused(tmp_path: Path) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path)
    _edit_bero(root, info=lambda t: t.replace("backups: [db, files]", "backups: [files]"))
    with pytest.raises(RenderError, match="pgbr_s3_write"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_two_secrets_from_one_source_must_all_be_listed_on_db(tmp_path: Path) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path)
    _edit_bero(root, compose=lambda t: t.replace(
        "  pgbr_s3_write_key:\n    environment: PGBR_S3_WRITE_KEY\n",
        "  pgbr_s3_write_key:\n    environment: PGBR_S3_WRITE_KEY\n  key_copy:\n    environment: PGBR_S3_WRITE_KEY\n", 1,
    ).replace("    restart: unless-stopped\n    command: python manage.py rqworker default\n",
              "    restart: unless-stopped\n    command: python manage.py rqworker default\n    secrets:\n      - key_copy\n", 1))
    with pytest.raises(RenderError, match="key_copy"):
        render_env(load_project_config(root), "staging", adapter=_fake_adapter())


@needs_compose
def test_opt_in_matches_the_source_name_ignoring_case(tmp_path: Path) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path)
    _edit_bero(root, compose=lambda t: t.replace("environment: PGBR_S3_WRITE_SECRET", "environment: pgbr_s3_write_secret"))
    render = render_env(load_project_config(root), "staging", adapter=_fake_adapter())
    assert json.loads(render.files["manifest.json"])["pgbackrest_s3_files"] is True
    assert "pgbr_s3_write_secret,type=env" not in render.files["quadlets/db.container"]


@needs_compose
@pytest.mark.parametrize("mode,ok", [("0400", True), ("0440", True), ("0444", False), ("0404", False)])
def test_pgbackrest_s3_secret_mode_is_never_world_readable(tmp_path: Path, mode: str, ok: bool) -> None:
    root = _bero_with_pgbackrest_secrets(tmp_path)
    _edit_bero(root, compose=lambda t: t.replace(
        "    secrets:\n      - pgbr_s3_write_key\n",
        f"    secrets:\n      - source: pgbr_s3_write_key\n        mode: \"{mode}\"\n", 1,
    ))
    cfg = load_project_config(root)
    if ok:
        db = render_env(cfg, "staging", adapter=_fake_adapter()).files["quadlets/db.container"]
        assert f"pgbr_s3_write_key,type=mount,target=/run/secrets/pgbr_s3_write_key,mode={mode}" in db
    else:
        with pytest.raises(RenderError, match="readable by everyone"):
            render_env(cfg, "staging", adapter=_fake_adapter())


def _opted_in_backend(tmp_path: Path, runner):
    from catalpa_tooling.fcos import backend
    from catalpa_tooling.fcos.host import Host

    root = _bero_with_pgbackrest_secrets(tmp_path)
    config = load_project_config(root)
    render = render_env(config, "staging", adapter=_fake_adapter())
    write_render(root / "docker" / "envs" / "staging" / "generated" / "fcos", render.files)
    info = {"docker_host": "ssh://deploy@h.example/run/user/1001/podman/podman.sock"}
    b = backend.open_backend(config, "staging", info, runner=runner, register_key=False)
    b.host = Host(address="h.example", runner=runner)
    return b


def _runner(calls: list):
    import subprocess

    def run(argv, *, input=None, tty=False):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, b"", b"stanza: no credentials")

    return run


def _helper_runner(calls: list, *, version: tuple[int, bytes] = (0, b"1\n"), info: bytes = b"[]"):
    """Answers the helper's ``--version`` probe and the one-off itself (what ``pgbackrest info``
    printed: see ``_ERR_INFO`` for the real shape of an error)."""
    import subprocess

    def run(argv, *, input=None, tty=False):
        calls.append(argv)
        if " --version" in _flat(argv):
            return subprocess.CompletedProcess(argv, version[0], version[1], b"")
        return subprocess.CompletedProcess(argv, 0, info, b"")

    return run


def _flat(argv) -> str:
    return argv if isinstance(argv, str) else " ".join(argv)


_HELPER = "/usr/local/bin/pgbackrest-secret-conf"
_FILES = "--key-file /run/secrets/pgbr_s3_write_key --secret-file /run/secrets/pgbr_s3_write_secret --user postgres --"


@needs_compose
def test_restorable_runs_the_db_probe_through_the_helper_for_an_opted_in_env(tmp_path: Path) -> None:
    calls: list = []
    b = _opted_in_backend(tmp_path, _helper_runner(calls))
    calls.clear()
    assert b.restorable()["db"] is False
    probe, label, one_off = (_flat(c) for c in calls[:3])
    assert f"--entrypoint {_HELPER} ghcr.io/example/bero_shape-db:v7.4.1 --version" in probe
    assert "podman image inspect ghcr.io/example/bero_shape-db:v7.4.1" in label
    assert f"--user root --entrypoint {_HELPER} ghcr.io/example/bero_shape-db:v7.4.1 {_FILES} pgbackrest --output=json info" in one_off
    # No conf volume mounted by dk, no secret as a value: only the unit's file mounts.
    assert "--entrypoint pgbackrest" not in one_off
    assert "type=mount,target=/run/secrets/pgbr_s3_write_key" in one_off
    assert "S3_KEY" not in one_off and "S3_KEY_SECRET" not in one_off


@needs_compose
def test_restorable_stops_with_the_message_when_the_image_has_no_helper(tmp_path: Path) -> None:
    from catalpa_tooling.fcos.backend import Usage

    calls: list = []
    b = _opted_in_backend(tmp_path, _helper_runner(calls, version=(127, b"")))
    calls.clear()
    with pytest.raises(Usage, match=r"has no /usr/local/bin/pgbackrest-secret-conf") as exc:
        b.restorable()
    assert "docs/PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1" in str(exc.value)
    assert "slice 6" in str(exc.value)
    assert len(calls) == 1  # no one-off started


@needs_compose
@pytest.mark.parametrize("rc,out,missing", [
    (127, b"", True), (126, b"", True), (0, b"2\n", True), (0, b"", True),
    (1, b"", False), (125, b"", False), (255, b"", False),
])
def test_helper_detection_only_127_126_or_other_output_means_missing(
    tmp_path: Path, rc: int, out: bytes, missing: bool
) -> None:
    """Exit 1 (an unreachable ssh host or daemon), 125 (image missing) and 255 are 'could not check',
    never 'the image has no helper' (which would tell the user to drop their secrets)."""
    from catalpa_tooling.fcos.backend import Usage

    b = _opted_in_backend(tmp_path, _helper_runner([], version=(rc, out)))
    with pytest.raises(Usage) as exc:
        b.restorable()
    text = str(exc.value)
    assert ("has no /usr/local/bin/pgbackrest-secret-conf" in text) is missing
    assert ("could not check" in text) is (not missing)
    if not missing:
        assert "remove the two secrets" not in text


@needs_compose
def test_read_mode_restorable_does_not_use_the_helper(tmp_path: Path) -> None:
    calls: list = []
    b = _opted_in_backend(tmp_path, _helper_runner(calls))
    b.committed.manifest["restore"] = {
        "from": "prod", "pgbackrest": ["Secret=x,type=env,target=PGBACKREST_REPO1_S3_KEY"]}
    calls.clear()
    b.restorable()
    assert all("--version" not in _flat(c) and _HELPER not in _flat(c) for c in calls)


@needs_compose
@pytest.mark.parametrize("code", [99, 3])
def test_restorable_keeps_failing_loudly_through_the_helper(tmp_path: Path, code: int) -> None:
    """An error status in `pgbackrest info`'s JSON (exit 0) is a failure, not an empty repository."""
    from catalpa_tooling.fcos.backend import Usage

    info = _ERR_INFO.replace(b'"code": 99', f'"code": {code}'.encode())
    b = _opted_in_backend(tmp_path, _helper_runner([], info=info))
    with pytest.raises(Usage, match="Not starting an empty volume over backups that may exist"):
        b.restorable()


@needs_compose
def test_db_restore_line_goes_through_the_helper_for_an_opted_in_env(tmp_path: Path) -> None:
    b = _opted_in_backend(tmp_path, _runner([]))
    line = b._db_restore_line(["--type=immediate"])
    assert f"--user root --entrypoint {_HELPER} ghcr.io/example/bero_shape-db:v7.4.1 {_FILES} sh -c " in line
    assert "restore --delta --type=immediate" in line
    assert "--entrypoint sh" not in line
    assert "S3_KEY=" not in line and "S3_KEY_SECRET=" not in line
    # The image comes after the unit's own options, so a unit `User=` cannot override root.
    assert line.index("--user root") > line.index("--secret pgbr_s3_write_key")


@needs_compose
def test_db_restore_requires_the_helper_before_it_stops_anything(tmp_path: Path) -> None:
    from catalpa_tooling.fcos.backend import Usage

    calls: list = []
    b = _opted_in_backend(tmp_path, _helper_runner(calls, version=(127, b"")))
    b._hooks_problem = lambda **kw: None  # type: ignore[method-assign]
    calls.clear()
    with pytest.raises(Usage, match="pgbackrest-secret-conf"):
        b.db_restore([], yes=True, dry_run=False)
    assert all("systemctl" not in _flat(c) for c in calls)


@needs_compose
def test_read_mode_does_not_use_the_helper(tmp_path: Path) -> None:
    b = _opted_in_backend(tmp_path, _runner([]))
    b.committed.manifest["restore"] = {"from": "prod", "pgbackrest": ["Secret=x,type=env,target=PGBACKREST_REPO1_S3_KEY"]}
    assert b._s3_files() is False
    assert _HELPER not in b._db_restore_line([])


@needs_compose
def test_non_default_mount_targets_become_flags_and_default_ones_do_not() -> None:
    from catalpa_tooling.pgbackrest_oneoff import quadlet_secret_targets

    default = (
        "Secret=pgbr_s3_write_key,type=mount,target=/run/secrets/pgbackrest_s3_key,mode=0400\n"
        "Secret=pgbr_s3_write_secret,type=mount,target=/run/secrets/pgbackrest_s3_key_secret\n"
    )
    assert quadlet_secret_targets(default) == (
        "/run/secrets/pgbackrest_s3_key", "/run/secrets/pgbackrest_s3_key_secret")
    other = "Secret=pgbr_s3_write_key,type=mount,target=/x/k\nSecret=pgbr_s3_write_secret,type=mount\n"
    assert quadlet_secret_targets(other) == ("/x/k", "/run/secrets/pgbr_s3_write_secret")


@needs_compose
def test_a_failed_repository_lookup_is_not_an_empty_repository() -> None:
    """On an env that isn't opted in, a failing `pgbackrest info` used to read as "no backup yet"
    and host create started an empty cluster over existing backups; now it stops."""
    import subprocess

    from catalpa_tooling.fcos import backend
    from catalpa_tooling.fcos.backend import Usage
    from catalpa_tooling.fcos.host import Host

    def fail(argv, *, input=None, tty=False):
        return subprocess.CompletedProcess(argv, 1, b"", b"ERROR: [037]: no credentials")

    def empty(argv, *, input=None, tty=False):
        return subprocess.CompletedProcess(argv, 0, b"[]", b"")

    config, _render_ = _render("bero")
    # The committed render of the plain bero fixture:
    import tempfile

    root = Path(tempfile.mkdtemp()) / "bero"
    shutil.copytree(FIXTURES / "bero", root)
    shutil.copytree(root / "expected", root / "docker" / "envs" / "staging" / "generated" / "fcos")
    config = load_project_config(root)
    info = {"docker_host": "ssh://deploy@h.example/run/user/1001/podman/podman.sock"}
    for runner, expect in ((fail, "could not look in the pgBackRest repository"), (empty, None)):
        b = backend.open_backend(config, "staging", info, runner=runner, register_key=False)
        b.host = Host(address="h.example", runner=runner)
        if expect:
            with pytest.raises(Usage, match=expect):
                b.restorable()
        else:
            assert b.restorable() == {"db": False, "files": False}


_ERR_INFO = b'[{"backup": [], "cipher": "none", "db": [], "name": "main", "status": {"code": 99, "lock": {"backup": {"held": false}, "restore": {"held": false}}, "message": "other"}}]'


def _plain_bero_backend(runner):
    import tempfile

    from catalpa_tooling.fcos import backend
    from catalpa_tooling.fcos.host import Host

    root = Path(tempfile.mkdtemp()) / "bero"
    shutil.copytree(FIXTURES / "bero", root)
    shutil.copytree(root / "expected", root / "docker" / "envs" / "staging" / "generated" / "fcos")
    info = {"docker_host": "ssh://deploy@h.example/run/user/1001/podman/podman.sock"}
    b = backend.open_backend(load_project_config(root), "staging", info, runner=runner, register_key=False)
    b.host = Host(address="h.example", runner=runner)
    return b


def _answers(db: tuple[int, bytes, bytes], files: tuple[int, bytes, bytes] = (0, b"[]", b"")):
    import subprocess

    def run(argv, *, input=None, tty=False):
        rc, out, err = db if "pgbackrest" in argv[-1] else files
        return subprocess.CompletedProcess(argv, rc, out, err)

    return run


@needs_compose
def test_pgbackrest_info_exit_0_with_an_error_status_is_a_failure_not_empty() -> None:
    """Found by a hand-test: a bad S3 key makes `info` exit 0 with status code 99 and no backups."""
    from catalpa_tooling.fcos.backend import Usage

    b = _plain_bero_backend(_answers((0, _ERR_INFO, b"")))
    with pytest.raises(Usage, match=r"status 99 \(other\).*db info.*Not starting an empty volume"):
        b.restorable()


@needs_compose
@pytest.mark.parametrize(
    "out",
    [b"[]", b'[{"backup": [], "name": "main", "status": {"code": 2, "message": "no valid backups"}}]',
     b'[{"backup": [], "name": "main", "status": {"code": 1, "message": "missing stanza path"}}]'],
)
def test_pgbackrest_info_with_nothing_to_restore_is_still_empty(out: bytes) -> None:
    b = _plain_bero_backend(_answers((0, out, b"")))
    assert b.restorable()["db"] is False


@needs_compose
def test_pgbackrest_info_with_a_backup_is_restorable() -> None:
    out = b'[{"backup": [{"label": "x"}], "name": "main", "status": {"code": 0, "message": "ok"}}]'
    assert _plain_bero_backend(_answers((0, out, b""))).restorable()["db"] is True


@needs_compose
@pytest.mark.parametrize(
    "rc,err,empty",
    [
        (1, b"Fatal: unable to open config file: Stat: Access Denied.\nIs there a repository at the following location?", False),
        (1, b"Fatal: unable to open config file: 403 Forbidden\nIs there a repository at the following location?", False),
        (10, b"Fatal: repository does not exist", True),
        (1, b"Fatal: repository does not exist: unable to open config file", True),
    ],
)
def test_restic_access_denied_is_a_failure_and_a_missing_repository_is_empty(rc: int, err: bytes, empty: bool) -> None:
    from catalpa_tooling.fcos.backend import Usage

    ok_db = b'[{"backup": [{"label": "x"}], "name": "main", "status": {"code": 0, "message": "ok"}}]'
    b = _plain_bero_backend(_answers((0, ok_db, b""), (rc, b"", err)))
    if empty:
        assert b.restorable() == {"db": True, "files": False}
    else:
        from catalpa_tooling.fcos.backend import Usage

        with pytest.raises(Usage, match="restic repository"):
            b.restorable()


@needs_compose
def test_quadlet_read_mode_already_passes_the_read_settings_as_variables_not_the_helper(tmp_path: Path) -> None:
    """Pins what compose now does too (#149 slice 2a): on a quadlet host `restore_from`'s restore one-off
    gets the READ key and secret as `type=env` secrets named PGBACKREST_REPO1_S3_KEY / _KEY_SECRET (a
    transient container, `restore_spec`), and the opted-in env's helper is not involved."""
    from catalpa_tooling.fcos.backups import BackupPlan, pgbackrest_env_var, restore_spec

    config = load_project_config(_bero_with_pgbackrest_secrets(tmp_path))
    plan = BackupPlan(pgbackrest_read={
        "pgbr_s3_read_key": pgbackrest_env_var("repo1-s3-key"),
        "pgbr_s3_read_secret": pgbackrest_env_var("repo1-s3-key-secret"),
        "pgbr_s3_read_stanza": pgbackrest_env_var("stanza"),
    })
    spec = restore_spec(plan, config, None, source="prod", bind_volumes=(), service_ranges={}, writers={})
    lines = spec["pgbackrest"]
    assert "Secret=pgbr_s3_read_key,type=env,target=PGBACKREST_REPO1_S3_KEY" in lines
    assert "Secret=pgbr_s3_read_secret,type=env,target=PGBACKREST_REPO1_S3_KEY_SECRET" in lines
    assert "Environment=PGBACKREST_REPO1_TYPE=s3" in lines
    assert not any("pgbackrest-secret-conf" in ln for ln in lines)


# --- the Postgres superuser password as a file (#149 slice 7) ----------------------------------


def _bero_with_postgres_password_secret(tmp_path: Path, *, required_override: bool = False) -> Path:
    """The bero fixture migrated as Bero's slice 7 does: ``db`` has ``POSTGRES_PASSWORD_FILE`` and the
    compose secret ``postgres_password`` (sourced from ``POSTGRES_PASSWORD``), no variable."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    compose = root / "base" / "compose.yaml"
    text = compose.read_text()
    old = "      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:-}\n"
    assert old in text and "    shm_size: 256mb\n" in text
    text = text.replace(old, "      POSTGRES_PASSWORD_FILE: /run/secrets/postgres_password\n", 1)
    text = text.replace("    shm_size: 256mb\n", "    shm_size: 256mb\n    secrets:\n      - postgres_password\n", 1)
    compose.write_text(text + "\nsecrets:\n  postgres_password:\n    environment: POSTGRES_PASSWORD\n")
    req = root / "base" / "compose.secrets.required.yaml"
    req_text = req.read_text()
    if not required_override:
        # The migrated base no longer needs the variable on db: the secret declaration is the requirement.
        req_text = req_text.replace(
            "  db:\n    environment:\n      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}\n", ""
        )
        req.write_text(req_text)
    return root


@needs_compose
def test_postgres_password_is_a_mount_not_an_environment_secret(tmp_path: Path) -> None:
    root = _bero_with_postgres_password_secret(tmp_path)
    config = load_project_config(root)
    render = render_env(config, "staging", adapter=_fake_adapter())
    db = render.files["quadlets/db.container"].splitlines()
    # One Podman secret, mounted: not also type=env, no POSTGRES_PASSWORD variable, no name clash.
    assert [ln for ln in db if ln.startswith("Secret=postgres_password,")] == [
        "Secret=postgres_password,type=mount,target=/run/secrets/postgres_password"
    ]
    assert not [ln for ln in db if "POSTGRES_PASSWORD=" in ln and "POSTGRES_PASSWORD_FILE" not in ln]
    # The plain setting is in db's env file; the password variable is nowhere.
    envfile = render.files["envfiles/db.env"].splitlines()
    assert "POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password" in envfile
    assert not [ln for ln in envfile if ln.startswith("POSTGRES_PASSWORD=")]
    assert json.loads(render.files["manifest.json"])["secrets"]["postgres_password"].upper() == "POSTGRES_PASSWORD"
    # The credential is still a required secret (`check`, `secrets push`): declared secrets are probed.
    assert required_secret_problems(config, render) == []
    from catalpa_tooling.fcos.render import declared_secret_problems

    assert declared_secret_problems(config, render.compose_file, render.env, allow_file=False) == []
    # And it is still required: without the credential the declared-secret check names it.
    without = {k: v for k, v in render.env.items() if k.upper() != "POSTGRES_PASSWORD"}
    missing = declared_secret_problems(config, render.compose_file, without, allow_file=False)
    assert len(missing) == 1 and "POSTGRES_PASSWORD" in missing[0]


@needs_compose
def test_migrated_bero_base_resolves_with_no_password_variable_on_db(tmp_path: Path) -> None:
    """Compose side of slice 7: `docker compose config` of the migrated base has the file setting and
    the secret on `db`, and no `POSTGRES_PASSWORD` in its environment (so `docker inspect` has none)."""
    from catalpa_tooling.fcos.render import declared_secret_problems, resolve_compose

    root = _bero_with_postgres_password_secret(tmp_path)
    config = load_project_config(root)
    env = {**os.environ, "POSTGRES_PASSWORD": "dummy", "DJANGO_DB": "x", "PROJECT_NAME": "p", "DJANGO_SECRET_KEY": "k", "METABASE_DB_PASSWORD": "m"}
    resolved = resolve_compose(config.repo_root, "compose.yaml", env)
    db = resolved["services"]["db"]
    assert "POSTGRES_PASSWORD" not in db["environment"]
    assert db["environment"]["POSTGRES_PASSWORD_FILE"] == "/run/secrets/postgres_password"
    assert [s["source"] for s in db["secrets"]] == ["postgres_password"]
    assert resolved["secrets"]["postgres_password"]["environment"] == "POSTGRES_PASSWORD"
    assert declared_secret_problems(config, "compose.yaml", env) == []
    # unset: the slice-5 probe names it
    no_pw = {k: v for k, v in env.items() if k != "POSTGRES_PASSWORD"}
    assert declared_secret_problems(config, "compose.yaml", no_pw) != []


# --- the Django secret key as a file (#149 slice 8, bero PR #2058) -------------------------------

_SK_SERVICES = ("django", "migrate", "collectstatic", "rq_worker", "rq_worker_transcoding")


def _bero_with_django_secret_key_secret(tmp_path: Path, *, migrated: bool = True) -> Path:
    """The bero fixture shaped like Bero's slice 8: one shared anchor gives ``django``, ``migrate``,
    ``collectstatic``, ``rq_worker`` and ``rq_worker_transcoding`` the compose secret ``django_secret_key``
    (source variable ``DJANGO_SECRET_KEY``) and ``DJANGO_SECRET_KEY_FILE``; ``compose.secrets.required.yaml``
    is ``services: {}``. ``migrated=False`` keeps the old variable form (and adds the worker)."""
    root = tmp_path / "bero"
    shutil.copytree(FIXTURES / "bero", root, ignore=shutil.ignore_patterns("expected"))
    compose = root / "base" / "compose.yaml"
    text = compose.read_text()
    transcoding = (
        "\n  rq_worker_transcoding:\n    <<: *django\n    restart: unless-stopped\n"
        "    command: python manage.py rqworker transcoding\n    depends_on:\n      - redis\n      - db\n"
    )
    text = text.replace("\n  metabase:\n", transcoding + "\n  metabase:\n", 1)
    if migrated:
        old = "  environment:\n    DJANGO_DB: ${DJANGO_DB}\n"
        assert old in text
        text = text.replace(
            old,
            "  secrets:\n    - django_secret_key\n  environment:\n"
            "    DJANGO_SECRET_KEY_FILE: /run/secrets/django_secret_key\n    DJANGO_DB: ${DJANGO_DB}\n",
            1,
        )
        text += "\nsecrets:\n  django_secret_key:\n    environment: DJANGO_SECRET_KEY\n"
        (root / "base" / "compose.secrets.required.yaml").write_text(
            "services:\n  db:\n    environment:\n"
            "      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}\n"
        )
    else:
        req = root / "base" / "compose.secrets.required.yaml"
        req.write_text(
            req.read_text()
            + "  rq_worker_transcoding:\n    environment:\n"
            "      DJANGO_SECRET_KEY: ${DJANGO_SECRET_KEY:?DJANGO_SECRET_KEY must be set}\n"
        )
    compose.write_text(text)
    return root


@needs_compose
def test_django_secret_key_is_a_mount_on_every_service_and_the_task_unit(tmp_path: Path) -> None:
    root = _bero_with_django_secret_key_secret(tmp_path)
    config = load_project_config(root)
    render = render_env(config, "staging", adapter=_fake_adapter())
    want = "Secret=django_secret_key,type=mount,target=/run/secrets/django_secret_key"
    for name in (*_SK_SERVICES, "django-task"):
        lines = render.files[f"quadlets/{name}.container"].splitlines()
        # exactly one Podman secret line for it, a mount, never also type=env
        assert [ln for ln in lines if ln.startswith("Secret=django_secret_key,")] == [want], name
        assert not [ln for ln in lines if "target=DJANGO_SECRET_KEY" in ln], name
        envfile = render.files[f"envfiles/{'django' if name == 'django-task' else name}.env"].splitlines()
        assert "DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key" in envfile, name
        assert not [ln for ln in envfile if ln.startswith("DJANGO_SECRET_KEY=")], name
    # no other unit (db, redis, metabase, caddy) gets it
    for path, body in render.files.items():
        if path.startswith("quadlets/") and path.endswith(".container"):
            name = path.split("/")[1].removesuffix(".container")
            if name not in (*_SK_SERVICES, "django-task"):
                assert "django_secret_key" not in body, name
    # the value is in no file of the render
    assert not [p for p, b in render.files.items() if "DJANGO_SECRET_KEY=" in b and "_FILE=" not in b]
    # still one required credential (`secrets push`, `check`), same Podman name: no clash
    assert json.loads(render.files["manifest.json"])["secrets"]["django_secret_key"].upper() == "DJANGO_SECRET_KEY"
    assert required_secret_problems(config, render) == []
    without = {k: v for k, v in render.env.items() if k.upper() != "DJANGO_SECRET_KEY"}
    missing = declared_secret_problems(config, render.compose_file, without, allow_file=False)
    assert len(missing) == 1 and "DJANGO_SECRET_KEY" in missing[0]


@needs_compose
def test_not_migrated_django_secret_key_stays_an_environment_secret(tmp_path: Path) -> None:
    root = _bero_with_django_secret_key_secret(tmp_path, migrated=False)
    config = load_project_config(root)
    render = render_env(config, "staging", adapter=_fake_adapter())
    for name in (*_SK_SERVICES, "django-task"):
        lines = render.files[f"quadlets/{name}.container"].splitlines()
        assert "Secret=django_secret_key,type=env,target=DJANGO_SECRET_KEY" in lines, name
        assert not [ln for ln in lines if "type=mount" in ln and "django_secret_key" in ln], name
    assert not any("DJANGO_SECRET_KEY_FILE" in b for b in render.files.values())


@needs_compose
def test_migrated_bero_base_resolves_with_the_key_as_a_file_on_compose(tmp_path: Path) -> None:
    """Compose side: `docker compose config` has the secret and the _FILE variable on all five services,
    no ``DJANGO_SECRET_KEY`` in any environment; unset, the slice-5 probe names it (empty counts as set
    for compose, so the probe is for unset only)."""
    from catalpa_tooling.fcos.render import resolve_compose

    root = _bero_with_django_secret_key_secret(tmp_path)
    config = load_project_config(root)
    env = {**os.environ, "POSTGRES_PASSWORD": "dummy", "DJANGO_DB": "x", "PROJECT_NAME": "p", "DJANGO_SECRET_KEY": "k", "METABASE_DB_PASSWORD": "m"}
    resolved = resolve_compose(config.repo_root, "compose.yaml", env)
    for name in _SK_SERVICES:
        svc = resolved["services"][name]
        assert "DJANGO_SECRET_KEY" not in svc["environment"], name
        assert svc["environment"]["DJANGO_SECRET_KEY_FILE"] == "/run/secrets/django_secret_key", name
        assert [s["source"] for s in svc["secrets"]] == ["django_secret_key"], name
    assert resolved["secrets"]["django_secret_key"]["environment"] == "DJANGO_SECRET_KEY"
    assert declared_secret_problems(config, "compose.yaml", env) == []
    unset = {k: v for k, v in env.items() if k != "DJANGO_SECRET_KEY"}
    problems = declared_secret_problems(config, "compose.yaml", unset)
    assert problems and all("DJANGO_SECRET_KEY" in p for p in problems)
    # Empty is "defined" for compose (it mounts NO file then; Django's settings refuse with a message naming the
    # file and this cause), so the probe, which treats empty as an off switch for optional secrets, accepts it.
    assert declared_secret_problems(config, "compose.yaml", {**env, "DJANGO_SECRET_KEY": ""}) == []


@pytest.mark.parametrize("path", ["/var/home/deploy/data", "/home/deploy", "/var/home"])
def test_a_data_folder_in_a_home_is_refused(path: str) -> None:
    """Root makes each volume's folder in the data folder; in a home, the account
    could link the way to anywhere root writes."""
    with pytest.raises(FcosConfigError, match="not in a home folder"):
        parse_fcos_settings({"storage": {"data_volume": {"path": path}}})
    assert parse_fcos_settings({"storage": {"data_volume": {"path": "/var/mnt/disk"}}}).data_mount == "/var/mnt/disk"
