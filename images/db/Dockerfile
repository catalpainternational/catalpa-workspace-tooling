# The catalpa db image, plain flavour (no PostGIS): Debian trixie, Postgres 17 or 18, pgBackRest, and the
# `pgbackrest-secret-conf` helper. One source for both majors; see README.md and docs/DB_IMAGE_CONTRACT.md.
#
#   docker build --build-arg PG_MAJOR=18 --build-arg BASE_DIGEST=sha256:<pin from bases.env> images/db
#
# The base is pinned BY DIGEST, per major (bases.env). To bump one:
#  docker pull postgres:<major>-trixie
#  docker inspect postgres:<major>-trixie --format '{{index .RepoDigests 0}}'
# then update bases.env and run tests/test-image.sh (the leak test, case 9, must stay green).
#
# Do not pin an older 18.x digest than 18.7 without reading README "why the digest matters": base images
# before a later 18.x keep POSTGRES_PASSWORD in the server environment after init (#149 slice 7;
# 18.4 does, 18.7 does not). The leak test (case 9) fails if a leaky base is pinned.
# Verified on the built images (2026-12-21): both pins are Debian trixie, 18 = PG 18.7 (Bero's digest; NOT what
# `postgres:18-trixie` points to today, which has moved on), 17 = PG 17.12 (the current `postgres:17-trixie`).
ARG PG_MAJOR=18
ARG BASE_DIGEST=sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328
FROM postgres:${PG_MAJOR}@${BASE_DIGEST}

# The ARGs above are only in scope for FROM: declare again for LABEL.
ARG PG_MAJOR
ARG IMAGE_VERSION=dev
# Link image to GitHub repo so the package appears on the repository page (GHCR).
# Pass --build-arg GITHUB_REPOSITORY=owner/repo when building.
ARG GITHUB_REPOSITORY=
LABEL org.opencontainers.image.source=https://github.com/${GITHUB_REPOSITORY} \
      org.opencontainers.image.version=${IMAGE_VERSION} \
      io.catalpa.db.contract=1 \
      io.catalpa.db.flavour=plain \
      io.catalpa.db.pg-major=${PG_MAJOR}

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates pgbackrest \
    && rm -rf /var/lib/apt/lists/*

# pgBackRest defaults use /tmp/pgbackrest and /var/log/pgbackrest; postgres cannot write there.
RUN mkdir -p /var/lib/pgbackrest /var/log/pgbackrest /var/spool/pgbackrest \
    && chown -R postgres:postgres /var/lib/pgbackrest /var/log/pgbackrest /var/spool/pgbackrest

# Optional host bind-mount targets (directories). postgresql.conf is written at container start.
RUN mkdir -p /etc/postgresql/conf.d

COPY pg_hba.conf /etc/postgresql/pg_hba.conf
COPY pgbackrest.conf /etc/pgbackrest/pgbackrest.conf
# conf.d is populated by a named volume (deploy tooling) or the entrypoint stub: no image files here.
RUN mkdir -p /etc/pgbackrest/conf.d

COPY docker-entrypoint.sh /usr/local/bin/postgres-entrypoint.sh
RUN chmod +x /usr/local/bin/postgres-entrypoint.sh

# Writes pgBackRest's two S3 secret options from mounted secret files into a 0600 conf file (contract v1,
# docs/PGBACKREST_ENV.md). The entrypoint calls it, and so do dk's one-off containers
# (`--entrypoint /usr/local/bin/pgbackrest-secret-conf`), which skip the entrypoint. Needs gosu (shipped by
# the official postgres image) and root: the image has no USER line, the stock entrypoint drops to postgres.
COPY pgbackrest-secret-conf /usr/local/bin/pgbackrest-secret-conf
RUN chmod 0755 /usr/local/bin/pgbackrest-secret-conf

ENTRYPOINT ["/usr/local/bin/postgres-entrypoint.sh"]
# Setting ENTRYPOINT clears the parent CMD; keep the stock postgres server default.
CMD ["postgres"]
