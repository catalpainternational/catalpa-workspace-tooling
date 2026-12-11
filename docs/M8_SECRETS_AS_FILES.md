# M8: secrets as files: status, and how to continue

Status as of 2026-12-03. Part of [TOOLING_2.md](TOOLING_2.md) (rows M8 and M8q); issue
[#149](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/149). This page is for
whoever picks the work up next, human or agent: what is done, what is decided, what is open, and how
the hand-tests were run. It does not repeat the designs; it points at them. Check the live state
before trusting the tables below: `gh pr list`, `gh issue view 149`, the project board.

**Why.** An infostealer collected process environments on staging (2026-10-26). dk passed every
credential to containers as environment variables, which `/proc/<pid>/environ` (and, for compose,
`docker inspect`) shows. The fix is that the app reads a file, so the value is in no environment.
An entrypoint that exports a value it read from a file does not help: the exported value is in
`/proc/<pid>/environ` again. The app itself must read the file.

## Where the designs are

| Topic | File |
|---|---|
| Compose hosts: compose `secrets:` from `environment:`, the app reads `<NAME>_FILE`; what was tested; the Django helper; migration | [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md) |
| pgBackRest settings as `PGBACKREST_*` plus a 0600 conf file written by the entrypoint | [PGBACKREST_ENV.md](PGBACKREST_ENV.md) |
| Quadlet (Fedora CoreOS) hosts: compose secrets as Podman `type=mount` secrets; the Q1 to Q5 build plan, per-slice status and hand-test results | [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#quadlet-hosts-fedora-coreos) |
| The wider ten-slice plan, with the maintainer's five decisions | comments on #149 (the spike comment and "Maintainer decisions on the spike") |

## Compose and Bero slices (the plan on #149)

| # | Slice | State |
|---|---|---|
| 1 | pgBackRest as `PGBACKREST_*` env, additive (dk) | merged (#275; follow-up #278 stopped empty `PGBR_S3_WRITE_*` defaults counting as credentials) |
| 2 | Remove the pgBackRest conf volumes and their code (dk) | **split into three, planned 2026-12-03.** `pgbackrest_volume_config.py` (1,800 lines) mixes the conf-volume code (A, to delete), generic stack-volume helpers other modules import (B, to keep) and pgBackRest operations that read the volume (C, which need another source for credentials). **2-pre:** move B into its own module, no behaviour change (merged, #290). **2a (required): built** (PR "pgBackRest one-offs get credentials through pgbackrest-secret-conf", dk side only): for an opted-in project the group-C one-offs (`stanza-create --no-online`, the repository probe, `verify`, and `restore` via `compose run`) and Q5's quadlet one-offs (`db restore`, `restore`, `restorable()`) get credentials through the `pgbackrest-secret-conf` helper that the image provides ([contract](PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1); what changed per command: [PGBACKREST_ENV.md "What changes in dk"](PGBACKREST_ENV.md#what-changes-in-dk)); the conf volumes are not materialized for them. **Compose read mode (found by the maintainer's hand-test, fixed): the READ settings go to the one-off as variables, not a conf volume.** **Hand-tested by the maintainer on 2026-12-03 at b27cd42, local Docker with the local-e2e stub image and a real Spaces bucket (sgp1), real Postgres: WRITE mode through the helper with no conf volume (`db configure stanza-create`, `db info` with WAL archiving confirmed, `db configure verify`, `db backup full`, `db restore -- --type=immediate --target-action=promote`: marker table back, later table gone, promoted; repeated on the final build); READ mode (`restore_from`), compose, opted in: `dk reader db restore -- --type=immediate --target-action=promote` against the same bucket (restore one-off with the read settings as variables, 22.9MB, 971 files; the replay one-off's temporary Postgres, `archive-get`, promote, stop; `db` recreated once with no read settings; `dk_marker` present, `dk_after` absent, not in recovery; the final `db` has 0 files in /run/secrets, 0 in /etc/pgbackrest/conf.d, 0 `PGBACKREST_REPO1_S3` variables). The real CLI's messages: an image without the helper gives the missing-helper message (exit 1, nothing stopped); an unreachable Docker host gives "could not check", not the missing-helper text. Still untested: Podman and the quadlet one-offs on a real host; a real Bero `db` image with the helper and its entrypoint (slice 6, Bero draft PR #2055; the stub entrypoint stands in); a real droplet; a read-mode restore where the source database uses non-default `max_connections` or similar (the replay's temporary Postgres runs on PostgreSQL's defaults plus the restored config, as on quadlet: check Bero's db settings against this before relying on read-mode restores, e.g. prod into staging). See "Slice 2a hand-test plan" below.** **Guards for an opted-in project (built, unproven on a host): dk refuses an old pgBackRest conf volume still mounted by `db` and an incomplete write configuration, before it starts or changes anything ([PGBACKREST_ENV.md](PGBACKREST_ENV.md#what-dk-checks-for-an-opted-in-project)).** **2b (deferred to 2.x, decided 2026-12-03; not part of 2.0.0):** delete group A and port about 51 test references once every compose project has migrated. Not needed for the security goal: the S3 key in the conf volume is a file, not an environment variable. Risks for 2b: `db restore`, a recreate of a real `db`, two sources of `archive_command`, a changed stanza name breaking the backup chain, stale volumes left on hosts |
| 3 | Zabbix PSK as a file on compose hosts (dk) | **merged (#293), hand-tested** together with slice 4 on an Ubuntu droplet (2026-12-03, results on #293/#294; the quadlet one is Q3, below); see [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-3-the-zabbix-psk-as-a-file-on-compose-hosts) |
| 4 | restic secrets as files on compose hosts (dk) | **merged (#294), hand-tested** with slice 3 on an Ubuntu droplet and real Spaces (2026-12-03, results on #294): `secrets push` writes a root-only `<config_dir>/restic-secrets/` (`restic_repository`, `restic_password`, one composed `aws_credentials`, `region.env`); the unit, the status script and dk's own restic one-offs (`files init|backup|snapshots|check|stats|restore`, `restore`, `restore_from` read mode) read them through `RESTIC_*_FILE` / `AWS_SHARED_CREDENTIALS_FILE`. Existing hosts: `render`, `secrets push`, then `apply` (removes the old `restic-files-backup.secret.env`). Not covered by the hand-test: S3 key rotation, the stale-volume sweep and SIGTERM cleanup (unit tests only). Details and the hand-test plan: [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-4-status-restic-on-rendered-compose-hosts-built-not-hand-tested) |
| 5 | `check` probe for declared secrets | merged (#276 for rendered compose hosts, #277 preflight on `dk <env> up` for plain compose) |
| 6 to 9 | Bero base: `db` entrypoint reading the pgBackRest files (6), `POSTGRES_PASSWORD_FILE` (7), the Django helper and `DJANGO_SECRET_KEY` (8), then OAuth, SMTP, VAPID (9) | **All required for 2.0.0 (decided 2026-12-04).** The maintainer owns the Bero base and all Bero projects. **Slice 6: built and hand-tested, not merged:** draft bero PR #2055 (head 460c3564; the helper `pgbackrest-secret-conf` in the `db` image, the entrypoint step, two compose secrets declared in the base `compose.yaml` and sourced from `PGBR_S3_WRITE_KEY`/`_SECRET`, no conf volumes; a project without backups defines the two as empty lines in its project-root `.env`). Hand-tested on 2026-12-04 on a real Ubuntu droplet (compose, `render: true`) and a real Fedora CoreOS droplet (quadlet), tooling dev-2.0 at ab3280a, real Spaces: stanza-create, verify, full and incremental backup, restore (`--type=immediate`), key rotation, the S3 key in 0 process environments and in no `docker`/`podman inspect`, both entrypoint refusals (secret files missing; an old conf volume mounted next to the secrets); results on the PR. Not tested: an upgrade of a host that already uses the old conf volumes; read-mode restore with the real image. **Slice 7, dk half: merged (#304); hand-tested 2026-12-07 (see "Combined hand-test" below).** The Bero half is draft bero PR #2057, stacked on #2055 (image test 108/108); it pins a newer postgres base digest (18.7) because the 18.4 digest keeps the password in the server environment after init (see COMPOSE_SECRETS.md). The dk half: dk's own `db` commands (`db pgdump`, `restore`, drop/create, `db_psql` hooks on compose and quadlet) read the superuser password from `/run/secrets/postgres_password` and fall back to `$POSTGRES_PASSWORD`, so they work once the Bero base moves to `POSTGRES_PASSWORD_FILE` (the Bero half is the maintainer's); see [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-7-the-postgres-superuser-password-as-a-file-dk-half). Tested locally against a real postgres:18 (`docs/postgres-password-file/test-dk-db-helpers.sh`). **Slice 8 (`DJANGO_SECRET_KEY`): Bero half built, draft bero PR #2058 (head 8bf3e11d, stacked on #2057); dk half checked, no code change needed: draft #308 (tests and docs, see [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-8-the-django-secret-key-as-a-file-dk-half)). Hand-tested 2026-12-07 with slices 6 and 7. Slice 9: built, draft bero PR #2061 (head 2e9f914d, stacked on #2058), with a dk marker (draft #309, below), hand-tested 2026-12-07 (see "Final hand-test of slices 6 to 9")** (scope: Bero: DB role passwords init-only, `MB_DB_PASS_FILE`, `MB_EMAIL_SMTP_PASSWORD_FILE`, `SMTP_PASS`, `GOOGLE_CLIENT_SECRET`, `VAPID_PRIVATE_KEY`; optional ones as empty `.env` lines; stacked as a draft PR on #2058; `MB_ENCRYPTION_SECRET_KEY` is left out of 2.0, bero#2060, because Metabase does not read it from a file). The three Bero PRs stay unmerged until slice 9 is done**, and it needs the same read-the-file work in the app (an entrypoint-exported value is still in `/proc/<pid>/environ`). Found in slice 6 (Bero, not dk): `DJANGO_SECRET_KEY` silently falls back to "default_secret_key" (bero#2056). **Slice 9, dk half (draft #309): optional secrets: a compose secret marked `x-dk-optional: true` is off when the env has no credential; required ones still refused. Unit-tested, and run on a real compose host and a fresh Fedora CoreOS host on 2026-12-07 (see "Final hand-test of slices 6 to 9"); the Bero base marks its five optional secrets (see [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#slice-9-optional-secrets-x-dk-optional)).** |
| 10 | Images we don't build (Metabase, Caddy) | **probed locally 2026-12-04; the "accept the exposure" decision no longer applies.** **Caddy: nothing to accept.** In the Bero base its environment holds only origins and site addresses (`BERO_ORIGIN`, `CADDY_*_SITE_ADDRESS`, `DEBUG`, `LOCAL_CERTS`) and its Caddyfile reads no secret; its TLS keys are files in the `caddy_data` volume. **Metabase v0.62.x (the tag Bero pins) accepts both its secrets as files, but only halfway (correction 2026-12-07): its `run_metabase.sh` reads the file and EXPORTS the value into the JVM's environment (the stock `file_env` pattern, without the `unset` that postgres does), so the value sits in Metabase's own `/proc/1/environ` while staying out of compose config and `docker inspect`. The 2026-12-04 probe checked only that the file is the source:** `MB_DB_PASS_FILE` works against a real Postgres (control with `MB_DB_PASS` starts; the right password in a file starts; a wrong password in a file fails with `password authentication failed`, so the file is the source), and `MB_EMAIL_SMTP_PASSWORD_FILE` is picked up (the settings API reports the setting as env-sourced with the `_FILE` variable and not without it; not tested: that mail is actually sent). So Metabase can go into Bero slice 9 (`MB_DB_PASS` and `MB_EMAIL_SMTP_PASSWORD` become compose secrets mounted at a path, the `_FILE` variables point at them) instead of staying an accepted exposure. Local probe, dummy values, `docker compose`, no hosts; Docker 29.8.2, Compose v5.6.0. Not tested: a real Bero Metabase on a host. |
| 11 | Bero PR "slice 10" (bero #2062): the database stops trusting the Docker network | **Bero only, no dk change; built, not merged (stacked on #2061; head d8f4835c when written), hand-tested locally 2026-12-08 on a clone of an old dev cluster (see "Local hand-test of Bero's slice 10").** (The Bero PR calls it slice 10; it is not row 10 above.) `docker/postgres/pg_hba.conf` trusts only the unix socket and loopback inside `db`; every other client, the Docker bridge networks included, authenticates with SCRAM, so the role passwords from slice 9 are really checked. The two database role passwords and a new `zabbix_password` (the role no longer has the default `zabbix`) become required secret files: no `x-dk-optional` on them, so dk refuses them undefined as before slice 9, and `01-init.sh` stops when a file is missing. Role passwords stay init only. **Every existing env needs a `zabbix_password` credential, and an existing cluster's roles have no password until the hand `ALTER ROLE` blocks run** (Django and Metabase are refused until then; the blocks carry `SET log_min_error_statement = panic`, because a failed `ALTER ROLE` otherwise logs the value). New in the same PR: `mb-set-warehouse-password` (and the restore follow-ups call it), because Metabase's stored warehouse connection keeps its own copy of the password. The Zabbix agent's own login lives outside the Bero repository and must be updated by hand. |

## Quadlet slices (option A: compose secrets map to Podman `type=mount` secrets)

| # | Slice | State |
|---|---|---|
| spike | what works on real Fedora CoreOS | merged (#281) |
| Q1 | render compose `secrets:` as `Secret=…,type=mount` | merged (#282), hand-tested on a droplet |
| Q2 | `check` and `secrets push` for compose secrets | merged (#283), hand-tested |
| Q3 | Zabbix agent PSK as a mounted file | merged (#284), hand-tested together with Q4 |
| Q4 | restic as files; `secrets push` composes the AWS credentials file | merged (#286), hand-tested |
| Q5 | pgBackRest S3 key and secret as files | merged ([#289](https://github.com/catalpainternational/catalpa-workspace-tooling/pull/289)); the `restorable()` change hand-tested on a droplet, the opt-in itself not (no image reads the files yet). dk side only: a project that declares the two S3 credentials as compose secrets gets them as mounts in `db`, no `type=env`; others unchanged. Only Bero slice 6 can prove archive-push, `db backup`, `db info` and `db restore`. `db restore`, `restore` and `host create`'s restore check were refused for an opted-in env until slice 2a (built, unproven): they now run through the image's `pgbackrest-secret-conf` helper and stop with a message when the image has none. Details: [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#q5-status-built-partly-hand-tested) |

## Decisions already made

- First step is pgBackRest, then `POSTGRES_PASSWORD`, then `DJANGO_SECRET_KEY`; not bundled into one Bero release.
- One Django helper module in the Bero base, not copied per project (not named `secrets.py`).
- Metabase and Caddy: accept the exposure, record it. **Superseded 2026-12-04 by the slice 10 probe:** Caddy has no secret in its environment, and Metabase reads both of its secrets from files, so it goes into Bero slice 9. **Correction 2026-12-07:** Metabase then exports the value into its own process environment (`run_metabase.sh` `file_env`), so for Metabase `_FILE` removes the value from compose config and `inspect` but not from `/proc/1/environ`; Bero PR #2061 documents this as a known limit, and leaving `METABASE_DB_PASSWORD` unset (trust auth on the bridge) keeps it out of the environment entirely.
- Agents here do not edit consumer projects; the maintainer owns the Bero base and Bero projects.
- The `check` probe goes before any env gets a secret in prod (done).
- Quadlet hosts get compose secrets (option A), so one compose file and one app helper work on both runtimes.
- `secrets push` composes restic's AWS credentials file from the two credentials (not left as env).
- The move of prod to Fedora CoreOS comes last, after a solid v2.0 candidate or release.
- The maintainer hand-tests on throwaway droplets across a range of projects.
- Secret file defaults follow compose: root-owned 0444, `uid`/`gid`/`mode` only where dk sets them; `file:` sources are refused on rendered hosts; an optional secret is absent from `credentials.yaml` and defined empty in `info.yaml` `env:`.

## What is still open or unproven

- The Zabbix server accepting the PSK and showing the host available (needs server-side host rules); a real Postgres or Django reading a mounted file under the quadlet ID-range map (Bero doesn't read files yet).
- Read-mode restic restore (`restic_read_*`, `restore_from`) with the new units; migrating an existing host from the old unit (push the new secret before `apply`); a non-S3 restic repository.
- Compose slice 2b (above). The compose Zabbix PSK is slice 3 and restic's secrets are slice 4; both merged and hand-tested together on a droplet (2026-12-03).
- **Decisions on slice 2.** **Decided (2026-12-03):** 2b, deleting the conf-volume code, is not required for 2.0.0: 2-pre and 2a ship in 2.0, and the deletion waits for 2.x, once Bero and the other compose projects have migrated. **Decided (2026-12-03):** the one-offs get their credentials from the `pgbackrest-secret-conf` helper in the `db` image (contract and tested reference script in [PGBACKREST_ENV.md](PGBACKREST_ENV.md)), not from a dk wrapper that exports the files into the one-off's environment. **Not decided yet:** who writes the helper into the Bero image: it is part of Bero slice 6, which gates the 2a hand-tests (dk's side is built and stops with a clear message while an image has no helper).
- #287 (restic region and repository needn't be credentials) is in the backlog, not for 2.0. #279 (stale text) is not scoped.
- Tooling 2.0 scope is #144, #149, #241 and the #271 regression (its fix, #273, is merged; the issue is still open because PRs into `dev-2.0` don't auto-close issues); #210 is the draft PR of `dev-2.0` into `main` and conflicts with `main`: do it last.

## Slice 2a hand-test plan

dk's side is built. **Run locally on 2026-12-03** (compose, WRITE and READ mode, real S3, the local-e2e stub image: results in the slice 2 row above and in
[`local-e2e/README.md`](pgbackrest-secret-conf/local-e2e/README.md), whose Parts B, C and D are that run). The plan below is what a real image and a
real host still need (Bero slice 6: the entrypoint step and `/usr/local/bin/pgbackrest-secret-conf`, contract v1), and the quadlet half, which was not run. Both hosts are throwaways with a **new, never-used** Spaces
bucket; the project's compose declares `pgbackrest_s3_key`/`_key_secret` from `PGBR_S3_WRITE_KEY`/`_SECRET` and lists
them on `db`. One command at a time, from the project folder, never printing a value. Local, no image needed:
`sh docs/pgbackrest-secret-conf/test-dk-one-offs.sh`.

**Never on a real project: throwaway hosts and a new bucket only; `db restore` and `host destroy` below destroy data.**

Compose (a `render: true` env or plain compose on a throwaway droplet):

1. Before the image has the helper, on purpose: `dk <env> db configure stanza-create` stops with the message that names
   `PGBACKREST_ENV.md#one-off-containers-…` and Bero slice 6, and runs no `stanza-create`.
2. With the image: `dk <env>` (up) prints "volume config: not used"; no `*_pgbackrest_conf` volume is written or mounted
   by dk (`docker volume inspect` shows the empty ones, if the compose still declares them).
3. `dk <env> db configure stanza-create`: the probe says no stanza, `stanza-create` succeeds; `dk <env> db info` shows
   status ok. `dk <env> db configure verify` passes; remove one secret source and it fails (helper exit 65).
4. `dk <env> db backup full`, then `dk <env> db restore --dry-run` (prints the helper command, `Volume config: not used`),
   then `dk <env> db restore`: the cluster recovers.
5. `docker inspect` of the db container and of a one-off (`docker compose run -d …` by hand) shows no S3 key or secret in
   `Config.Env`.
6. Read mode on an opted-in project (`restore_from`, `PGBR_S3_READ_*`, compose still declaring the two secrets): `db restore`
   passes the READ settings as variables of the one-off (bare `-e NAME`, no helper, no conf volume); `dk <env> db restore --dry-run`
   prints names only and says the volume config is not used. **Run it for real: Part C of
   [`docs/pgbackrest-secret-conf/local-e2e/README.md`](pgbackrest-secret-conf/local-e2e/README.md)** (a restore from Part B's bucket must
   give `dk_marker||f`). Found by the hand-test that the first version of this slice ran pgBackRest with no config here. Recovery runs in a second one-off (temporary PostgreSQL, `archive-get`, promote, stop), then `db` is recreated once with no read settings: afterwards `docker exec <project>-db-1 sh -c 'ls /run/secrets; ls /etc/pgbackrest/conf.d; env | grep -c PGBACKREST_REPO1_S3'` must show no secret files, no `10-secret.conf` and 0. Real-Docker run with a POSIX repository, no S3: `sh docs/pgbackrest-secret-conf/test-dk-read-recovery.sh`.
7. A `stack.services.db` that is not `db`: `db restore` stops, runs, restarts and waits on that service.

Quadlet (a throwaway Fedora CoreOS host, as in "How the hand-tests were run"):

1. `host create` on a new volume **without** `--empty` and an image without the helper: stops "pgbackrest-secret-conf"
   (`restorable()`), before anything is stopped. With the image and an empty repository: starts (the lookup counts as empty).
2. After a backup exists: `host destroy`/`host create` again on a fresh volume restores from it (`restorable()` finds the
   backup, `db restore` runs the helper one-off). A deliberately wrong key still stops `host create` ("Not starting an empty
   volume over backups that may exist").
3. `dk <env> db restore --dry-run` prints `podman run … --user root --entrypoint /usr/local/bin/pgbackrest-secret-conf … --user postgres -- sh -c …`.
4. Rootless Podman specifics this plan exists for: the `0400` secret mount is readable by in-container root under the
   unit's ID map; the helper's chown to `postgres` works under that map; `Secret=` flags on a one-off start.

## How to work on it

- Read `AGENTS.md`. One worktree per task under `.worktrees/`, cut from a freshly fetched `origin/dev-2.0`, one PR per slice against `dev-2.0`; branch names `feat/149-<slice>`. Merges here are squash merges, so remove a merged local branch with `git branch -D` after confirming the PR is merged and nothing is unpushed.
- A docs-only change may be fast-forward pushed straight to `dev-2.0` (the maintainer allowed it); anything touching code, tests, `pyproject.toml`, scripts, CI or agent config goes through a PR.
- Slices that land in parallel conflict in `CHANGELOG.md`, `COMPOSE_SECRETS.md` and `TOOLING_2.md` (both sides edit the same status lines). Resolve by keeping both sides' content. Edit these files with an editor tool or a script, never `sed -i`: on macOS it leaves `*-e` backup files, and one (`CHANGELOG.md-e`) was once committed (#285 removed it).
- Each slice's PR states what is untested and what an existing host needs when it moves to the new unit. Keep the status sections in `COMPOSE_SECRETS.md` current: after a hand-test, replace "untested" text with what was run, and keep a plain list of what is still not proven.

## How the hand-tests were run

Agents prepare, read and verify; the **maintainer runs anything that provisions, destroys, rotates or pushes secrets**, one command at a time, from the project folder (bare `dk …`, no `cd`). Never print a secret value: use counts, hashes and variable names only.

Quadlet (Fedora CoreOS) recipe, used for Q1 to Q4 in `catalpa_bero` and `catalpa-site`:

1. A throwaway branch or worktree of a project that has a quadlet env. Point its `pyproject.toml` `[tool.uv.sources]` at the tooling worktree (`{ path = "…", editable = true }`, never committed) and check `python -c "import catalpa_tooling…; print(….__file__)"` shows that path.
2. Copy the `staging` env to a new one (`secrettest`): change `name`, use one `*.temp.build` origin, a new droplet name and hostname, `docker_host`, the origins in `env:`; remove `restore_from` and `auto_update`; remove the read credentials (`restic_read_*`, `pgbr_s3_read_*`), because `check` refuses them without `restore_from`. Add what the slice needs: compose secrets in an override compose file; `backups:`, a `spaces:` block, `restic_write_*` credentials and a **new, never-used** Spaces bucket for restic; `zbx_tlspsk` and `zbx_tlspskidentity` for the Zabbix agent.
3. `dk <env> render`, read the generated units (`Secret=` and `Environment=` lines, the manifest), `dk <env> check`.
4. `dk <env> host create --dry-run`, then `host create --empty` (without `--empty` a new volume first tries to restore from the env's backups). Then `secrets push`, `apply`, `diff`.
5. Verify on the host as `core` (system units, `sudo podman …`) or `deploy` (the account's units): `ls -ln /run/secrets` in the container, `podman exec <c> env | cut -d= -f1` for names, a rotation (`secrets push <name>`, then use the secret), a reboot, and the feature's own commands (`files init`/`backup`/`snapshots`/`restore` for restic).
6. Tear down: `host destroy --dry-run`, then `host destroy`; delete the bucket and its keys; discard the throwaway branch.

A compose (Ubuntu) host is the same idea with a `render: true` env, the `digitalocean:` block and `allow_destroy: true`; see [M7_COMPOSE_RENDER.md](M7_COMPOSE_RENDER.md) and [ZABBIX_PRIVILEGES.md](ZABBIX_PRIVILEGES.md).

## Gotchas found along the way

- `/proc/1/environ` inside a container is often unreadable for the `exec` user, and some images (Zabbix agent 2) start the process with a scrubbed environment, so an empty result proves nothing. Compare with `podman exec <c> env` (the configured environment, where a `type=env` secret does show) and, as root on the host, the process's environ with the values redacted.
- `host create` on a new data volume restores before it starts; `--empty` skips that for a first test.
- A deleted Spaces bucket name stays unavailable for a while: use a fresh name.
- dk rewrites `info.yaml` after `host create` and drops its comments.
- `restic_read_*` / `pgbr_s3_read_*` credentials without `restore_from` are refused by `check`.
- `direnv` may run `uv sync` and put the pinned release back over an editable install: pin `pyproject.toml` on the throwaway branch instead.
- A heredoc pasted into a terminal can break (zsh parse errors): have the agent write the file, or use a single-line `printf`.
- In zsh, `path` is tied to `PATH`: never use it as a loop variable. In zsh `$B:src` is a modifier, not `$B` followed by `:src`: write `${B}:src`.
- `pgbackrest info` exits 0 when it cannot reach the repository (bad key, 403) and reports the failure only inside its output (`--output=json`: a stanza with `status.code` 99 and no backups; text: `status: error (other)`). Never judge success by the exit code. `dk <env> db info` has the same exit-0 behaviour. Also, `podman exec db pgbackrest …` must run `--user postgres`: pgBackRest refuses to run as root.
- Unit tests that mock a command's output can't see this class of bug: a hand-test on a host found it (Q5, #289). When a change depends on what an external command prints or returns, capture the real output once and put it in a test.

## Combined hand-test of slices 6, 7 and 8 (2026-12-07)

Bero at 8bf3e11d (draft bero PR #2058, which contains #2057 and #2055), tooling dev-2.0 at 2256125, real
Spaces, throwaway envs on a throwaway Bero branch (never merged); every droplet, bucket and key destroyed.
Full tables are the latest comment on bero #2058.

- **Compose upgrade (Ubuntu, `render: true`)**: a host built from the old Bero (d9700f79, conf volumes, stanza,
  full and incr backup, marker row) moved to 8bf3e11d by rebuilding `db` and running `up`. PG 18.7, no re-init,
  marker kept; `postgres_password` file accepted by the cluster initialised from the old env var; the S3 files
  serve `verify`, `backup incr` and `db restore --type=immediate`; `migrate` and `django` ran with the key as a
  file; a missing key file stops the app with `ImproperlyConfigured`.
- **Fedora CoreOS (fresh host, images from GHCR)**: all seven Django units and `db` render as `type=mount` with
  `*_FILE` variables; `initdb` with the password file, TCP login, stanza, backups, restore and `manage check`
  through the `django-task` one-shot all worked.
- **On both hosts**: the password, the S3 key and secret and the Django key were in 0 process environments (read
  from the host's `/proc/<pid>/environ`, with a positive control).
- **Found, not a slice bug**: a fresh checkout needs `git submodule update --init --recursive` inside `bero/`
  (nested `dbsamizdat` and `rqutils`), or the Django image build fails in `compilemessages`.
- **Not tested**: sessions surviving an upgrade; key rotation for `postgres_password` and the Django key; the
  upgrade of an existing Fedora CoreOS host; the Bero project tests and `ci` under the fail-closed settings.

## Final hand-test of slices 6 to 9 (2026-12-07)

Bero at 2e9f914d (draft bero PR #2061, which contains #2058, #2057 and #2055), tooling at the head of draft #309
(`x-dk-optional: true`, dk 2.0.0b7.dev129), real Spaces (one bucket and key, own repo path and stanza per host),
throwaway envs on a throwaway Bero branch (never merged). Droplets, bucket and key are destroyed by the maintainer.

- **Compose upgrade (Ubuntu, `render: true`), slice 8 to slice 9**: a host built at 18d29d26 with only the required
  secrets (no SMTP, Google, VAPID, no role passwords), a full backup, a marker row and a token signed with
  `django.core.signing`, moved to 2e9f914d by rendering, rebuilding `db` and `django` and running `dk <env>`.
  dk did not refuse (the marker); `migrate` exited 0; the token still verified (the Django key carried over);
  `django` had only `django_secret_key` in `/run/secrets` and `db` only `postgres_password` and the two S3 files,
  the optional `*_FILE` variables pointing at absent files; the S3 files served `backup incr` on the chain.
- **Adding the role passwords later (init only, as decided)**: with `django_db_password` and
  `metabase_db_password` added to the credentials, the files are mounted but the existing roles still have no
  password until the hand `ALTER ROLE` from `docs/SECRETS_AS_FILES.md`; afterwards both have a SCRAM verifier.
- **Fedora CoreOS (fresh host, images from GHCR)**: the render has the two role-password mounts, the Django key,
  `postgres_password` and the S3 files (0400), and nothing for `smtp_pass`, `google_client_secret` or
  `vapid_private_key`. A fresh init gave both roles a password. With a loopback SCRAM rule put at the top of
  `pg_hba.conf` (restored afterwards) the right password from the file logs in and a wrong one is refused, for
  both roles. `migrate` ran from the unit, the stanza and a full backup worked.
- **Host-side environment check** (every process, names only, with a positive control): on the compose host 0 in
  `django` and `db` (control 12 and 2). On Fedora CoreOS 62 processes, control 21: the only hit is Metabase's JVM,
  `MB_DB_PASS` (32 characters), with `MB_EMAIL_SMTP_PASSWORD` empty. That is the accepted limit; see the Metabase
  section of `docs/SECRETS_AS_FILES.md` in Bero. A check that only looks at the account's own processes misses it:
  rootless Podman can run container users under sub-UIDs, so scan every process on the host.
- **Found, not a slice bug (compose, fresh host)**: `db` restart-loops until a stanza exists, so the order is
  `stanza-create` first, then `migrate`. A `migrate` cut off by that restart cannot be resumed: the rerun fails
  with `relation "auth_user" does not exist`, because `bero_user` is half applied and `account.0001` then resolves
  its user table through the original chain. A fresh `migrate` from empty works (run natively as well); the fix on
  a throwaway host is to drop and recreate `bero_db` and run `migrate` again.
- **Found (compose)**: changing a secret's source from empty to a value does not recreate the container, since
  the service's config is unchanged; the new files appear only after `up --force-recreate`.
- **Not tested**: a restore on Fedora CoreOS at this head; the upgrade of an existing Fedora CoreOS host; sessions
  surviving an upgrade on Fedora CoreOS; rotation of `postgres_password` and the Django key; real SMTP, OAuth and
  VAPID; Metabase over a path that checks the password (the bridge is trusted); the Bero project tests and `ci`
  under the fail-closed settings. (The password-checking path and `ci` are covered for compose by the next
  section.)

## Local hand-test of Bero's slice 10 (2026-12-08)

Bero PR #2062 (SCRAM on the Docker network; see row 11 above), tested on the maintainer's machine, no droplets, no
tooling change. An independent review of d910d711 first (all local image tests, unit tests and `tests ci` on a
fresh volume passed) found things fixed before this run or in the same PR: a failed `ALTER ROLE` logged the
plaintext value (fixed with `log_min_error_statement = panic`, tested); the `zabbix` role kept the default
password; the upgrade docs said the new secret files "hold the same values as before" and had the order wrong; a
password file with CRLF or a BOM gave Postgres and Django different passwords (now refused by `01-init.sh`).

- **How**: a copy of the maintainer's existing dev `postgres_data` volume (roles created before the change, so
  `bero` without a password and `metabase` with an old one, no `zabbix` role) under its own compose project,
  `db` rebuilt from the PR, Django from an older image tag with the PR's source bind-mounted.
- **Upgrade case**: over the Docker network `bero` was refused (`password authentication failed`). After the
  `ALTER ROLE` block from the PR it logged in; a wrong password and no password were refused; loopback inside `db`
  still trusted. `migrate` then ran (nothing to apply) and Metabase started with `MB_DB_PASS_FILE`, with no
  authentication failure against its own database.
- **Found: Metabase's stored warehouse connection goes stale.** `metabase_db.metabase_database` holds the login of
  the warehouse connection (database `bero_db`, user `metabase`, plain JSON in `details`) with its own copy of the
  password. After the `ALTER ROLE`, Metabase's health check reported `password-incorrect` and the scheduled sync
  `Cannot sync Database bero_db`. `fix_datasource_host` (which runs only after a database restore, via the
  `ops.post_db_restore` and `ops.post_metabase_db_restore` lists, in dev, full and staging) rewrites host and port
  only, so an in-place upgrade never fixed it. The PR now has `mb-set-warehouse-password` (once per env after the
  `ALTER ROLE` blocks, then restart Metabase; `--dry-run` shows the target without a value), and both restore
  follow-ups call it. Tested here: with the stored password set to a throwaway value, the command set it from the
  secret file and after a Metabase restart the health check succeeded.
- **Not tested**: the `zabbix_password` secret on a real cluster (the clone has no `zabbix` role; only its mount in
  `db` was seen) and a real Zabbix agent connecting as `zabbix`; Fedora CoreOS and Podman, and dk's render of the
  new required secrets; a real production-like upgrade including downtime and ordering; the wider Bero Django
  suite; the PR's compose and Fedora CoreOS upgrade plan (written, not run). The Django image used for `migrate`
  was an older tag, so that run proves the password path, not slice 10's Django code.
