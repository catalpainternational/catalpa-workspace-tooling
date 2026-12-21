# The db image contract

What `dk` assumes of a project's Postgres (`db`) image. Each project builds its own db image today
([#391](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/391)); this page is the written
contract every one of them has to meet, and the basis for moving the common parts into one image tooling
maintains. The detail of the pgBackRest helper is in [PGBACKREST_ENV.md](PGBACKREST_ENV.md).

Status: the table below describes what the code does on `main`. The "Versioning and labels" section is a
**proposal**; nothing reads those labels yet.

## What dk needs

| # | Assumption | Where it is in the code |
|---|---|---|
| 1 | `/usr/local/bin/pgbackrest-secret-conf` exists and `--version` prints `1` | `pgbackrest_oneoff.py` (`HELPER_PATH`, `HELPER_VERSION`, `version_argv`, `classify_version_check`); probes in `pgbackrest_volume_config.py` and `fcos/backend.py` |
| 2 | The helper takes `--key-file --secret-file --user --optional --`, exits 64/65/66 on its documented errors, writes `/etc/pgbackrest/conf.d/10-secret.conf` at 0600, and is run as root (it drops to `postgres` with `gosu`) | `docs/PGBACKREST_ENV.md` "contract v1"; reference copy in `docs/pgbackrest-secret-conf/` |
| 3 | Default secret paths are `/run/secrets/pgbackrest_s3_key` and `/run/secrets/pgbackrest_s3_key_secret`; dk passes other paths as flags | `pgbackrest_oneoff.py` (`DEFAULT_KEY_FILE`, `DEFAULT_SECRET_FILE`) |
| 4 | `/etc/pgbackrest/conf.d` exists; dk's drop-in lands there | `pgbackrest_volume_config.py`; `config.py` (`ops.pgbackrest.pgbackrest_conf`) |
| 5 | `/etc/postgresql/conf.d` exists **and the server loads it** (`include_dir`); dk's archive drop-in lands there | `pgbackrest_env.py`; `config.py` |
| 6 | `pgbackrest` and CA certificates are installed. pgBackRest refuses root, so one-offs run as `postgres` | `pgbackrest_db.py`, `pgbackrest_oneoff.py` |
| 7 | PGDATA matches `ops.pgbackrest.pg1_path`. The default is `/var/lib/postgresql/18/docker` (PG18 layout, volume at the parent `/var/lib/postgresql`). PG17 images keep `/var/lib/postgresql/data` with the volume mounted there, so a PG17 project sets `pg1_path` in `tooling.yaml` | `config.py` (`DEFAULT_PGBR_PG1_PATH`, `pg1_path`); `pgbackrest_volume_config.py` (`_PG18_PGDATA_RE`, `pgdata_volume_mount`) |
| 8 | A `postgres` user exists, files are chowned `postgres:postgres`, and `pg_ctl` is on `PATH` | `pgbackrest_db.py`; `fcos/backend.py`; `pgbackrest_volume_config.py` |
| 9 | The superuser password is read from `POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password` inside the container | `db_password.py` (`PGPASSWORD_EXPORT`) |
| 10 | The image is the compose `db` service's image; dk finds it as `{registry}/{components.db}:{tag}` or from the resolved compose | `config.py` (`image_component`); `dk_stack.py`; `managed_deploy_env.py`; `pgbackrest_volume_config.py` (`set_db_image_from_compose`) |
| 11 | With `native.reset_db.postgis`, dk runs `CREATE EXTENSION postgis` as superuser and re-grants after a restore, so the PostGIS flavour must ship the extension | `config.py`; `pgbackrest_db.py`; `native_cli.py` |

Not part of the contract, and project-side: `pg_hba.conf`, init scripts, `postgresql.conf` tuning.

## Supported majors

PG17 and PG18. An image carries exactly one major, named in its tag and in the label `io.catalpa.db.pg-major`.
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

## Versioning and labels (proposal)

- OCI labels on the image: `io.catalpa.db.contract` (integer, `1` today), `io.catalpa.db.flavour`
  (`plain` or `postgis`), `org.opencontainers.image.version`.
- dk would read the label with `docker image inspect` (no container needed). Label absent: warn and fall back to
  the `--version` probe, so legacy images keep working. Label older than dk requires: refuse.
- Bump the contract integer on any change that breaks a row of the table above.

## Changing the contract

Change the table and the code together, and keep the reference helper in `docs/pgbackrest-secret-conf/` in step
with `/usr/local/bin/pgbackrest-secret-conf` in any image that ships a copy.
