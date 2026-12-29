# The db image contract

What `dk` assumes of a project's Postgres (`db`) image. Each project builds its own db image today
([#391](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/391)); this page is the written
contract every one of them has to meet, and the basis for moving the common parts into one image tooling
maintains. The detail of the pgBackRest helper is in [PGBACKREST_ENV.md](PGBACKREST_ENV.md).

Source: the image is built from [`images/db/`](../images/db/README.md) (plain flavour, PG17 and PG18). It is published as
`ghcr.io/catalpainternational/catalpa-postgres` (see [RELEASING.md](RELEASING.md#what-gets-pushed)); no project uses it yet.

Status: the table below describes what the code does on `main`. "Image defaults" describes what `images/db/` does
today (built, tested and published). "Supported majors" and "Base image" are decisions. In "Versioning and
labels", dk reads the `io.catalpa.db.contract` label and none of the others.

## What dk needs

| # | Assumption | Where it is in the code |
|---|---|---|
| 1 | `/usr/local/bin/pgbackrest-secret-conf` exists and `--version` prints `1` | `pgbackrest_oneoff.py` (`HELPER_PATH`, `HELPER_VERSION`, `version_argv`, `classify_version_check`); probes in `pgbackrest_volume_config.py` and `fcos/backend.py` |
| 2 | The helper takes `--key-file --secret-file --user --optional --`, exits 64/65/66 on its documented errors, writes `/etc/pgbackrest/conf.d/10-secret.conf` at 0600, and is run as root (it drops to `postgres` with `gosu`) | `docs/PGBACKREST_ENV.md` "contract v1"; reference copy in `images/db/pgbackrest-secret-conf` |
| 3 | Default secret paths are `/run/secrets/pgbackrest_s3_key` and `/run/secrets/pgbackrest_s3_key_secret`; dk passes other paths as flags | `pgbackrest_oneoff.py` (`DEFAULT_KEY_FILE`, `DEFAULT_SECRET_FILE`) |
| 4 | `/etc/pgbackrest/conf.d` exists; dk's drop-in lands there | `pgbackrest_volume_config.py`; `config.py` (`ops.pgbackrest.pgbackrest_conf`) |
| 5 | `/etc/postgresql/conf.d` exists **and the server loads it** (`include_dir`); dk's archive drop-in lands there | `pgbackrest_env.py`; `config.py` |
| 6 | `pgbackrest` and CA certificates are installed. pgBackRest refuses root, so one-offs run as `postgres` | `pgbackrest_db.py`, `pgbackrest_oneoff.py` |
| 7 | PGDATA matches `ops.pgbackrest.pg1_path`. The default is `/var/lib/postgresql/18/docker` (PG18 layout, volume at the parent `/var/lib/postgresql`). PG17 images keep `/var/lib/postgresql/data` with the volume mounted there, so a PG17 project sets `pg1_path` in `tooling.yaml` | `config.py` (`DEFAULT_PGBR_PG1_PATH`, `pg1_path`); `pgbackrest_volume_config.py` (`_PG18_PGDATA_RE`, `pgdata_volume_mount`) |
| 8 | A `postgres` user exists, files are chowned `postgres:postgres`, and `pg_ctl` is on `PATH` | `pgbackrest_db.py`; `fcos/backend.py`; `pgbackrest_volume_config.py` |
| 9 | dk reads the superuser password from the fixed path `/run/secrets/postgres_password` if it is readable and non-empty, else from the `POSTGRES_PASSWORD` environment variable; it fails only if both are empty (unless `POSTGRES_HOST_AUTH_METHOD=trust`). It does not read a `POSTGRES_PASSWORD_FILE` variable. The secrets-as-files route is the file path; a project that still passes only `POSTGRES_PASSWORD` in the environment (swlt today) keeps working | `db_password.py` (`PGPASSWORD_EXPORT`) |
| 10 | The image is the compose `db` service's image; dk finds it as `{registry}/{components.db}:{tag}` or from the resolved compose | `config.py` (`image_component`); `dk_stack.py`; `managed_deploy_env.py`; `pgbackrest_volume_config.py` (`set_db_image_from_compose`) |
| 11 | With `native.reset_db.postgis`, dk runs `CREATE EXTENSION postgis` as superuser and re-grants after a restore, so the PostGIS flavour must ship the extension | `config.py`; `pgbackrest_db.py`; `native_cli.py` |

Not part of the contract, and project-side: init scripts and `postgresql.conf` tuning (drop-ins in
`/etc/postgresql/conf.d`). `pg_hba.conf` is the image's: it ships `images/db/pg_hba.conf` (socket and loopback trust
for every user, SCRAM for everything else) and copies it over `$PGDATA/pg_hba.conf` at every start of an existing
cluster, so a project cannot customise it without changing the image. On the first start of a new cluster the
entrypoint passes `-c hba_file=/etc/postgresql/pg_hba.conf`, so the same rules apply from the start, whatever
`POSTGRES_HOST_AUTH_METHOD` says (published `1.0.0` uses the stock file until the second start).

## Supported majors

PG17 and PG18. An image carries exactly one major, named in its tag and in the label
`io.catalpa.db.pg-major` (see "Versioning and labels").
The two layouts differ (row 7), and a data volume cannot move between majors without a dump/restore or
`pg_upgrade`, so projects upgrade when they choose, not when tooling does. A new major is added by a new
image tag, not by changing an old one.

## Base image

- Use a base whose PID 1 does not keep the superuser password in its environment after init. The
  `postgres:18` digest `sha256:29ee7bb…` does; `postgres:18.7` does not. Pin by digest and test it
  (Bero's `tests/test-pgbackrest-secret-files.sh` case 9 does).
- Debian (uid 999, glibc) and Alpine (uid 70, musl) are not interchangeable for an existing data volume:
  ownership differs, and musl vs glibc differ in collation, so an Alpine volume has to be dumped and restored.
  Between Debian releases, glibc collation can differ too, so check indexes after a base change.

## Image defaults (decided 2026-12-21, built in `images/db/`)

Peter's decisions for the image tooling maintains. `images/db/` implements them.

- **User:** the default is root, with no `USER` line; the stock entrypoint drops to `postgres`. The image also
  starts and runs with `user: postgres` (the config directories are owned by `postgres`), but that user cannot run
  the pgBackRest helper (row 2 needs root): with `CATALPA_PGBACKREST_SECRET_FILES=1` and `PGBACKREST_STANZA` set
  the entrypoint refuses to start and says so. A project that keeps `user: postgres` cannot adopt pgBackRest
  secrets as files.
- **pgBackRest secret files:** an explicit opt-in, `CATALPA_PGBACKREST_SECRET_FILES=1`. The image also honours
  `BERO_PGBACKREST_SECRET_FILES` as a deprecated alias, with a warning, for one contract version.
- **Base:** one base, Debian trixie. A `-bookworm` tag is kept only if swlt or birth_registration volumes need it.
  Still unverified: arm64 PostGIS on trixie, and whether bookworm tags exist for new Postgres minors.
- **Init library (built, version 1):** the image ships `/usr/local/lib/catalpa-db/init.sh` (and the same functions as
  `/usr/local/bin/catalpa-db`); a project's init may rely on it, and the label `io.catalpa.db.init-lib=1` says so. A
  project's init stays a thin script that calls it ([DB_INIT_LIBRARY.md](DB_INIT_LIBRARY.md)). The library never
  touches `template1`, and a login role with no password source is refused. Nothing in dk calls it yet.
- **Default init (opt-in, accepted 2026-12-29, reverses "no default init"):** `10-catalpa-setup.sh` does nothing
  unless `CATALPA_DB_SETUP` is set (`owner` or `grant-all`), and passwords come from files only
  ([variables](DB_INIT_LIBRARY.md#the-default-init-opt-in)). Label `io.catalpa.db.setup=1`, from image `1.1.0`.

The "Not part of the contract" line above stays true: dk assumes no init; the library and the default init are tools a
project may use.

## Versioning and labels

- OCI labels on the image: `io.catalpa.db.contract` (integer, `1` today), `io.catalpa.db.flavour`
  (`plain` or `postgis`), `io.catalpa.db.pg-major` (`17` or `18`), `io.catalpa.db.init-lib` (library version, `1`), `io.catalpa.db.setup`
  (default init, `1`),
  `org.opencontainers.image.version`.
- Bump the contract integer on any change that breaks a row of the table above.

dk reads `io.catalpa.db.contract` with `docker image inspect` (`podman` on a quadlet host), right after the
`pgbackrest-secret-conf --version` probe and only where that probe runs: in an env whose project declares the
pgBackRest S3 key and secret as compose secrets, in write mode (not `restore_from` or `PGBR_S3_READ_*`), and
never in a dry run.

- Compose envs: `dk <env> db configure verify`, `db configure stanza-create`, `db init` (refused on a
  `render: true` env), `db restore` and `restore`; and, on a `render: true` env, a deploy or `dk <env> up` that
  brings up `db`, whose stanza check runs after `up`.
- Quadlet envs: `dk <env> db restore`, `restore` and `host create`'s restore check. `db configure verify` and
  `db configure stanza-create` run in the running `db` container and read no label.

| Label | What dk does |
|---|---|
| `1` | nothing more |
| absent | warns once and carries on; the `--version` probe is the only check |
| older than `1` | refuses, saying what it found and what it needs |
| newer than `1`, or not an integer | warns once and carries on |
| image cannot be inspected | says nothing about the image |

To clear the "no label" warning, build the `db` image from
`ghcr.io/catalpainternational/catalpa-postgres` (it carries the label; see [`images/db/`](../images/db/README.md)),
or, once your own image meets every row of the table above, add `LABEL io.catalpa.db.contract=1` to its
Dockerfile.

## Changing the contract

Change the table and the code together, and keep the helper in `images/db/pgbackrest-secret-conf` in step
with `/usr/local/bin/pgbackrest-secret-conf` in any image that ships a copy.
