# The catalpa db image (plain flavour)

Postgres 17 or 18 on Debian trixie, plus pgBackRest and the `pgbackrest-secret-conf` helper (contract v1), with the
entrypoint steps every project's own db image copied from Bero: the `POSTGRES_PASSWORD_FILE` guard, the pgBackRest
secret-files step, the refusal of a stale conf volume, and the data-layout handling for each major. What dk
assumes of it is [docs/DB_IMAGE_CONTRACT.md](../../docs/DB_IMAGE_CONTRACT.md); the helper's contract is
[docs/PGBACKREST_ENV.md](../../docs/PGBACKREST_ENV.md). **Not published yet**, and no project uses it yet.

## Defaults (decided 2026-12-21)

- Runs as **root**, no `USER` line; the stock entrypoint drops to `postgres`. A project may set `user: postgres`
  in compose, but then it cannot run the helper (which needs root), so it cannot use the secret-files step.
- The pgBackRest secret-files step runs only with `CATALPA_PGBACKREST_SECRET_FILES=1` (and `PGBACKREST_STANZA`).
  `BERO_PGBACKREST_SECRET_FILES=1` is accepted as a deprecated alias, with a warning, for contract 1.
- No default init script. At first init, if `/docker-entrypoint-initdb.d` has no `*.sh`, the entrypoint prints one
  notice line. Projects `COPY` their own init scripts there.
- Labels: `io.catalpa.db.contract=1`, `io.catalpa.db.flavour=plain`, `io.catalpa.db.pg-major`,
  `org.opencontainers.image.version`.

## Build

```bash
. images/db/bases.env
docker build -t catalpa-db:18 --build-arg PG_MAJOR=18 --build-arg BASE_DIGEST=$BASE_DIGEST_18 images/db
docker build -t catalpa-db:17 --build-arg PG_MAJOR=17 --build-arg BASE_DIGEST=$BASE_DIGEST_17 images/db
```

(`PG_MAJOR=18` and its digest are also the Dockerfile defaults.) The build is for the host's native platform; add
`--platform linux/amd64` to build amd64 (slow under emulation on Apple Silicon).

## Test

```bash
bash images/db/tests/test-image.sh                 # PG 18, pinned digest
PG_MAJOR=17 bash images/db/tests/test-image.sh     # PG 17
```

Docker and network only (`docker build`/`docker run`, no compose, no S3). It builds the image, runs the helper's
32-case suite inside it (`tests/helper-test.sh`), and checks the password-file guard and its leak scan, the
marker and its deprecated alias, the refusals, the no-init notice and the data layout. Everything it creates is
removed on exit. It is not part of `uv run pytest`, and not in CI yet.

`tests/helper-with-pgbackrest.sh` and `tests/dk-one-offs.sh` are the older helper demos, moved here and pointed at
this image; see the headers for how to run them.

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
