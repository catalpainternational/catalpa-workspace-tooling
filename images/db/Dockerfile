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
# Pins checked 2026-12-21 against the registry (`docker buildx imagetools inspect`): the PG 17 pin is what
# `postgres:17-trixie` pointed to that day (PG 17.12). The PG 18 pin (PG 18.7, Bero's digest) is NOT what
# `postgres:18-trixie` points to today, which has moved on: the tag is not a substitute for the digest here.
# The build checks that the base really is PG_MAJOR (a digest wins over the tag, so a mismatch would otherwise pass).
# Both args are required in practice: BASE_DIGEST has no default, pass the pin for the major from bases.env.
ARG PG_MAJOR=18
ARG WANT_PG_MAJOR=${PG_MAJOR}
ARG BASE_DIGEST
FROM postgres:${PG_MAJOR}@${BASE_DIGEST:?BASE_DIGEST_is_required_pass_the_pin_for_PG_MAJOR_from_images-db-bases.env}

# Global ARGs are only in scope for FROM: declare again here. (PG_MAJOR itself is also an ENV of the base image,
# and an ENV wins over an ARG of the same name, hence the separate WANT_PG_MAJOR.)
ARG WANT_PG_MAJOR
RUN actual="$(postgres --version | sed -E 's/.* ([0-9]+)\..*/\1/')" \
    && if [ "$actual" != "$WANT_PG_MAJOR" ]; then \
         echo "ERROR: PG_MAJOR=$WANT_PG_MAJOR was asked for, but BASE_DIGEST is a PG $actual image (a digest overrides the tag): pass the digest for PG $WANT_PG_MAJOR from bases.env" >&2; \
         exit 1; \
       fi
ARG IMAGE_VERSION=dev
# Link image to GitHub repo so the package appears on the repository page (GHCR).
# Pass --build-arg GITHUB_REPOSITORY=owner/repo when building from a fork.
ARG GITHUB_REPOSITORY=catalpainternational/catalpa-workspace-tooling
# The commit the image was built from (the release workflow passes the git sha).
ARG VCS_REF=unknown
LABEL org.opencontainers.image.source=https://github.com/${GITHUB_REPOSITORY} \
      org.opencontainers.image.version=${IMAGE_VERSION} \
      org.opencontainers.image.revision=${VCS_REF} \
      io.catalpa.db.contract=1 \
      io.catalpa.db.flavour=plain \
      io.catalpa.db.pg-major=${WANT_PG_MAJOR} \
      io.catalpa.db.init-lib=1 \
      io.catalpa.db.setup=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates pgbackrest \
    && rm -rf /var/lib/apt/lists/*

# pgBackRest defaults use /tmp/pgbackrest and /var/log/pgbackrest; postgres cannot write there.
RUN mkdir -p /var/lib/pgbackrest /var/log/pgbackrest /var/spool/pgbackrest \
    && chown -R postgres:postgres /var/lib/pgbackrest /var/log/pgbackrest /var/spool/pgbackrest

# Optional host bind-mount targets (directories). postgresql.conf is written at container start.
# The entrypoint writes /etc/postgresql/postgresql.conf, /etc/postgresql/conf.d/* and
# /etc/pgbackrest/conf.d/50-managed.conf at every start, so these directories belong to postgres: the image
# then also starts with `user: postgres` (without the secret-files step, which needs root).
RUN mkdir -p /etc/postgresql/conf.d \
    && chown postgres:postgres /etc/postgresql /etc/postgresql/conf.d

COPY pg_hba.conf /etc/postgresql/pg_hba.conf
# The server (user postgres) reads this file itself on a new cluster's first start: not the checkout's umask.
RUN chmod 0644 /etc/postgresql/pg_hba.conf
COPY pgbackrest.conf /etc/pgbackrest/pgbackrest.conf
# conf.d is populated by a named volume (deploy tooling) or the entrypoint stub: no image files here.
RUN mkdir -p /etc/pgbackrest/conf.d \
    && chown postgres:postgres /etc/pgbackrest/conf.d

COPY docker-entrypoint.sh /usr/local/bin/postgres-entrypoint.sh
RUN chmod +x /usr/local/bin/postgres-entrypoint.sh

# Writes pgBackRest's two S3 secret options from mounted secret files into a 0600 conf file (contract v1,
# docs/PGBACKREST_ENV.md). The entrypoint calls it, and so do dk's one-off containers
# (`--entrypoint /usr/local/bin/pgbackrest-secret-conf`), which skip the entrypoint. Needs gosu (shipped by
# the official postgres image) and root: the image has no USER line, the stock entrypoint drops to postgres.
COPY pgbackrest-secret-conf /usr/local/bin/pgbackrest-secret-conf
RUN chmod 0755 /usr/local/bin/pgbackrest-secret-conf

# The init library (docs/DB_INIT_LIBRARY.md): functions a project's init script sources, and the same functions
# on the command line. Root-owned, world-readable. The one caller in the image is the opt-in default init below,
# which does nothing unless CATALPA_DB_SETUP is set.
COPY lib/init.sh /usr/local/lib/catalpa-db/init.sh
COPY bin/catalpa-db /usr/local/bin/catalpa-db
COPY initdb/10-catalpa-setup.sh /docker-entrypoint-initdb.d/10-catalpa-setup.sh
RUN chmod 0644 /usr/local/lib/catalpa-db/init.sh \
    && chmod 0755 /usr/local/bin/catalpa-db /docker-entrypoint-initdb.d/10-catalpa-setup.sh

ENTRYPOINT ["/usr/local/bin/postgres-entrypoint.sh"]
# Setting ENTRYPOINT clears the parent CMD; keep the stock postgres server default.
CMD ["postgres"]
