#!/usr/bin/env bash
# The catalpa db image's opt-in default init (docs/DB_INIT_LIBRARY.md). Does nothing unless CATALPA_DB_SETUP is
# set, so a project with its own init scripts is unaffected. The stock entrypoint runs the scripts here in name
# order, on a new cluster only: a project script that needs these roles and databases takes a 20- to 99- prefix.
set -euo pipefail
[[ -n "${CATALPA_DB_SETUP:-}" ]] || exit 0
# shellcheck disable=SC1091
. /usr/local/lib/catalpa-db/init.sh
_catalpa_setup_run
