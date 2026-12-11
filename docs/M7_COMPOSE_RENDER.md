# M7: compose hosts rendered too (design draft)

Status: draft for review, nothing built. Part of [TOOLING_2.md](TOOLING_2.md) (row M7).

## Problem

A quadlet host's desired state is a set of committed files under
`docker/envs/<env>/generated/fcos/`. `render` writes them, `check` and `diff` compare, `apply`
installs them. A compose (Ubuntu) host has no such thing. Its host-side state is made by
imperative commands that read `info.yaml`, `tooling.yaml` and credentials at run time and write
straight to the host:

| Today | Where | Writes on the host |
|---|---|---|
| `dk <env> install-systemd` / `db init --install-systemd` | `systemd_remote_install.py`, `systemd_render.py` | backup scripts, pgBackRest/restic units and timers, `EnvironmentFile`s (`render_pgbackrest_env`, `render_restic_env`) |
| `dk <env> zabbix install` | `zabbix_systemd.py` | agent unit, env file (merged with what is there; the render now owns it whole, see decision 2), userparams conf |
| `dk <env> storage ensure` / `ensure_volumes` | `host_storage.py`, `host_storage_mount.py` | host paths, DO volumes, mounts |
| `dk <env> db init` | `pgbackrest_db.py` | pgBackRest config, stanza |

Nothing is reviewable in a PR, nothing says what the host should look like, and drift is
invisible. Secrets are written from the operator's machine at install time.

## Goal

For a compose env: `render` / `check` / `diff` / `apply` work as for a quadlet env. The rendered
files are committed, `check` refuses a host command when they are stale, `apply` installs
them, and `diff` shows drift. The four imperative commands above are refused with a hint
pointing at `apply` (as `db init` / `install-systemd` already are on rendered quadlet hosts).

Non-goals: changing how compose runs the app (`docker compose up -d` stays); moving a compose
host to Fedora CoreOS (that is the cutover runbook); local dev.

## What gets rendered

Under `docker/envs/<env>/generated/compose/` (the `GENERATED_DIR` comment already reserves
room for per-target renders):

1. **Backup units and timers**: `<prefix>pgbackrest-backup-*.{service,timer}`,
   `<prefix>restic-files-backup.{service,timer}` and the two scripts, from the existing
   templates in `systemd/`. The plan logic (`fcos/backups.py: plan_backups`, schedules via
   `_template_schedule`) is runtime-neutral in intent but emits quadlet-shaped units today;
   it needs a compose-shaped emitter (units call `docker exec`/`docker run` as now) over the
   same `BackupPlan`.
2. **Env files** for those units, holding **no secret values**. Credentials are referenced the
   way the quadlet render does (markers in the committed file); values are supplied by
   `apply` at install time.
