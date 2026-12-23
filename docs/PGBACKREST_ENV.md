# pgBackRest settings as environment variables on compose

Status (2.0.0): built. dk's side is slice 1 of #149 (the `PGBACKREST_*` variables and the opt-in) and slice 2a
(one-offs through the helper, "What changes in dk"); the image side (the entrypoint step and the helper) is
Bero's slice 6, merged and running on catalpa_bero's prod. Slice 2b (deleting the conf volumes) is deferred to 2.x.
The rest of this page is the design, kept with what the tests found. Spike run 2026-12-02 on a local compose stack ("What I tested"
below); one design correction came out of it (`PGBACKREST_PG1_PATH`). Follows from the M7 rendered-compose-host work (the design is
[M7_COMPOSE_RENDER.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M7_COMPOSE_RENDER.md); its slice 4b found that `db init`
has nothing to render) and from the question of how well a rendered compose
env serves a partner who keeps some, all or none of our tooling.

## Problem

On a compose env, pgBackRest's configuration is **written by dk, into Docker volumes, on every
`up`**. `compose.yaml` mounts two named volumes into the `db` service (`postgres_conf` at
`/etc/postgresql/conf.d`, `pgbackrest_conf` at `/etc/pgbackrest/conf.d`), and
`materialize_configs` (run by every `dk <env>` that does an `up`) fills them from the
credentials with a one-off container:

- `pgbackrest_conf/50-managed.conf`: repository settings (bucket, path, **S3 key and secret**),
  the stanza and its `pg1-path`, tuning.
- `postgres_conf/30-pgbackrest-archive.conf`: `wal_level`, `archive_mode`,
  `archive_command = 'pgbackrest --stanza=<name> archive-push %p'`.

