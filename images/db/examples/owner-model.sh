#!/usr/bin/env bash
# Owner model, two databases (an app database and a Metabase-style reporting database), each owned by its own
# role, each readable by the other's role. Passwords are secret files. Add `postgis` to --extensions in the
# PostGIS flavour (the plain image has no PostGIS: create_database then exits 66).
# Copy to /docker-entrypoint-initdb.d/10-init.sh and chmod +x.
set -euo pipefail
. /usr/local/lib/catalpa-db/init.sh

catalpa_create_role "$DJANGO_DB_USER" --login --secret-file "${DJANGO_DB_PASSWORD_FILE:-/run/secrets/django_db_password}"
catalpa_create_database "$DJANGO_DB" "$DJANGO_DB_USER" --extensions pg_trgm,tablefunc
catalpa_create_role "$METABASE_DB_USER" --login --secret-file "${METABASE_DB_PASSWORD_FILE:-/run/secrets/metabase_db_password}"
catalpa_create_database "$METABASE_DB" "$METABASE_DB_USER"
catalpa_grant_readonly "$METABASE_DB" --owner "$METABASE_DB_USER" --to "$DJANGO_DB_USER"
catalpa_grant_readonly "$DJANGO_DB" --owner "$DJANGO_DB_USER" --to "$METABASE_DB_USER"
