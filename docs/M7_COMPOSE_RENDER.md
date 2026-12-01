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
| `dk <env> zabbix install` | `zabbix_systemd.py` | agent unit, env file (merged with what is there), userparams conf |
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
   file and a *merged* env file. The render lists the keys it owns (`ZBX_SERVER_HOST`,
   `ZBX_HOSTNAME`, `ZBX_ACTIVE_ALLOW`, `ZBX_METADATA`, other non-secret `ZBX_*`, and
   `ZBX_TLSCONNECT=psk` when both PSK credentials exist); `apply` sets those and keeps every
   other line on the host. Credential-valued keys (the TLS PSK and its identity) go to a
   pushed `zabbix-agent2.secret.env` that the unit reads as a second `--env-file`; an old PSK
   left in the merged file is harmless (the later file wins) and can be removed by hand.
   `apply` enables the unit and restarts it when its unit, userparameters or env file
   changed (not when it was just enabled). The docker group id can't be looked up by a render:
   set `zabbix_docker_group_gid` under `env:` (`getent group docker` on the host); an agent
   image other than the default via `zabbix_image`. `zabbix install` is refused with
   `render: true` (`enable`, `disable`, `restart`, `logs` still work).
4. **Storage**: a declarative host-paths/volumes section in the manifest (what `storage.volumes`
   and `storage.data_volume` say), applied idempotently by `apply`. Creating DigitalOcean
   volumes is host *creation* and stays in `host create`; `apply` only creates directories and
   verifies mounts.
5. A **manifest** like `manifest.json`: file list, owners, modes, timers, secrets, so `diff`
   and `apply` can remove files a later render no longer has.

## Reuse vs new

- Reuse unchanged: `compare_render`, `write_render`, `Committed`, the plan/describe/diff machinery
  in `fcos/host.py` (`make_plan`, `describe`), settings parsing where it is not quadlet-specific.
- Needs a seam: `host.py`'s `apply_script` assumes a rootless Podman host (core + deploy
  accounts, user systemd, quadlet generator, `podman unshare`). A compose host has one
  `docker_host` login, root or sudo, system systemd and Docker. Extract an "apply target"
  interface (install files, daemon-reload, enable timers, restart what changed) with a quadlet
  and a compose implementation, in the same way M5 did for `StackBackend`.
- New: compose emitter for backups, a compose `restarts_for` (which timers/services to
  restart after a file change; compose containers themselves are not touched by `apply`),
  secret push to env files (root-owned, 0600) instead of Podman secrets.

## Commands

| Command | Compose behaviour after M7 |
|---|---|
| `render`, `check`, `diff` | Write / compare the committed render. `check` runs in CI like the quadlet one |
| `apply [--dry-run]` | Install files, `daemon-reload`, enable timers, create storage dirs. Never restarts the app |
| `secrets push` | Writes credential values into the env files on the host |
| bare `dk <env>` | Unchanged for compose (`up -d`); optionally warns when `check` is stale (decided: warn and deploy) |
| `install-systemd`, `zabbix install`, `storage ensure`, `db init` | Refused with a hint on envs that opted in. `db init` keeps the pgBackRest stanza creation (`db configure stanza-create`), which is a database action, not host config |

## Opt-in and migration

Existing hosts were installed imperatively, so the first `apply` must not fight them.

- Opt-in per env in `info.yaml` (working name `render: true`), so projects move one env at a
  time and 1.x users are unaffected.
- First `diff` on an existing host shows every file as changed or adopted. `apply --adopt`
  (first run only) records current host files as the baseline when content matches the
  render, and lists those that don't, so a project can reconcile before applying.
- Zabbix's env file is merged on the host today (`_merge_env_keys`) to keep host-local keys
  such as generated metadata tokens. The render needs a rule: keys the render owns are
  overwritten, other keys are preserved. This is the riskiest part of the migration.

## Slices

1. **Opt-in + manifest** (built): `render: true`, `compose_render/`, `render`/`check` with a
   storage-only manifest. No host writes. `diff` and `apply` answer "not built yet". The
   apply-target seam moved to slice 2: slice 1 has nothing to install, so a seam would have
   no consumer to shape it (`Committed` also assumes a rootless Podman host: `user`, `uid`,
   `home`).
2. **Backups** (built): pgBackRest and restic units, timers, scripts and committed env files;
   `*.secret.env` files pushed by `secrets push` (pgBackRest's stanza, restic's repository and
   keys; units read them as a second `EnvironmentFile=-`); `diff`, `apply` (files, `daemon-reload`,
   enable timers, restart changed timers, remove dropped files) and `secrets push`;
   `install-systemd` / `db init --install-systemd` refused with `render: true`. The seam
   was not extracted: `compose_render/host.py` reuses `fcos.host`'s `Host`, `Change`, `Plan`
   and `describe` and has its own plan/apply for the one-login system-systemd host. Extract
   a shared interface when slice 3 or 4 shows what the two have in common. Hand-test on a
   project with a compose host.
