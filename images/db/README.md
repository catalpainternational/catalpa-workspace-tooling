# The catalpa db image (plain flavour)

Postgres 17 or 18 on Debian trixie, plus pgBackRest and the `pgbackrest-secret-conf` helper (contract v1), with the
entrypoint steps every project's own db image copied from Bero: the `POSTGRES_PASSWORD_FILE` guard, the pgBackRest
secret-files step, the refusal of a stale conf volume, and the data-layout handling for each major. What dk
assumes of it is [docs/DB_IMAGE_CONTRACT.md](../../docs/DB_IMAGE_CONTRACT.md); the helper's contract is
[docs/PGBACKREST_ENV.md](../../docs/PGBACKREST_ENV.md). Published as
`ghcr.io/catalpainternational/catalpa-postgres` (tags and how to pin:
[docs/RELEASING.md](../../docs/RELEASING.md#what-gets-pushed)); no project uses it yet.

## Defaults (decided 2026-12-21)

- Runs as **root**, no `USER` line; the stock entrypoint drops to `postgres`. The image also works with
  `user: postgres` in compose (`/etc/postgresql`, `/etc/postgresql/conf.d` and `/etc/pgbackrest/conf.d` are owned by
  `postgres`; tested). What a non-root start cannot do is the secret-files step: the helper needs root, so with the
  marker and `PGBACKREST_STANZA` set the entrypoint refuses to start and names the cause. Without the marker, or
  without a stanza, it runs normally.
- The pgBackRest secret-files step runs only with `CATALPA_PGBACKREST_SECRET_FILES=1` (and `PGBACKREST_STANZA`).
  Only the literal `1` enables; `0` is off and silent; any other value is off with a warning. If the marker is set
  without a stanza the entrypoint prints one notice and configures no backups.
  `BERO_PGBACKREST_SECRET_FILES=1` is accepted as a deprecated alias, with a warning, for contract 1; when
  `CATALPA_PGBACKREST_SECRET_FILES` is set (non-empty) it decides and the alias is ignored.
- `pg_hba.conf`: the image's own file (socket and loopback TCP trusted for **all** users, `postgres` included; SCRAM
  for everything else) replaces `$PGDATA/pg_hba.conf` at every start of an existing cluster. On the first start of a
  new cluster the entrypoint passes `-c hba_file=/etc/postgresql/pg_hba.conf`, so the same rules apply from the
  start, including with `POSTGRES_HOST_AUTH_METHOD=trust` (published `1.0.0` uses the stock file until the second
  start). It is not project-customisable without changing the image. A project's own
  `99-sync-pg-hba.sh` is no longer needed once it is on an image with this, and does no harm.
- Default init, **opt-in** (accepted 2026-12-29): `/docker-entrypoint-initdb.d/10-catalpa-setup.sh` does nothing unless
  `CATALPA_DB_SETUP` is `owner` or `grant-all`; the variables are in
  [DB_INIT_LIBRARY.md](../../docs/DB_INIT_LIBRARY.md#the-default-init-opt-in). Its settings and secrets are checked
  before `initdb`. At first init with `CATALPA_DB_SETUP` unset and no other `*.sh`, `*.sql` or `*.sql.gz` there, the
  entrypoint prints one notice line. A project's own init scripts go in the same directory with `COPY`.
- Labels: `io.catalpa.db.contract=1`, `io.catalpa.db.flavour=plain`, `io.catalpa.db.pg-major`,
  `io.catalpa.db.init-lib=1`, `io.catalpa.db.setup=1`, `org.opencontainers.image.version`.

## The init library

`/usr/local/lib/catalpa-db/init.sh` (source it from an init script) and `catalpa-db <function>` (the same functions
for `docker exec`): create roles with passwords from secret files, create databases and extensions, grant app and
read-only access, describe the catalog. See [docs/DB_INIT_LIBRARY.md](../../docs/DB_INIT_LIBRARY.md); three worked
init scripts are in [examples/](examples/). Tests: `tests/test-init-lib.sh` (same run commands as below).

## Build

```bash
. images/db/bases.env
docker build -t catalpa-db:18 --build-arg PG_MAJOR=18 --build-arg BASE_DIGEST=$BASE_DIGEST_18 images/db
docker build -t catalpa-db:17 --build-arg PG_MAJOR=17 --build-arg BASE_DIGEST=$BASE_DIGEST_17 images/db
```

`BASE_DIGEST` has no default and is required; the build fails if the base is not the `PG_MAJOR` you asked for (a
digest overrides the tag, so a PG 18 digest with `PG_MAJOR=17` would otherwise build silently). The build is for the host's native platform; add
`--platform linux/amd64` to build amd64 (slow under emulation on Apple Silicon).

## Test

```bash
bash images/db/tests/test-image.sh                 # PG 18, pinned digest
PG_MAJOR=17 bash images/db/tests/test-image.sh     # PG 17
```

Docker and network only (`docker build`/`docker run`, no compose, no S3). It builds the image, runs the helper's
32-case suite inside it (`tests/helper-test.sh`, asserted at 32), and checks the build refusals (wrong digest for the major, no digest), the tools the contract needs, non-root start, and the password-file guard and its leak scan, the
marker and its deprecated alias, the refusals, the no-init notice and the data layout. Everything it creates is
removed on exit. It is not part of `uv run pytest`. CI (`.github/workflows/db-image.yml`) runs it for PG 17 and 18 on native amd64 and arm64 runners, plus `tests/leak-check.sh` (the leaky 18.4 base must fail case 9 and nothing else), only when `images/db/**` (not `*.md`) or the workflow changes. It is not a required check.

`tests/test-init-lib.sh` tests the init library the same way (216 checks, including planted-sentinel runs that prove the secret checks can fail), and `tests/helper-with-pgbackrest.sh` and `tests/dk-one-offs.sh` are the older helper demos, moved here and pointed at
this image; see the headers for how to run them.

## Known gap: unpinned apt

The base is pinned by digest, but `apt-get install ca-certificates pgbackrest` is not pinned: two builds of the same
Dockerfile on different days can carry different pgBackRest versions. Not needed yet; record the pgBackRest version
in the release notes when the image is published.

## Why the digest matters

The base is pinned by digest (`bases.env`), one per major. Older `postgres:18` builds (18.4, digest
`sha256:29ee7bb…`) keep the superuser password exported in the server's environment after init (so it sits in
`/proc/<pid>/environ`); 18.7 does not. Case 9 of the test scans every process environment as `postgres` and goes
red on a leaky base. To prove that, pin the leaky digest:

```bash
BASE_DIGEST=$(. images/db/bases.env; echo $LEAKY_DIGEST_18) bash images/db/tests/test-image.sh
```

## Bump a pin

```bash
docker pull postgres:18-trixie
docker inspect postgres:18-trixie --format '{{index .RepoDigests 0}}'
```

Put the digest in `bases.env`, run the test for that major, and read case 9 before merging.
