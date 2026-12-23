#!/usr/bin/env bash
# App + reporting database + a monitoring role, with cross-database read grants. Re-run the grant functions
# after a restore with: docker exec <db> catalpa-db grant-readonly ...
# Copy to /docker-entrypoint-initdb.d/01-init.sh and chmod +x.
set -euo pipefail
. /usr/local/lib/catalpa-db/init.sh

catalpa_create_role "$DJANGO_DB_USER" --login --secret-file "${DJANGO_DB_PASSWORD_FILE:-/run/secrets/django_db_password}"
catalpa_create_database "$DJANGO_DB" "$DJANGO_DB_USER"
catalpa_create_role "$METABASE_DB_USER" --login --secret-file "${METABASE_DB_PASSWORD_FILE:-/run/secrets/metabase_db_password}"
catalpa_create_database "$METABASE_DB" "$METABASE_DB_USER"
catalpa_create_role monitor --login --member-of pg_monitor --secret-file "${MONITOR_PASSWORD_FILE:-/run/secrets/monitor_password}"
catalpa_grant_readonly "$METABASE_DB" --owner "$METABASE_DB_USER" --to "$DJANGO_DB_USER"
catalpa_grant_readonly "$DJANGO_DB" --owner "$DJANGO_DB_USER" --to "$METABASE_DB_USER"
catalpa_grant_readonly "$DJANGO_DB" --owner "$DJANGO_DB_USER" --to absent_reader --if-role-exists
