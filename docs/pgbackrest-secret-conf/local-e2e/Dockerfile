# Stub db image for the local end-to-end hand-test (README.md): the official postgres image, pgBackRest, the
# reference helper, and an entrypoint that does what the Bero entrypoint will (slice 6): turn the mounted
# secret files into pgBackRest's 0600 conf, then start postgres. NOT the real image.
FROM postgres:18
RUN apt-get update \
 && apt-get install -y --no-install-recommends pgbackrest ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /etc/pgbackrest/conf.d && chown postgres /etc/pgbackrest/conf.d
COPY pgbackrest-secret-conf stub-entrypoint /usr/local/bin/
RUN chmod 0755 /usr/local/bin/pgbackrest-secret-conf /usr/local/bin/stub-entrypoint
ENTRYPOINT ["/usr/local/bin/stub-entrypoint"]
CMD ["postgres"]