So plain `docker compose up` starts a database with **no archiving and no repository**, and the
rendered backup units (M7, catalpa-workspace-tooling#260) have nothing to run against. A partner who keeps the units
but not dk gets a half-working backup. The restic side has no such problem: its settings are
in the unit's env files.

A rendered quadlet host doesn't use volumes for this. It passes every `pgbr_s3_write_*`
credential to `db` as the matching `PGBACKREST_*` variable (a Podman secret) and keeps only tuning
in two files (`fcos/backups.py`). That path has run backups, a restore and a cutover rehearsal. A project that
declares the S3 key and secret as compose `secrets:` (the slice 1 opt-in below) gets those two as mounted files
instead (#149 Q5; [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#q5-status-built-partly-hand-tested)); every other
`pgbr_s3_write_*` stays a `type=env` secret.

## Why files were needed on compose (and why they may not be now)

PostgreSQL reads `archive_mode` and `archive_command` from its configuration, not from the
environment, and the pgBackRest repository settings are secret. The compose tooling put both in
files. Two facts remove the need for values in files:

1. **`archive_command` inherits the server's environment.** `postgres` runs it as a child, so
   `pgbackrest` sees the container's `PGBACKREST_*` variables. The Postgres file then holds no
   value at all: it is the same three lines on every env.
2. **The stanza is an option like any other.** pgBackRest takes any option as
   `PGBACKREST_<OPTION>` (`fcos/backups.py` maps `STANZA` to `stanza` this way). With
   `PGBACKREST_STANZA` set, `archive_command` is `pgbackrest archive-push %p`, with no
   `--stanza=` to template. `pg1-path`, which is a stanza option, is `PGBACKREST_PG1_PATH`,
   which the quadlet render already sets.

The quadlet render depends on both facts and has been exercised (async archiving is on by default
there). The compose spike below ran them too.

## Design

**Where settings come from.** (This follows catalpa-workspace-tooling#149: secrets as files, not
environment variables.) Non-secret settings are `PGBACKREST_*` variables on the `db` service,
pgBackRest's own documented names, so a partner needs nothing from us to know them. The two
secret options (`PGBACKREST_REPO1_S3_KEY` and `_KEY_SECRET`) are **not** variables: they are
Compose secrets (see [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md)), so they never reach
`Config.Env`, `docker inspect` or any process environment: the entrypoint writes them to a config
file pgBackRest reads, and nothing exports them.

**Project `compose.yaml`.** The `db` service lists the non-secret variables as pass-through entries
and mounts the two secrets:

```yaml
environment:
  - PGBACKREST_STANZA
  - PGBACKREST_REPO1_S3_BUCKET
  - PGBACKREST_REPO1_S3_REGION
  - PGBACKREST_REPO1_S3_ENDPOINT
  - PGBACKREST_REPO1_PATH
  # tuning: PGBACKREST_PROCESS_MAX, _ARCHIVE_ASYNC, _REPO1_BUNDLE, _REPO1_BLOCK,
  # _REPO1_RETENTION_FULL(_TYPE), _COMPRESS_LEVEL, _START_FAST, _REPO1_STORAGE_CA_FILE
secrets: [pgbackrest_s3_key, pgbackrest_s3_key_secret]
```

A name with no value forwards the variable from the environment compose runs in (a shell, a
`.env`, or what dk supplies), and leaves it **unset** in the container when it isn't defined
(tested with Compose 5.6.0: the name is listed bare in `Config.Env` and absent from the process
environment). So one compose file serves an env with backups and one without, with no overlay and no
`${VAR:-}`, which would set an empty value (and pgBackRest rejects an empty option: tested). A plain `docker compose up` with none of them runs a database that doesn't archive, as now.

**Project `db` image (entrypoint).** The entrypoint (already project-owned, in
`bero/docker/postgres/`), when `PGBACKREST_STANZA` is set:

1. writes `wal_level = replica`, `archive_mode = on`, `archive_command = 'pgbackrest archive-push %p'`
   into `/etc/postgresql/conf.d` inside the container;
2. writes `/etc/pgbackrest/conf.d/10-secret.conf` (mode 0600, owner postgres) with
   `repo1-s3-key` and `repo1-s3-key-secret`, read from `/run/secrets/`, by calling the helper
   `pgbackrest-secret-conf --optional` (see "One-off containers" below: dk's one-offs need the same step);
3. ~~exports `PGBACKREST_PG1_PATH` from `PGDATA`~~ (**changed after the spike**: a variable an entrypoint
   exports is invisible to `docker exec`, so `pgbackrest stanza-create`, `backup` and `info` run by
   exec failed with `requires option: pg1-path`. Put `PGBACKREST_PG1_PATH` in the `db` service's
   `environment:` with the image's `PGDATA`, or write `pg1-path` into the conf file.)

The secrets are written to a **config file**, not exported as variables, on purpose: the backup units
and the Zabbix item run `docker exec db pgbackrest …`, and `docker exec` starts from the container's
configured environment, not from variables an entrypoint exported afterwards. A file under
`conf.d` is read by every `pgbackrest` process **of that container**, however it is started
(`archive_command`, `exec`). A one-off container is a *new* container: its writable layer has no
such file, so it must write it first (the helper below). The file lives in the container's writable
layer, not in a volume, and is rewritten on each start. (An earlier version of this paragraph said a
one-off reads it too; that holds only if the one-off runs the entrypoint or the helper.) The two named volumes go away. The image's own
`/etc/pgbackrest/pgbackrest.conf` keeps the paths it already sets (lock, log, spool, CA bundle).

**dk (all-tooling path).** dk maps `info.yaml` tuning and the non-secret credentials to the same
variables in the process environment it gives compose, and the two secret credentials to the secrets'
source variables (the `PGBR_OPTION` table used by the quadlet render). **Built in slice 1 of #149
(`pgbackrest_env.py`), additive:** a project opts in by declaring compose `secrets:` sourced from
`PGBR_S3_WRITE_KEY` and `PGBR_S3_WRITE_SECRET` (the credentials' own names, so dk maps nothing for
them: it only defines them, empty when the env has no write credentials, so `up` doesn't refuse). Then
dk adds the non-secret `PGBACKREST_*` values, omitting any setting with no value, and
`PGBACKREST_PG1_PATH` stays the project's own `environment:` entry. A project without those secrets
is unchanged, and `up` still materializes the conf volumes until slice 2 removes them: after that
`up` no longer materializes anything. `backups: [db]` still decides what an env does; the credentials still have
to match it.

**Read mode (`restore_from`).** `db` never gets the read keys. For an opted-in project (compose declares the
two WRITE secrets) the restore's one-off gets the READ settings as `PGBACKREST_*` variables, as the quadlet
render's `restore_spec` already does, **instead of a conf volume** and without the helper: dk runs
`docker compose run -T --rm --no-deps -u postgres -e <NAME> … --entrypoint pgbackrest db --stanza=… restore --delta …`
(`oneoff.uses_read_variables`; names from `PGBR_OPTION` / `pgbackrest_env_var`, plus `PGBACKREST_PG1_PATH` from
`ops.pgbackrest.pg1_path`). The values are in the process environment dk gives compose and are passed only as
bare `-e NAME`, never `NAME=value`, so no secret is in argv, a log or the dry run (which prints names only).
**Honest exposure:** the READ key and secret sit in that one-off container's environment while it runs, so
`docker inspect` shows them until the container is removed at exit. They are a read-only credential, the
container is transient, and this is the same accepted exposure as the quadlet `restore_spec`; the long-lived
`db` container still has no read keys. The conf volume is neither materialized, synced nor described for an
opted-in project in read mode (status lines say so). Before slice 2a's read-mode fix such a restore ran
pgBackRest with no configuration at all (found by the maintainer's hand-test; it predates #291).

**Recovery (a second gap found by the hand-test): the WAL is replayed in a second one-off, as on quadlet.** After
`pgbackrest restore`, PostgreSQL recovers by running the `restore_command` pgBackRest wrote (`archive-get`), which needs
the repository, and `db` has no read settings. So dk runs a **second** one-off of the same kind (`docker compose run -T
--rm --no-deps -u postgres -e <NAME>… --entrypoint sh db -c <script>`, bare `-e NAME`) whose script
(`oneoff.replay_wal_script`, **shared with the quadlet restore**, `fcos/backend.py` `_db_restore_line`) starts a temporary
PostgreSQL on the restored PGDATA (no listener, `archive_mode=off`), waits until recovery is over, stops it with `pg_ctl
-m fast`, and exits non-zero (a server that died during recovery fails it at once; otherwise it gives up after an hour).
Then `db` is recreated **once, normally**, with no read settings and no read secrets, on an already recovered cluster.
`db` never holds the read key, as a variable or a file: it exists only inside the two transient one-offs (read-only
credential, containers removed at exit; `docker inspect` of a running one-off shows it, as for quadlet's `restore_spec`).
A restore's `--type=` without a `--target-action` gets `--target-action=promote` (as on quadlet); `--target-action=pause`,
`--target-action=shutdown` and `--type=none` are refused before `db` is stopped, because they leave no writable cluster to
hand over. A later start of `db` has no read credentials, so it cannot `archive-get`; that is intended (`restore_command`
stays in `postgresql.auto.conf`, unused outside recovery; the signal file is gone after promotion, as on quadlet). The
project's compose still enables archiving, so `archive_command` fails and logs, as for any env without backups. If the
replay fails, `db` is **not** started: the data volume is restored but not recovered, no credential was left anywhere, and
dk says to fix the cause and run `dk <env> db restore` again; Ctrl-C removes the leftover one-off like the restore does.
Limits shared with quadlet: the temporary server uses PostgreSQL's defaults plus the restored `postgresql.conf`/auto.conf
(not `db`'s `command:` flags), so a source with a larger `max_connections` than the default cannot be replayed this way.
An earlier version of this section recreated `db` twice, with the read key as a mounted file in between; it was replaced
by this, which keeps the key out of `db` altogether.

### One-off containers: the `pgbackrest-secret-conf` helper (contract v1)

Status: **adopted by the maintainer (2026-12-03)** as the way dk's one-offs get the S3 credentials, over the
alternative of a dk wrapper (below). **dk's side is built (slice 2a of #149, see "What changes in dk")**; the
reference script is tested (below) but is **not in any image yet**: putting it in the Bero `db` image is part of
Bero slice 6, which is not built, and who writes it there is still to be settled. Until an image has it, an
opted-in project's one-offs stop with a message that names this section.

**Why.** Everything dk starts with `docker run` / `podman run` / `compose run --entrypoint …` is a new
container with no conf file, and `--entrypoint` skips the image's entrypoint, so the S3 key and secret that
are mounted as files under `/run/secrets` are never turned into pgBackRest config. Today those one-offs
get their settings from the conf volume (`stanza-create --no-online`, the repository probe, the `verify`
preflight, `restore`); with the volume gone they need another source. The helper is that source, and
the entrypoint's step 2 is the same code, so there is one place that knows the file format.

**Where.** `/usr/local/bin/pgbackrest-secret-conf` in the `db` image. Reference implementation (POSIX
`sh`, 67 lines, no dependency but `gosu`, which the official `postgres` image ships):
[`images/db/pgbackrest-secret-conf`](../images/db/pgbackrest-secret-conf) (it moved there from `docs/` with PR 2 of #391; see [DB_IMAGE_CONTRACT.md](DB_IMAGE_CONTRACT.md)).

The full list of what dk assumes of the image is in [DB_IMAGE_CONTRACT.md](DB_IMAGE_CONTRACT.md).

```
pgbackrest-secret-conf [--key-file PATH] [--secret-file PATH] [--user NAME] [--optional] [--] [CMD [ARG…]]
pgbackrest-secret-conf --version          # prints the contract version: 1
```

| Part | Contract |
|---|---|
| Inputs | the two secret files, default `/run/secrets/pgbackrest_s3_key` and `/run/secrets/pgbackrest_s3_key_secret` (the names in the compose example above); `--key-file` / `--secret-file` override them, so dk can pass the targets from the project's resolved compose when it uses other names |
| Output | `/etc/pgbackrest/conf.d/10-secret.conf` (`$PGBR_CONF_DIR` overrides the directory, for tests): `[global]`, `repo1-s3-key=…`, `repo1-s3-key-secret=…`; mode 0600, owned by `--user` when given; written to a temporary file and renamed, so a reader never sees a half-written file; rewritten on every call (a rotated secret takes effect on the next call) |
| Privilege | **run as root** (the default for a one-off with no `--user`): the secret files may be root-only `0400` (the quadlet default of Q5), which `postgres` cannot read. With `--user NAME` the file is chowned to that user and `CMD` is run as that user through `gosu`, which is what pgBackRest needs (it refuses to run as root) |
| `CMD` | exec'd after the file is written; its exit status is the helper's. No secret is in its arguments or environment: the values are only in the file. With no `CMD` the helper just writes the file |
| `--optional` | when **neither** secret file exists, write nothing and carry on (an env without backups, which is what the entrypoint needs); when only one exists it is still an error |
| Exit codes | `0` ok; `64` usage; `65` a secret file missing, empty, holding no value once trimmed (only a newline or spaces: a file with bytes but no value would give pgBackRest an empty option, which it rejects on every archive-push), unreadable by the caller, or a value containing a line break; `66` the conf file cannot be written. A message names the file, never a value |

**Who calls it.**

1. The image entrypoint, where its step 2 is, when `PGBACKREST_STANZA` is set:
   `pgbackrest-secret-conf --optional --user postgres`.
2. dk's compose one-offs, with the same secrets and `PGBACKREST_*` environment as the `db` service:
   `docker run --rm --entrypoint /usr/local/bin/pgbackrest-secret-conf … IMAGE --user postgres -- pgbackrest --stanza=… stanza-create`,
   and `docker compose run --rm --no-deps --entrypoint /usr/local/bin/pgbackrest-secret-conf db --user postgres -- pgbackrest restore …`.
3. The quadlet one-offs that Q5 used to refuse (`db restore`, `restore`, `host create`'s restore check) with
   `podman run --entrypoint …` the same way, with the `Secret=…,type=mount` lines of the `db` unit.

dk detects the helper with `--version` and, if the image has none, stops with a message that names this
page. dk uses it only for a project that opted in (its compose declares the two secrets); other projects
keep the conf-volume path until slice 2b removes it.

**Tested** (first on 2026-12-03 with `postgres:18`, `dash`, `gosu` and pgBackRest 2.60.1 from the PGDG packages; since then it runs inside the image built from `images/db`, from `images/db/tests/test-image.sh`, which asserts 32 cases):
[`images/db/tests/helper-test.sh`](../images/db/tests/helper-test.sh) runs in the real image (5 of its cases were added after an independent review of the Bero image found that a secret file holding only a newline passed the non-empty test and wrote an empty option):
the file's mode, owner and exact contents for keys containing `+ / = #` and a secret with no trailing
newline; the exec'd command runs as the requested user and inherits no secret in its environment or
arguments; a second call replaces the value; a missing, empty, newline-only, spaces-only, unreadable or multi-line secret fails with the
right exit code, writes nothing and prints no value; `--optional` with none and with only one file;
custom paths; the command's exit status passes through.
[`images/db/tests/helper-with-pgbackrest.sh`](../images/db/tests/helper-with-pgbackrest.sh) shows
pgBackRest itself accepts the file: without it `pgbackrest info` stops with `requires option:
repo1-s3-key`; with the helper's file it gets past that to a connection error, and `pgbackrest help`
shows the option as `<redacted>`. Run them with
`bash images/db/tests/test-image.sh`, which builds the db image and runs the helper suite in it (see [images/db/README.md](../images/db/README.md)).
[`images/db/tests/dk-one-offs.sh`](../images/db/tests/dk-one-offs.sh) (slice 2a, not run in
CI) builds the db image (`images/db`; it was a stub image from `Dockerfile.stub`) and runs dk's own one-off builder against a throwaway compose project that
mounts the secrets at a non-default target: the one-off runs as `postgres`, the conf is `600 postgres`, no
secret-looking variable is in its environment, and `pgbackrest info` gets past `requires option: repo1-s3-key`
to a connection error (that run's `info` JSON is the fixture of the unit tests).

**Hand-tested end to end with real S3 (2026-12-03, b27cd42, the local-e2e stub image and its entrypoint):** `stanza-create`, `info`, `verify`, a full backup and a real
`db restore` through the helper with no conf volume (compose, write mode), and a read-mode restore (variables, then the WAL replay one-off, then one normal
recreate of `db`: it ends with no secret files, no conf and no `PGBACKREST_REPO1_S3*` variables). The CLI's missing-helper and could-not-check messages were seen
for real.

**Not tested:** the helper inside the real Bero `db` image or under its entrypoint (slice 6; the stub entrypoint stands in); Podman (`--entrypoint` and `Secret=` lines work the
same way, but it was not run); a value with leading or trailing spaces (`$(cat …)` keeps leading
spaces and drops trailing line breaks, and pgBackRest's ini parser may trim: S3 keys are alphanumeric
or base64, which is what was tested); an image without `gosu`.

**Alternative, not chosen.** dk could wrap each one-off in `sh -c 'export PGBACKREST_REPO1_S3_KEY=$(cat …) …'`.
That needs nothing from the image, but the key is then in that container's process environment for as
long as the one-off runs, the thing #149 removes. For a short, operator-run restore the exposure is small,
but it is a second mechanism to keep in step with the first.

**Partner, none of our tooling.** Set the variables you want in `.env`; leave them out for no
backups. **Partner, backups only.** The same, plus the rendered units and scripts (which
need only the env files, as in the M7 backup render). **All.** As today, through dk.

## What changes in dk

**Slice 2a (built, #149; dk side only).** For a project that opted in, dk's one-offs call the helper and
mount no conf volume; a project that did not opt in is byte-for-byte as before (`pgbackrest_oneoff.py` is the
one place that knows the helper's name and flags).

| Command | Opted in |
|---|---|
| marker | `apply_pgbackrest_env` sets `DK_PGBACKREST_SECRETS_AS_FILES=1` in dk's process environment (never a container's: compose passes only listed variables), plus `DK_PGBACKREST_KEY_FILE` / `_SECRET_FILE` when the `db` service mounts a secret somewhere other than `/run/secrets/pgbackrest_s3_key[_secret]`; dk reads the targets from the compose config it already resolves |
| compose: `stanza-create` (`db init`, `db configure stanza-create`) | `docker compose run --rm --no-deps -T --user root --entrypoint /usr/local/bin/pgbackrest-secret-conf db [--key-file …] [--secret-file …] --user postgres -- pgbackrest --stanza=… --no-online stanza-create` |
| compose: the repository probe before it | the same, `pgbackrest --stanza=… --output=json info` (plus the plain-text retry) |
| compose: `db configure verify` preflight | the same, `pgbackrest version`: the helper exits 65 when a secret file is missing, empty or unreadable, so this also proves the mounts |
| compose: `db restore` | the same, `pgbackrest … restore --delta …` as separate arguments (no `sh -c`) |
| compose, **read mode** (`restore_from`, opted in): `db restore` | `docker compose run -T --rm --no-deps -u postgres -e PGBACKREST_REPO1_S3_KEY … --entrypoint pgbackrest db --stanza=… restore --delta …`: the READ settings and `PGBACKREST_PG1_PATH` as variables (bare `-e NAME`, values only in dk's process env), no helper, no conf volume; then a second one-off with the same variables replays the WAL (`--entrypoint sh`, the script quadlet uses), then `db` is recreated once with no read settings. Mode `none` and a conflict keep their refusals |
| compose: `materialize_configs`, `ensure_pgbackrest_conf_before_restore`, `describe_pgbackrest_conf_status` (`up`, `db configure`, `db restore`, smoke, worktrees) | do nothing and print that the volume config is not used |
| quadlet: `db restore`, `restore`'s database part, `restorable()`'s db probe (`host create`'s restore check) | `podman run --rm <the db unit's options> --user root --entrypoint /usr/local/bin/pgbackrest-secret-conf IMAGE [flags] --user postgres -- pgbackrest …`; the flags come from the unit's `Secret=pgbr_s3_write_key|secret,type=mount,target=…` lines. `restorable()` still fails loudly on an error status in the JSON |
| detection, both runtimes | `<runtime> run --rm --entrypoint /usr/local/bin/pgbackrest-secret-conf IMAGE --version` must print `1`; otherwise dk stops, before it stops the app or db, with a message that names this section and Bero slice 6 (a `docker run`/`podman run`/ssh failure is reported as that, not as a missing helper) |

Why `docker compose run` and not `docker run`: the one-off must be the `db` service's own container (its
secrets, its `PGBACKREST_*` variables, its PGDATA volume, the dc-backup TLS override), which `compose run`
gives without dk re-deriving any of it. `--user root` because the service may set a user that cannot read a
root-only secret file; the helper drops to `postgres`. **The helper is used in write mode only** (`oneoff.uses_helper`: opted in AND `PGBR_S3_WRITE_*`). In read mode
(`restore_from`, `PGBR_S3_READ_*`) an opted-in compose project passes the READ settings as variables instead
(see "Read mode" above); mode `none` and a WRITE/READ conflict keep their refusals; a project that has not
opted in keeps the conf-volume path unchanged. Quadlet read mode already used the read keys as variables. The helper check runs `compose run … --entrypoint …/pgbackrest-secret-conf <db service> --version`
in the very container the one-off uses (`docker compose run` exits 1, not 127, for a missing entrypoint; dk
reads the runtime's `exec: "<helper>": … no such file` message for that, and treats any other failure as "could not
check", never as "no helper"). For an opted-in project `materialize_configs` no longer rewrites
`postgres_conf/30-…archive.conf`, so `archive_command` depends on the image's entrypoint (Bero slice 6). The dc-backup
TLS override (`extra_hosts`, the CA mount) is part of every helper one-off including `db restore`, which the
conf-volume restore never had; `--dry-run` writes nothing and says so; the conf-volume code (group A) stays for projects that did not opt in (slice 2b, deferred to 2.x);
the empty conf volumes that `ensure_external_stack_volumes` still creates for compose are left (a project that
opted in may keep or drop them in its compose file). Hand-tested on compose with real S3 and the stub image (2026-12-03); untested: the real Bero image, Podman and quadlet one-offs, a droplet, and a read-mode source with non-default `max_connections` (the replay's temporary PostgreSQL runs on defaults plus the restored config, as on quadlet: check Bero's db settings before relying on read-mode restores). See `docs/M8_SECRETS_AS_FILES.md`, "Slice 2a hand-test plan".

The conf-volume machinery below is what slice 2b will remove: `materialize_configs`, `volume_names`,
`render_pgbackrest_ini`, `ensure_pgbackrest_conf_before_restore`,
`pgbackrest_managed_conf_materialized`, `read_managed_pgbackrest_repo_settings`,
`describe_pgbackrest_conf_status`, the conf volumes in `ensure_volumes` / `wipe` / worktree seeding,
and `db configure verify`, which reads the managed file today and would read the container's
environment. By a rough count, 34 source and 51 test references to `pgbackrest_conf` alone;
I haven't scoped it past that.

## What dk checks for an opted-in project

Two misconfigurations leave a database that looks healthy and backups that are broken. Both were found
by the independent review of the Bero base's slice-6 draft (bero #2055). dk catches them before the image
can; a project that did not opt in (no `PGBR_S3_WRITE_KEY` / `_SECRET` compose secrets) is not affected by
either.

**1. `db` still mounts the old conf volume (an error).** The Bero overlay drops the two conf volumes with
`volumes: !override`. That only works when the overlay is listed *after* the base compose and the Compose
knows `!override` (about 2.24 and newer). Otherwise the old volumes stay mounted: the old `50-managed.conf`
holds `repo1-s3-key=…` and the entrypoint's `10-secret.conf` sets it too, so pgBackRest fails with
`ERROR: [031]: option 'repo1-s3-key' cannot be set multiple times`. `archive-push`, `backup` and `restore`
all fail while the container is healthy and WAL piles up. dk reads the `docker compose config
--no-interpolate --format json` it already runs for the opt-in and looks at the `db` service's `volumes`
(the configured service name: `stack.services.db`, else `db`). It refuses when a mount's target is
`/etc/pgbackrest/conf.d`, or its source is one of the conf volumes (compose keys `postgres_conf` /
`pgbackrest_conf`, the volume's `name:`, or the project's docker names). The message names the mount and the
likely causes. A mount at `/etc/postgresql/conf.d` that is not one of those volumes is only a warning (a
project may keep its own Postgres settings there; the archive drop-in the old mechanism put there is what
goes away).

With Compose 5.6.0, an overlay is applied when both files are under **one** `path:` list, base first; with
two separate `include:` entries the overlay is not merged at all, in either order (the old mounts stay):

```yaml
include:
  - path:
      - compose.base.yaml      # the base first
      - compose.overlay.yaml   # then the overlay with `volumes: !override`
```

**2. An incomplete write configuration (an error).** If any `PGBR_S3_WRITE_*` value is set but a required
one is missing (stanza and bucket without key and secret, say), the two secret sources are empty, so no
secret file is mounted. Before, dk printed `pgBackRest: missing required env for write mode: …` and still
exported `PGBACKREST_STANZA`, the bucket and the rest, which makes the Bero entrypoint switch WAL archiving
on with credentials that do not exist: `pg_wal` grows until the disk is full. The old conf-volume path
refused in the same situation (`materialize_configs`). Now dk exports **no** `PGBACKREST_*` variable for an
incomplete write configuration, and refuses the commands that start or change the stack or touch backups,
before they do anything.

| | |
|---|---|
| refuse (exit 1) | `dk <env>` / `up` (both checks, before volumes, builds and `up`), `db init`, `db configure …`, `db backup`, `db install-systemd`, `db restore`, `restore`, `smoke` (both checks), `dk <env> apply` on a `render: true` host (both checks, before it touches the host). `db backup`, `db init` and `db configure stanza-create` first run the Spaces credentials step, which may complete the configuration, and the refusal comes after it |
| report | `dk <env> check` on a `render: true` host: both checks (errors fail it, a warning does not) |
| keep working | `ps`, `logs`, `exec`, `manage`, `render`, `diff`. `db info`, `db check` and `db version` run pgBackRest in `db` and share its stanza check, which now also reports the incomplete write configuration |
| unchanged | a project that did not opt in; read mode (`restore_from`, `PGBR_S3_READ_*`); mode `none` (no `PGBR_S3_WRITE_*` value at all, or all empty); a complete write configuration |

`apply_pgbackrest_env` runs for every command, so it does not raise: it prints the message and leaves the
variables out; the refusals above come from the marker `DK_PGBACKREST_SECRETS_AS_FILES` plus the same
`problems()` check. The mount check costs one extra `docker compose config` for an opted-in project and
nothing for any other.

**Tested:** the checks against real `docker compose config` output of a throwaway project in both include
orders (fixtures in `tests/fixtures/pgbackrest_optin_guards/`, captured with Compose 5.6.0), the refusals
and the commands that must not refuse. **Not tested:** a real host, the Bero image and its overlay, a Compose
older than 5.6.0 (`!override` support and the JSON shape of `volumes` there are assumed, not seen), `check` and
`apply` on a real rendered host (the handler is tested with the host step stubbed).

## Migration

pgBackRest documents precedence as command line, then environment, then config file (tested on
2.59.3: with `repo1-retention-full=2` in `conf.d` and the variable set to 5, `help` reports 5). So an existing host is safe to move in either order: with the new
variables set, the old `50-managed.conf` in the volume is overridden, and the stale file can be
removed later. The Postgres side needs more care: the old `30-pgbackrest-archive.conf` sets
`archive_command` with `--stanza=`, and the entrypoint's file would set it too. Drop the volume mount
in the same release that adds the entrypoint change, so only one of them is in `conf.d`.
Removing the volumes from `compose.yaml` leaves them behind on existing hosts; `dk` would clean
them up (or ignore them) once nothing mounts them.

## Trade-offs

- **A change to any variable recreates `db`.** Today a rotated S3 key or a changed tuning value
  takes effect without restarting Postgres, because pgBackRest rereads its files on each run (my understanding; to confirm for the async archive process). With variables,
  `compose up` recreates the container, which is a brief database restart. Rotating the key is
  rare and tuning rarer. dk can say so before it does.
- **Secrets stay out of `docker inspect`** (the design above). Settings that are not secret (bucket,
  region, endpoint, path, stanza, tuning) do show there, as plain `PGBACKREST_*` values. Had the
  secrets been variables too, the repository's write key (which can overwrite or delete backups) would
  show to anyone with docker access, which is a step back from the volume file; hence the file.
  Root on the host can still read the file and the process environment.
- **The project's image and compose change.** The entrypoint and the `db` service are in the Bero base
  (`bero/docker`) shared by projects; each one takes the change when it updates. A project
  with its own `db` image needs the same entrypoint logic.
- **One mechanism instead of two.** Compose and quadlet then configure pgBackRest the same way,
  and `fcos/backups.py` and the compose path can share their option table.

## Alternatives

- **Rendered host files, bind-mounted (the M7 rendered-host pattern).** Commit the non-secret tuning and the
  Postgres archive file as rendered files under `/etc/<project>/`, push a root-only secret conf file,
  and bind-mount them. A rotated key then needs no recreation. It puts absolute host paths in
  `compose.yaml` (the principle is that compose carries no deploy-target specifics) and a plain
  `docker compose up` on a laptop fails on the missing files unless the mounts live in an
  overlay. It also leaves a partner installing files by hand.
- **Leave it, and document that backups need dk.** Cheapest, and honest about today's coupling,
  but it fails the handover goal for the one backup the database needs.

## What I tested

2026-12-02, Docker 29.8.2 and Compose 5.6.0 on a Mac, a throwaway project, dummy values.
The `db` image was `swlt-postgres:v0.18` (PostgreSQL 18.6, pgBackRest **2.59.3**) with a wrapper
entrypoint as designed above. The repository was **posix on a tmpfs, encrypted** (`repo1-cipher-type`
as a variable, `repo1-cipher-pass` as the secret in the 0600 file), because MinIO's images could not be
pulled here. The mechanism is the same for the two S3 options; **S3 itself was not tested**.

| Check | Result |
|---|---|
| 1. Archiving with `PGBACKREST_*` only plus the entrypoint-written Postgres file, `archive-async=y` | works: `stanza-create`, a full backup (`info`: status ok, cipher aes-256-cbc) and `archive-push` from `archive_command = 'pgbackrest archive-push %p'` with no `--stanza=`. `pg_stat_archiver` counted the pre-stanza push as one failure, then archived |
| 2. `docker exec -u postgres db pgbackrest …` | sees the variables in `Config.Env` and the `conf.d` secret file. **Not** variables the entrypoint exported (see the design correction). The unit must exec as `postgres`; pgBackRest won't run as root |
| 2b. One-off container from the same image | only started (`pgbackrest version`); reading the repository from a one-off was **not** tested. It would need the secret mounted and a conf file written, or the option as a variable |
| 3. Pass-through name with no value | with `PGBACKREST_STANZA` undefined, the names are listed bare in `Config.Env`, the entrypoint writes no files, and `archive_mode` is off. A db with no backups starts normally |
| 4. Precedence, env vs `conf.d` file | the environment wins (file 2, variable 5: `help` reports 5) |
| 5. Downtime when a variable changes | `compose up -d` stopped and recreated the container and it accepted connections again within about 1 s (an empty, idle database; a real one adds its shutdown checkpoint and crash-free start-up). Not measured on a real database |
| 6. Secret in `/proc` and `docker inspect` | neither the cipher pass nor `POSTGRES_PASSWORD` in `Config.Env` or any process environment (scanned as `postgres`) |
| 6b. Without the file | `info` fails (`requires option: repo1-cipher-pass`), so a missing secret fails loudly |
| 7. Empty `PGBACKREST_*` value | rejected: `environment variable 'repo1-path' must have a value` (also for `repo1-retention-full`) when the command uses it. So never `${VAR:-}` |

Not tested: S3 and MinIO; the `archive-async` spool process across a key rotation (the container is
recreated by a changed secret, which restarts it, so the stale-key case shouldn't arise, but it is
untested); Podman; a real Bero `db` image and its `01-init.sh`. (Real S3, write and read mode on compose, was hand-tested on 2026-12-03: see "One-off containers".)

## Open questions

1. **Is the recreate-on-change cost acceptable** for a production database, with dk warning
   first? (With secrets as files, a rotated key also recreates `db`: the secret's content changes.)
2. **Where does the entrypoint change live?** In the Bero base only, with other projects taking it
   as they update, or does dk need to cope with a project that hasn't yet (both modes at once)?
3. **Drop the two conf volumes** from `compose.yaml` in the same change, or keep them, unused, for one
   release?
4. **Order against the rest of M7.** This is the larger piece of work; M7's remaining docs slice (`--adopt`)
   doesn't depend on it.
