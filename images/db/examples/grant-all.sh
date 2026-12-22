#!/usr/bin/env bash
# Grant-ALL model: one app database, one app role that may do everything in `public`. The password still
# arrives as an environment variable here (--password-env, transitional: it stays visible in the container's
# /proc/<pid>/environ, and the library warns). Prefer --secret-file "$DJANGO_APP_DB_PASSWORD_FILE".
# Copy to /docker-entrypoint-initdb.d/01-init.sh and chmod +x.
set -euo pipefail
. /usr/local/lib/catalpa-db/init.sh

catalpa_create_role "$DJANGO_APP_DB_USER" --login --password-env DJANGO_APP_DB_PASSWORD
catalpa_create_database "$DJANGO_APP_DB" "$DJANGO_APP_DB_USER"
catalpa_grant_app_all "$DJANGO_APP_DB" "$DJANGO_APP_DB_USER"