3. **Zabbix**: agent unit, userparams conf, env file skeleton. `render_userparams_conf` and
   `_unit_file_content` already build text and are reused; `monitoring_files` in
   `fcos/monitoring.py` is the quadlet counterpart.
4. **Storage**: a declarative host-paths/volumes section in the manifest (what `storage.volumes`
   and `storage.data_volume` say), applied idempotently by `apply`. Creating DigitalOcean
   volumes is host *creation* and stays in `host create`; `apply` only creates directories and
   verifies mounts.
5. A **manifest** like `manifest.json`: file list, owners, modes, timers, secrets, so `diff`
   and `apply` can remove files a later render no longer has.

## Reuse vs new

- Reuse unchanged: `compare_render`, `write_render`, `Committed`, the plan/describe/diff machinery
  in `fcos/host.py` (`make_plan`, `describe`), settings parsing where it is not quadlet-specific.
- Needs a seam: `host.py`'s `apply_script` assumes a rootless Podman host (core + deploy
  accounts, user systemd, quadlet generator, `podman unshare`). A compose host has one
  `docker_host` login, root or sudo, system systemd and Docker. Extract an "apply target"
  interface (install files, daemon-reload, enable timers, restart what changed) with a quadlet
  and a compose implementation, in the same way M5 did for `StackBackend`.
- New: compose emitter for backups, a compose `restarts_for` (which timers/services to
  restart after a file change; compose containers themselves are not touched by `apply`),
  secret push to env files (root-owned, 0600) instead of Podman secrets.

## Commands

| Command | Compose behaviour after M7 |
|---|---|
| `render`, `check`, `diff` | Write / compare the committed render. `check` runs in CI like the quadlet one |
| `apply [--dry-run]` | Install files, `daemon-reload`, enable timers, create storage dirs. Never restarts the app |
| `secrets push` | Writes credential values into the env files on the host |
| bare `dk <env>` | Unchanged for compose (`up -d`); optionally warns when `check` is stale (decided: warn and deploy) |
| `install-systemd`, `zabbix install`, `storage ensure`, `db init` | Refused with a hint on envs that opted in. `db init` keeps the pgBackRest stanza creation (`db configure stanza-create`), which is a database action, not host config |

## Opt-in and migration

Existing hosts were installed imperatively, so the first `apply` must not fight them.

- Opt-in per env in `info.yaml` (working name `render: true`), so projects move one env at a
  time and 1.x users are unaffected.
- First `diff` on an existing host shows every file as changed or adopted. `apply --adopt`
  (first run only) records current host files as the baseline when content matches the
  render, and lists those that don't, so a project can reconcile before applying.
- Zabbix's env file is merged on the host today (`_merge_env_keys`) to keep host-local keys
  such as generated metadata tokens. The render needs a rule: keys the render owns are
  overwritten, other keys are preserved. This is the riskiest part of the migration.

## Slices

1. **Opt-in + manifest** (built): `render: true`, `compose_render/`, `render`/`check` with a
   storage-only manifest. No host writes. `diff` and `apply` answer "not built yet". The
   apply-target seam moved to slice 2: slice 1 has nothing to install, so a seam would have
   no consumer to shape it (`Committed` also assumes a rootless Podman host: `user`, `uid`,
   `home`).
2. **Backups**: compose emitter, env files, timers; `apply` for them; refuse
   `install-systemd` on opted-in envs. Hand-test on a project with a staging compose host.
3. **Zabbix**: render + merge rule; refuse `zabbix install`.
4. **Storage**: declarative paths in `apply`; refuse `storage ensure`; `db init` reduced to the
   stanza.
5. **Docs and UPGRADING_2**: per-command mapping, `--adopt` walkthrough.

Each slice lands on `dev-2.0` as its own PR and is tried through an editable install in a
compose project before it lands (swlt_ws2 is the reference for old compose hosts).

## Decisions (Peter, 2026-11-30)

1. **Opt-in**: a per-env boolean in `info.yaml` (working name `render: true`). Making it the
   default for `runtime: compose` is a later breaking change.
2. **Zabbix env file**: the render owns a fixed list of named keys and overwrites them; other
   keys on the host (such as generated metadata tokens) are kept.
3. **Secrets**: values go into root-owned 0600 env files via `secrets push`. `apply` installs
   only committed files, so `check` and `diff` never see values.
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