3. **Zabbix** (built): with `monitoring: zabbix`, the agent's systemd unit, userparameters
   file and the agent's env file, all three owned whole by the render (`ZBX_SERVER_HOST`,
   `ZBX_HOSTNAME`, `ZBX_ACTIVE_ALLOW`, `ZBX_METADATA`, other non-secret `ZBX_*` from `env:`, and
   `ZBX_TLSCONNECT=psk` when both PSK credentials exist). `apply` replaces the file, so a key only
   the host has is shown by `diff` and removed. The TLS PSK goes to a pushed file,
   `zabbix-agent2.psk` (root, group 1995, 0640), bind-mounted read-only and named by `ZBX_TLSPSKFILE`
   (#149 slice 3, [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-3-the-zabbix-psk-as-a-file-on-compose-hosts));
   its identity goes to a pushed `zabbix-agent2.secret.env` that the unit reads as a second
   `--env-file`. The agent is unprivileged, with a read-only Docker proxy and a backup-status timer
   beside it (#144, [ZABBIX_PRIVILEGES.md](ZABBIX_PRIVILEGES.md)).
   `apply` enables the unit and restarts it when its unit, userparameters or env file
   changed (not when it was just enabled). The docker group id can't be looked up by a render:
   a host `host create` built has 900 (recorded as `docker_group_gid`), any other needs
   `zabbix_docker_group_gid` under `env:` (`getent group docker` on the host); an agent
   image other than the default via `zabbix_image`. `zabbix install` is refused with
   `render: true` (`enable`, `disable`, `restart`, `logs` still work).
4. **Storage** (4a built; 4b is a decision, below): `diff` and `apply` cover each
   `storage.volumes` path. A path-only entry that is missing is created by `apply` (`install
   -d`, 0755, root). A DigitalOcean-backed entry is never created: if it isn't a mount point,
   `diff` and `apply` report it (a directory made there would put the data on the root disk).
   `storage ensure` on a `render: true` env only attaches and mounts DigitalOcean volumes (for
   an existing host; a new host gets them from `host create`); it no longer checks paths.
   `ensure_volumes` (the Docker volumes) is unchanged.

   **4b, `db init`: nothing to render.** `db init` is four steps: (1) create the external Docker
   volumes, (2) `materialize_configs`: write the pgBackRest and Postgres archive config into
   the `postgres_conf` and `pgbackrest_conf` Docker volumes from the credentials (the S3 key
   and secret included), (3) start `db`, (4) `stanza-create`. Steps 1 and 2 already run on every
   `dk <env>` that does a compose `up` (`should_materialize_for_compose`): the config files are
   rewritten from the credentials on each deploy, in Docker volumes, so they can't drift and
   aren't host files a render could describe. Only 3 and 4 are specific to `db init`, and 4 is
   a database action (`db configure stanza-create`). So the order for a new rendered compose
   host is: `apply` (directories, units, agent), `secrets push`, `dk <env>` (volumes, configs,
   start), `db configure stanza-create`. Options:
   - **A. Keep `db init` as it is**: an idempotent greenfield convenience that
     does 1-4 in one go; it writes no host file, so the render doesn't conflict. `db init
     --install-systemd` and `db install-systemd` stay refused.
   - **B. Refuse `db init`** (chosen) on a `render: true` env with that sequence as the hint. Matches
     "replacing `db init`" in the milestone, but removes a working shortcut for nothing the
     render does.

   **Fresh host with `backups: [db]`: create the stanza promptly.** Bring `db` up, then run
   `dk <env> db configure stanza-create` and `dk <env> db configure verify` straight away. Until the
   stanza exists, `db` restarts about every 10 seconds: the asynchronous `archive-push` exits 103 and
   the postmaster treats that as a crashed child. No data is lost, and `dk <env> db info` meanwhile
   reports a missing stanza path. (Tracked in #300; a hint or a one-off `stanza-create` before the
   first start are 2.x options.) `secrets push` needs the stanza name before then: set
   `PGBR_S3_WRITE_STANZA` under `env:` in `info.yaml` (or `pgbr_s3_write_stanza` in `credentials.yaml`).

   A first `dk <env>` before `apply` fails on a missing storage directory (the up's path check);
   on a `render: true` env that failure now adds "run `dk <env> apply`".
5. **Docs and handover** (built): `UPGRADING_2.md` section 6, `HANDOVER.md`, a neutral header in
   every generated file, and beside each render an `install.sh` (units, scripts, directories, the
   Zabbix env file; `DESTDIR` to look first), a `README.md` and an example for each secret
   file. **No `--adopt`** (Peter, 2026-11-30): `diff` already shows what the first `apply` replaces,
   with secrets redacted, so a separate adopt mode adds a second state for little.

Each slice lands on `dev-2.0` as its own PR and is tried through an editable install in a
compose project before it lands (swlt_ws2 is the reference for old compose hosts).

## Decisions (Peter, 2026-11-30)

1. **Opt-in**: a per-env boolean in `info.yaml` (working name `render: true`). Making it the
   default for `runtime: compose` is a later breaking change.
2. **Zabbix env file**: ~~the render owns named keys and keeps the host's others~~ superseded
   (Peter, 2026-12-01, after the throwaway-host test): a key that only the host has was invisible to
   `diff`, so the render owns the whole file. A project that needs another `ZBX_*` setting puts it
   under `env:` in `info.yaml`. A feature the render drops takes its files with it, the pushed
   `*.secret.env` included (it is rebuilt from the credentials if the feature returns).
3. **Secrets**: values go into root-owned 0600 files via `secrets push`: env files for pgBackRest's stanza (from `credentials.yaml`'s `pgbr_s3_write_stanza`, else
   from `PGBR_S3_WRITE_STANZA` under `env:` in `info.yaml`; credentials wins) and the
   Zabbix agent, and, for restic, **files in the root-only directory `<config_dir>/restic-secrets/`**
   (`restic_repository`, `restic_password`, `aws_credentials` composed from the two S3 keys, `region.env`),
   which the backup script and the status script bind-mount read-only into the restic container
   (`RESTIC_*_FILE`, `AWS_SHARED_CREDENTIALS_FILE`; #149 slice 4,
   [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-4-status-restic-on-rendered-compose-hosts-built-not-hand-tested)).
   `apply` installs only committed files, so `check` and `diff` never see values.
4. **Restarts**: `apply` never touches app containers. It restarts the Zabbix agent unit and
   changed timers automatically, and lists them in `--dry-run`.
5. **Stale render**: a bare `dk <env>` on an opted-in compose env warns and deploys.
   `apply` and `secrets push` refuse when the render is stale, as the quadlet ones do.
6. **Layout**: new `compose_render/` package beside `fcos/`. No move-first PR. The apply-target
   seam goes into `fcos/host.py` in slice 1 and `compose_render/` imports the neutral pieces
   (`settings.runtime_of`, `render.generated_dir`/`compare_render`/`write_render`, `host.Host`,
   the plan/describe code) from `fcos/` where they are. Once a second consumer exists, a
   mechanical rename out of `fcos/` can follow with re-export shims; the cycles through
   `fcos/cli.py` and the 16 test files importing `fcos` are why it isn't done first.
7. **Timing**: all five slices land before the 2.0.0 merge, in betas, each as its own PR into
   `dev-2.0`.
