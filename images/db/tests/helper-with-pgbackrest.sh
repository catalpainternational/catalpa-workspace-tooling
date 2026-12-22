#!/bin/sh
# Shows pgBackRest itself accepts the file pgbackrest-secret-conf writes (the db image has pgBackRest). From the repo root:
#   docker run --rm --entrypoint sh -v "$PWD/images/db/tests":/t:ro <db image> /t/helper-with-pgbackrest.sh
# Expect: without the conf "requires option: repo1-s3-key"; with it a connection error (the key was read).
echo "pgbackrest: $(pgbackrest version)"
mkdir -p /etc/pgbackrest/conf.d /run/secrets; chown postgres /etc/pgbackrest/conf.d
printf 'AKIAEXAMPLEKEY\n' > /run/secrets/pgbackrest_s3_key; printf 'examplesecretvalue' > /run/secrets/pgbackrest_s3_key_secret; chmod 0400 /run/secrets/*
OPTS="--stanza=x --repo1-type=s3 --repo1-s3-bucket=b --repo1-s3-endpoint=127.0.0.1:9 --repo1-s3-region=r --repo1-path=/p --repo1-storage-verify-tls=n"
echo "=== WITHOUT the helper's conf:"
gosu postgres pgbackrest $OPTS info 2>&1 | head -3 | cut -c1-200
echo "=== WITH the helper's conf:"
/usr/local/bin/pgbackrest-secret-conf --user postgres -- pgbackrest $OPTS info 2>&1 | head -3 | cut -c1-200
echo "=== the conf as pgbackrest sees it (secure options are redacted by help):"
gosu postgres pgbackrest --repo1-type=s3 help info repo1-s3-key 2>&1 | grep -i -E "current|default|secure" | head -3
