# Local end-to-end hand-test of dk's pgBackRest one-offs (#149, slice 2a)

A db-only project (`localdb`) that opted in to secrets-as-files, a **stub** db image, and a real S3 bucket.
It tries dk's write mode (the `pgbackrest-secret-conf` helper) and read mode (`restore_from`, the settings as
variables of the restore one-off) with local Docker. Non-secret files only: credentials are yours to create.
The stub image is not the Bero image (slice 6): it is `postgres:18`, pgBackRest, `ca-certificates`, the
reference helper and an entrypoint that runs `pgbackrest-secret-conf --optional --user postgres`.
**Validated end to end on 2026-12-03** (b27cd42, local Docker, a real Spaces bucket): Part B, Part C (restore, WAL replay, one normal recreate of `db`; the final `db` has no
secret files, no conf and no `PGBACKREST_REPO1_S3*` variables) and Part D's messages all behave as written below; the gotchas are what that run found. Still not covered here:
Podman and quadlet, the real Bero image (the stub entrypoint stands in), and a source database with non-default `max_connections`.
**Never on a real project: a new, never-used Spaces bucket (sgp1) and throwaway local volumes only.**

## Setup

1. Copy this folder somewhere outside the repository, `git init` it (dk wants a project root), and from inside it
   (bare `dk …`, no `cd` in commands): `docker build -t dkmicro-db:stub .`
2. Credentials (sops, a throwaway age key is fine). `docker/envs/dev/credentials.yaml`: `pgbr_s3_write_` +
   `bucket`, `region`, `endpoint`, `key`, `secret`, `repo_path`, `stanza`, `verify_tls`.
   `docker/envs/reader/credentials.yaml`: the same with `pgbr_s3_read_`, the same bucket and key pair, and a
   `repo_path` identical to dev's. For a dry run with no S3: dummy values and `endpoint 127.0.0.1:9`; pgBackRest then
   fails with `unable to get address for '<bucket>.127.0.0.1'`, which shows the credentials reached it.
3. Gotchas (validated):
   - `dk <env> compose up -d` runs dk's pre-up build of `stack.images.components` and fails here with `services must be
     a mapping`. Instead: `docker rm -f localdb_dev-db-1; docker volume rm localdb_dev_pgdata; dk dev db configure stanza-create`
     (dk starts `db` itself when it finds no PGDATA).
   - If you reuse a bucket path after recreating the cluster, `stanza-create` fails `[028] backup and archive info files
     exist but do not match the database`: use a fresh `repo_path` (or delete the old path).
   - `ops.pgbackrest.pg1_path` is required for the PG18 image (PGDATA is `/var/lib/postgresql/18/docker`).
   - `db restore` needs `-- --type=immediate --target-action=promote` for a deterministic test (the default is pause:
     `db` comes up read-only). `dk <env> db restore --dry-run -- --type=immediate` works too.

After the first start, wait for PostgreSQL before the online checks: `dk dev db configure verify` right after it can
hit the official image's init restart (`the database system is shutting down`):

```
until docker exec localdb_dev-db-1 pg_isready -q -h /var/run/postgresql; do sleep 1; done
```

## Part B: write mode (the helper, no conf volume)

```
dk dev db configure stanza-create          # silent on success
dk dev db info                             # stanza ok, a WAL archive range
dk dev db configure verify
dk dev compose exec -T db psql -U postgres -tA -c "create table dk_marker as select 'before-restore'::text as note"
dk dev db backup full
dk dev compose exec -T db psql -U postgres -tA -c "create table dk_after (i int)"
dk dev db restore -- --type=immediate --target-action=promote
dk dev compose exec -T db psql -U postgres -tA -c "select to_regclass('public.dk_marker'), to_regclass('public.dk_after'), pg_is_in_recovery()"
```

The last select must give `dk_marker||f`.

## Part C: read mode (`restore_from`, the settings as variables of the one-off)

```
dk reader db restore --dry-run -- --type=immediate --target-action=promote
dk reader db restore -- --type=immediate --target-action=promote
dk reader compose exec -T db psql -U postgres -tA -c "select to_regclass('public.dk_marker'), to_regclass('public.dk_after'), pg_is_in_recovery()"
```

Three steps follow in the output: the **restore** one-off (`pgbackrest restore --delta`), then a **second one-off** that replays
the WAL (a temporary PostgreSQL starts on the restored data, `archive-get` fetches WAL with the read settings, it promotes and is
stopped: you see `Database: restored to stanza … latest transaction and opened for writes; the temporary Postgres is
stopped.`), and then `db` is recreated **once, normally**, with no read settings (its logs show a plain start, no recovery).
The read key is only in the two one-offs. With dummy credentials the restore fails at the repository and nothing else runs.

The dry run shows `pgBackRest mode: read`, `Volume config: not used … PGBACKREST_* variables`, and the command
`docker compose … run -T --rm --no-deps -u postgres -e PGBACKREST_… --entrypoint pgbackrest db --stanza=… restore --delta …`
with variable **names** only. The real run must succeed against the bucket from Part B and end with `db` ready, and the select (the reader's project is
`localdb_reader`) must give `dk_marker||f`. Then check that `db` holds nothing of the read credentials:

```
docker exec localdb_reader-db-1 sh -c 'ls /run/secrets 2>&1; ls /etc/pgbackrest/conf.d 2>&1; env | grep -c PGBACKREST_REPO1_S3 || true'
```

It must show no secret files, an empty `conf.d` (no `10-secret.conf`) and `0` (`archive_command` then fails and logs in this restored
db, as in any env without backups). The READ key and secret are in the one-offs' environment while they run (read-only credential,
visible to `docker inspect` until each exits; both are removed at exit). `--target-action=pause` and `--type=none` are refused for a
read-mode restore; a `--type=` without `--target-action` gets `promote`.

## Part D: messages

- Change `compose.yml`'s image to `postgres:18` (no helper): `dk dev db configure verify` stops with the missing-helper
  message naming `docs/PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1`.
- Set `docker_host: tcp://127.0.0.1:1` in `docker/envs/dev/info.yaml` (dk overrides a `DOCKER_HOST` set in the shell with the env's own
  `docker_host`, so the shell variable does nothing here) and run `dk dev db configure verify`: it says it could not check the image of
  the `db` service (`Cannot connect to the Docker daemon … This says nothing about whether the helper is there`), not that there is no helper.
  Remove the line afterwards.

## Clean up

```
dk dev compose down -v
docker volume ls -q | grep localdb | xargs docker volume rm
docker image rm dkmicro-db:stub
```

Then delete the bucket and its key. Without any bucket, `sh docs/pgbackrest-secret-conf/test-dk-read-recovery.sh` (dk's whole read-mode restore, replay included, against a POSIX repository in real Docker) and `sh docs/pgbackrest-secret-conf/test-dk-one-offs.sh` (from the repo
root) runs dk's own argv builders against a throwaway project and shows both modes reach pgBackRest.
