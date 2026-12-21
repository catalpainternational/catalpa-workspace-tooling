#!/usr/bin/env bash
set -euo pipefail

# The stock image sets PGDATA: /var/lib/postgresql/18/docker on PG 18+, /var/lib/postgresql/data on PG 17.
# Resolve at runtime; PG_MAJOR comes from the stock image too.
_pg_major="${PG_MAJOR:-18}"
_pgdata="${PGDATA:-/var/lib/postgresql/${_pg_major}/docker}"
_pgroot="/var/lib/postgresql"
_legacy="${_pgroot}/data"

# PG 18+ official docker-entrypoint refuses to start when legacy paths (e.g. …/data from PG 17
# mounts or pgBackRest restores targeting old pg1-path) coexist with the versioned layout.
_reconcile_pg18_data_layout() {
	local pgdata="${_pgdata}"
	# PG 17 keeps the cluster in …/data itself: there is no versioned layout to move into.
	[[ "${_pg_major}" -ge 18 ]] || return 0

	# pgBackRest / older stacks restored to …/data — move into the PG 18 layout.
	if [[ -s "${_legacy}/PG_VERSION" ]] && [[ ! -s "${pgdata}/PG_VERSION" ]]; then
		mkdir -p "$(dirname "${pgdata}")"
		if [[ ! -e "${pgdata}" ]]; then
			mv "${_legacy}" "${pgdata}"
		elif [[ -d "${pgdata}" ]] && [[ -z "$(ls -A "${pgdata}" 2>/dev/null || true)" ]]; then
			rmdir "${pgdata}" 2>/dev/null || rm -rf "${pgdata}"
			mv "${_legacy}" "${pgdata}"
		fi
	fi

	# Cluster files at the volume root (invalid for 18+) — relocate into PGDATA.
	if [[ -s "${_pgroot}/PG_VERSION" ]] && [[ ! -s "${pgdata}/PG_VERSION" ]]; then
		mkdir -p "${pgdata}"
		local entry
		shopt -s dotglob nullglob
		for entry in "${_pgroot}"/*; do
			[[ "${entry}" == "${pgdata}" ]] && continue
			mv "${entry}" "${pgdata}/"
		done
		shopt -u dotglob nullglob
	fi

	if [[ -s "${pgdata}/PG_VERSION" ]]; then
		# Canonical cluster — drop stale legacy trees the official entrypoint rejects.
		if [[ -d "${_legacy}" ]] && [[ "${_legacy}" != "${pgdata}" ]]; then
			rm -rf "${_legacy}"
		fi
		if [[ -s "${_pgroot}/PG_VERSION" ]]; then
			local entry
			shopt -s dotglob nullglob
			for entry in "${_pgroot}"/*; do
				[[ "${entry}" == "${_pgroot}/$(basename "$(dirname "${pgdata}")")" ]] && continue
				rm -rf "${entry}"
			done
			shopt -u dotglob nullglob
		fi
	fi
}
_reconcile_pg18_data_layout

# Write wrapper config so include targets the real cluster directory for this major version.
_write_postgresql_conf() {
	cat >/etc/postgresql/postgresql.conf <<EOF
# Managed by the catalpa db image (written by postgres-entrypoint.sh).
# Layers initdb-generated settings from PGDATA, then optional drop-ins from include_dir.
# (PGDATA differs by major: do not hardcode it in git.)
include_if_exists = '${_pgdata}/postgresql.conf'
include_dir = '/etc/postgresql/conf.d'
EOF
	chmod 644 /etc/postgresql/postgresql.conf
}
_write_postgresql_conf

# Canonical pg_hba is baked at /etc/postgresql/pg_hba.conf. PostgreSQL defaults to
# $PGDATA/pg_hba.conf, and docker-library/postgres only ever appends to that file — so the
# server must read our rules from PGDATA. Sync before each postgres start (existing volumes).
_sync_pg_hba_to_pgdata() {
	local pgdata="${_pgdata}"
	if [[ -f "$pgdata/PG_VERSION" ]]; then
		cp -f /etc/postgresql/pg_hba.conf "$pgdata/pg_hba.conf"
		chmod 644 "$pgdata/pg_hba.conf" || true
		chown postgres:postgres "$pgdata/pg_hba.conf" 2>/dev/null || true
	fi
}
_sync_pg_hba_to_pgdata

# pgBackRest delta restore can leave PGDATA without postgresql.conf (file absent from backup
# or removed as not part of the backup set). Seed a minimal stub so include_if_exists in
# /etc/postgresql/postgresql.conf succeeds and initdb-style paths are explicit.
_ensure_pgdata_postgresql_conf() {
	local pgdata="${_pgdata}"
	if [[ -f "$pgdata/PG_VERSION" && ! -f "$pgdata/postgresql.conf" ]]; then
		cat >"$pgdata/postgresql.conf" <<EOF
# Auto-created by postgres-entrypoint.sh (missing after pgBackRest restore or volume copy)
data_directory = '${pgdata}'
hba_file = '${pgdata}/pg_hba.conf'
ident_file = '${pgdata}/pg_ident.conf'
EOF
		chmod 644 "$pgdata/postgresql.conf" || true
		chown postgres:postgres "$pgdata/postgresql.conf" 2>/dev/null || true
	fi
}
_ensure_pgdata_postgresql_conf

# Named volume may mount an empty conf.d; pgBackRest loads conf.d/*.conf by default.
# Filename must match tooling.yaml ops.pgbackrest.pgbackrest_conf (default 50-managed.conf).
_managed_pgbr="/etc/pgbackrest/conf.d/50-managed.conf"
if [[ ! -f "$_managed_pgbr" ]]; then
  printf '%s\n' '# Written by postgres entrypoint when volume is empty; deploy overwrites.' '[global]' > "$_managed_pgbr"
  chmod 644 "$_managed_pgbr"
fi

# pgBackRest from the environment (catalpa-workspace-tooling #149, docs/PGBACKREST_ENV.md).
# Does NOTHING (no helper call, no drop-in, no message) unless the literal marker
# CATALPA_PGBACKREST_SECRET_FILES=1 is set. The project's compose file sets it for db; it keeps the image inert
# when it is started some other way (by hand, an older compose file) with a stanza in its environment.
# BERO_PGBACKREST_SECRET_FILES=1 is accepted as a DEPRECATED alias (with a warning) for one contract version
# and is removed in contract 2. The marker
# is not in the PGBACKREST_ namespace (pgBackRest warns about unknown PGBACKREST_* variables), and
# PGBACKREST_STANZA alone is not enough to start writing config.
#   marker unset                    -> strict no-op (the image behaves as before)
#   marker set, no PGBACKREST_STANZA -> no archiving, no conf, no error (an env without backups)
#   marker set + stanza             -> both secret files must exist and be non-empty, else the
#                                      container refuses to start (a database that archives into
#                                      a failing command fills the disk with WAL while looking healthy)
# Then: (1) the helper turns the two mounted secret files into /etc/pgbackrest/conf.d/10-secret.conf
# (0600, owner postgres). The values are never exported: a variable set here would sit in
# /proc/<pid>/environ, and `docker exec` would not see it. (2) archive_command comes from a drop-in,
# written only after the secret conf: postgres's environment reaches archive_command, so pgBackRest
# finds the stanza and repository in PGBACKREST_*. The drop-in's name differs from the tooling's
# 30-pgbackrest-archive.conf on purpose: on quadlet hosts that is a bind mount of a host file and must
# not be written through. Both set the same command, and the later name wins.
_pgbackrest_from_env() {
  if [[ "${CATALPA_PGBACKREST_SECRET_FILES:-}" != "1" ]]; then
    [[ "${BERO_PGBACKREST_SECRET_FILES:-}" == "1" ]] || return 0
    echo "postgres-entrypoint: warning: BERO_PGBACKREST_SECRET_FILES=1 is a deprecated alias and will stop working in db image contract 2: set CATALPA_PGBACKREST_SECRET_FILES=1 instead." >&2
  fi
  [[ -n "${PGBACKREST_STANZA:-}" ]] || return 0
  local key_file="/run/secrets/pgbackrest_s3_key" secret_file="/run/secrets/pgbackrest_s3_key_secret"
  local f
  for f in "$key_file" "$secret_file"; do
    if [[ ! -s "$f" ]]; then
      echo "postgres-entrypoint: refusing to start: CATALPA_PGBACKREST_SECRET_FILES=1 and PGBACKREST_STANZA is set, but secret file $f is missing or empty." >&2
      echo "postgres-entrypoint: the compose secrets pgbackrest_s3_key and pgbackrest_s3_key_secret (sources PGBR_S3_WRITE_KEY / PGBR_S3_WRITE_SECRET) must both carry a value, or PGBACKREST_STANZA must be unset (no backups)." >&2
      exit 1
    fi
  done
  # An old conf volume (a project's own compose still mounts pgbackrest_conf) is still mounted:
  # its file sets repo1-s3-key too, and pgBackRest then fails with "cannot be set multiple times".
  local conf stale=()
  for conf in /etc/pgbackrest/conf.d/*.conf; do
    [[ -f "$conf" && "$(basename "$conf")" != "10-secret.conf" ]] || continue
    if grep -q -E '^[[:space:]]*repo1-s3-key' "$conf"; then stale+=("$conf"); fi
  done
  if [[ ${#stale[@]} -gt 0 ]]; then
    echo "postgres-entrypoint: refusing to start: ${stale[*]} already sets repo1-s3-key, and the secret files are mounted too." >&2
    echo "postgres-entrypoint: the old pgbackrest_conf volume is still mounted on db: remove the pgbackrest_conf (and postgres_conf) mount from the project's own compose or override files, and drop the old volume's repo1-s3-key. Check with: docker compose config | grep -A12 ' db:'" >&2
    exit 1
  fi
  /usr/local/bin/pgbackrest-secret-conf --user postgres
  mkdir -p /etc/postgresql/conf.d
  printf '%s\n' \
    '# Written by postgres-entrypoint.sh at container start (CATALPA_PGBACKREST_SECRET_FILES=1, PGBACKREST_STANZA set).' \
    '# archive_command inherits the container environment: stanza and repository are PGBACKREST_*.' \
    'wal_level = replica' \
    'archive_mode = on' \
    "archive_command = 'pgbackrest archive-push %p'" \
    >/etc/postgresql/conf.d/60-pgbackrest-archive-env.conf
  chmod 644 /etc/postgresql/conf.d/60-pgbackrest-archive-env.conf
}
_pgbackrest_from_env

# The superuser password as a file (#149 slice 7). compose.yaml sets POSTGRES_PASSWORD_FILE and
# mounts the secret there; the stock entrypoint reads the file on EVERY start of `postgres` (even on
# an existing cluster, where the value is then ignored), and dies with a bare "No such file or
# directory" when the file is missing. An empty compose secret source mounts no file at all, so say
# what is wrong instead. Only when the variable is set: the image started some other way
# (POSTGRES_PASSWORD in the environment) is untouched. -s: missing, empty, or whitespace-only (a
# newline-only file would be an empty password) all count as no value.
_check_postgres_password_file() {
  [[ "${1:-}" == 'postgres' ]] || return 0
  [[ -n "${POSTGRES_PASSWORD_FILE:-}" ]] || return 0
  if [[ ! -s "$POSTGRES_PASSWORD_FILE" ]] || [[ -z "$(tr -d '[:space:]' <"$POSTGRES_PASSWORD_FILE")" ]]; then
    echo "postgres-entrypoint: refusing to start: POSTGRES_PASSWORD_FILE=$POSTGRES_PASSWORD_FILE is missing or holds no value." >&2
    echo "postgres-entrypoint: the compose secret postgres_password (source variable POSTGRES_PASSWORD) must be defined and non-empty: export it, put it in the project's root .env, or use \`dk <env>\` credentials (postgres_password)." >&2
    exit 1
  fi
  # POSTGRES_PASSWORD still set next to the file (a project override or env_file that still sets it): the
  # stock entrypoint dies with "Both POSTGRES_PASSWORD and POSTGRES_PASSWORD_FILE are set (but are
  # exclusive)" and db restart-loops, so name the cause and the fix.
  if [[ -n "${POSTGRES_PASSWORD:-}" ]]; then
    echo "postgres-entrypoint: refusing to start: POSTGRES_PASSWORD is set in db's environment next to POSTGRES_PASSWORD_FILE=$POSTGRES_PASSWORD_FILE (the stock entrypoint allows only one)." >&2
    echo "postgres-entrypoint: remove POSTGRES_PASSWORD from the db environment: a project's own compose or override file, or an env_file, still sets it. The password reaches db only as the compose secret postgres_password. Check with: docker compose config | grep -A30 ' db:' | grep POSTGRES_PASSWORD" >&2
    exit 1
  fi
}
_check_postgres_password_file "$@"

# First init with no init scripts: say so once (the cluster then holds only the superuser). The image ships
# no default init; a project adds its own *.sh under /docker-entrypoint-initdb.d.
_notice_no_init_scripts() {
  [[ "${1:-}" == 'postgres' ]] || return 0
  [[ ! -s "${_pgdata}/PG_VERSION" ]] || return 0
  compgen -G '/docker-entrypoint-initdb.d/*.sh' >/dev/null && return 0
  echo "postgres-entrypoint: notice: /docker-entrypoint-initdb.d has no *.sh: the new cluster will hold only the superuser. A project adds its own init scripts there." >&2
}
_notice_no_init_scripts "$@"

# Always use the image postgresql.conf (include_dir + optional host-mounted conf.d).
if [[ "${1:-}" == 'postgres' ]]; then
  shift
  set -- postgres -c "config_file=/etc/postgresql/postgresql.conf" "$@"
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
