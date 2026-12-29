#!/usr/bin/env bash
set -euo pipefail

# A command that starts with a flag is a postgres command (compose `command: ["-c", "name=value"]`): the stock
# entrypoint prepends `postgres` itself, so do it here first, or every step below that asks for `postgres` is
# skipped while the stock entrypoint still initialises the cluster.
if [[ "${1:-}" == -* ]]; then
  set -- postgres "$@"
fi
# A request for help or the version starts no server: hand it straight on (postgres accepts --version only as
# its first argument, so it must not get -c config_file=... in front of it).
if [[ "${1:-}" == 'postgres' ]]; then
  for _arg in "$@"; do
    case "$_arg" in
    '-?' | --help | --describe-config | -V | --version) exec /usr/local/bin/docker-entrypoint.sh "$@" ;;
    esac
  done
fi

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
	# PGDATA at or inside the legacy path (e.g. PGDATA=/var/lib/postgresql/data/pgdata, the PG 17 style): the
	# cluster is where its project put it, there is nothing to move, and the steps below would treat its parent
	# as a stale tree and delete it.
	[[ "${pgdata}/" != "${_legacy}/"* ]] || return 0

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
# A NEW cluster has no PGDATA yet: its first start gets hba_file on the command line instead (at the end).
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
# Does NOTHING (no helper call, no drop-in) unless the literal marker
# CATALPA_PGBACKREST_SECRET_FILES=1 is set (silent when it is unset or 0; a warning for any other value). The project's compose file sets it for db; it keeps the image inert
# when it is started some other way (by hand, an older compose file) with a stanza in its environment.
# BERO_PGBACKREST_SECRET_FILES=1 is accepted as a DEPRECATED alias (with a warning) for one contract version
# and is removed in contract 2; when CATALPA_ is set (non-empty) it decides and the alias is ignored. The marker
# is not in the PGBACKREST_ namespace (pgBackRest warns about unknown PGBACKREST_* variables), and
# PGBACKREST_STANZA alone is not enough to start writing config.
#   marker unset                    -> strict no-op (the image behaves as before)
#   marker set, no PGBACKREST_STANZA -> no archiving, no conf, no error, one notice line (an env without backups)
#   marker set + stanza, not root    -> refuses to start (the helper needs root)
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
  # Which variable decides: CATALPA_ if it is set (non-empty), else the BERO_ alias. Only the literal 1 enables;
  # 0 is off and silent; anything else is off and says so (true/yes would otherwise be a silent no-op).
  local marker="" value=""
  if [[ -n "${CATALPA_PGBACKREST_SECRET_FILES:-}" ]]; then
    marker=CATALPA_PGBACKREST_SECRET_FILES value="${CATALPA_PGBACKREST_SECRET_FILES}"
  elif [[ -n "${BERO_PGBACKREST_SECRET_FILES:-}" ]]; then
    marker=BERO_PGBACKREST_SECRET_FILES value="${BERO_PGBACKREST_SECRET_FILES}"
  else
    return 0
  fi
  if [[ "$value" != "1" ]]; then
    [[ "$value" == "0" ]] || echo "postgres-entrypoint: warning: ${marker}=${value} is ignored: only the literal 1 enables the pgBackRest secret-files step (0 disables it)." >&2
    return 0
  fi
  if [[ "$marker" == BERO_PGBACKREST_SECRET_FILES ]]; then
    echo "postgres-entrypoint: warning: BERO_PGBACKREST_SECRET_FILES=1 is a deprecated alias and will stop working in db image contract 2: set CATALPA_PGBACKREST_SECRET_FILES=1 instead." >&2
  fi
  if [[ -z "${PGBACKREST_STANZA:-}" ]]; then
    echo "postgres-entrypoint: notice: ${marker}=1 but PGBACKREST_STANZA is not set: no backups are configured (no archiving, no pgBackRest conf written)." >&2
    return 0
  fi
  # The helper needs root (it writes a 0600 file and drops to postgres with gosu). A container started as
  # another user (compose `user: postgres`) cannot run it: say so rather than fail on a permission error.
  if [[ "$(id -u)" != 0 ]]; then
    echo "postgres-entrypoint: refusing to start: ${marker}=1 and PGBACKREST_STANZA is set, but this container runs as uid $(id -u) and the secret-files step needs root (the helper pgbackrest-secret-conf writes the 0600 conf and drops to postgres with gosu)." >&2
    echo "postgres-entrypoint: run db as root (remove \`user:\` from the compose service; the stock entrypoint drops to postgres), or unset ${marker} and PGBACKREST_STANZA to run without backups." >&2
    exit 1
  fi
  local key_file="/run/secrets/pgbackrest_s3_key" secret_file="/run/secrets/pgbackrest_s3_key_secret"
  local f
  for f in "$key_file" "$secret_file"; do
    if [[ ! -s "$f" ]]; then
      echo "postgres-entrypoint: refusing to start: ${marker}=1 and PGBACKREST_STANZA is set, but secret file $f is missing or empty." >&2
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
    "# Written by postgres-entrypoint.sh at container start (${marker}=1, PGBACKREST_STANZA set)." \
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

# The opt-in default init (10-catalpa-setup.sh): check its settings and secrets HERE, before initdb. A failure
# inside an init script leaves a non-empty volume that the next start skips; a failure here creates nothing.
# As postgres, the user the init runs as, so that a secret only root can read is found now.
_default_init=/docker-entrypoint-initdb.d/10-catalpa-setup.sh
_check_db_setup() {
  [[ "${1:-}" == 'postgres' && -n "${CATALPA_DB_SETUP:-}" ]] || return 0
  [[ ! -s "${_pgdata}/PG_VERSION" ]] || return 0
  if [[ ! -f "$_default_init" ]]; then
    echo "postgres-entrypoint: refusing to start: CATALPA_DB_SETUP is set but $_default_init is not there: something is mounted over /docker-entrypoint-initdb.d. Add your scripts to the directory (COPY them in an image), or unset CATALPA_DB_SETUP." >&2
    exit 64
  fi
  local as=()
  [[ "$(id -u)" != 0 ]] || as=(gosu postgres)
  # the stock entrypoint reads these *_FILE variables as root: so does this, a root-only file included
  local names=()
  [[ -n "${POSTGRES_USER:-}" || -z "${POSTGRES_USER_FILE:-}" ]] || names+=("POSTGRES_USER=$(cat "$POSTGRES_USER_FILE")")
  [[ -n "${POSTGRES_DB:-}" || -z "${POSTGRES_DB_FILE:-}" ]] || names+=("POSTGRES_DB=$(cat "$POSTGRES_DB_FILE")")
  local rc=0
  ${as[@]+"${as[@]}"} env ${names[@]+"${names[@]}"} bash -euo pipefail -c '. /usr/local/lib/catalpa-db/init.sh; _catalpa_setup_check' || rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "postgres-entrypoint: refusing to start: the CATALPA_DB_SETUP settings above are not usable. Nothing was created: fix them and start again." >&2
    exit "$rc"
  fi
}
_check_db_setup "$@"

# First init with no init scripts: say so once (the cluster then holds only the superuser). The image's own
# 10-catalpa-setup.sh counts only when CATALPA_DB_SETUP is set; otherwise it does nothing. A project adds its own
# under /docker-entrypoint-initdb.d. The stock entrypoint runs *.sh, *.sql, *.sql.gz, *.sql.xz and *.sql.zst,
# so any of them counts.
_notice_no_init_scripts() {
  [[ "${1:-}" == 'postgres' ]] || return 0
  [[ ! -s "${_pgdata}/PG_VERSION" ]] || return 0
  [[ -z "${CATALPA_DB_SETUP:-}" ]] || return 0
  local f
  for f in /docker-entrypoint-initdb.d/*.sh /docker-entrypoint-initdb.d/*.sql*; do
    [[ -e "$f" && "$f" != "$_default_init" ]] && return 0
  done
  echo "postgres-entrypoint: notice: /docker-entrypoint-initdb.d has no init scripts (*.sh, *.sql, *.sql.gz) and CATALPA_DB_SETUP is not set: the new cluster will hold only the superuser. Set CATALPA_DB_SETUP, or add init scripts there." >&2
}
_notice_no_init_scripts "$@"

# With CATALPA_DB_SETUP, a project script that runs before 10-catalpa-setup.sh finds no app role or database.
# Name such scripts: "after 10-" is not enough (in this locale 100-seed.sh and 10_b.sh sort before it). The same
# glob, in the same locale, as the stock entrypoint's loop.
_warn_scripts_before_default_init() {
  [[ "${1:-}" == 'postgres' && -n "${CATALPA_DB_SETUP:-}" ]] || return 0
  [[ ! -s "${_pgdata}/PG_VERSION" ]] || return 0
  local f
  for f in /docker-entrypoint-initdb.d/*; do
    [[ "$f" != "$_default_init" ]] || return 0
    case "$f" in
    *.sh | *.sql | *.sql.gz | *.sql.xz | *.sql.zst)
      echo "postgres-entrypoint: warning: $f runs BEFORE the default init (10-catalpa-setup.sh): the roles and databases of CATALPA_DB_SETUP do not exist yet. A script that needs them takes a 20- to 99- prefix." >&2
      ;;
    esac
  done
}
_warn_scripts_before_default_init "$@"

# Always use the image postgresql.conf (include_dir + optional host-mounted conf.d).
# First start of a new cluster: initdb writes its own pg_hba.conf and there is nothing to sync into yet, so
# point the server at the image's file. The stock entrypoint passes these arguments to both the temporary
# init server and the server that follows. It does not depend on an init script, which a directory mounted
# over /docker-entrypoint-initdb.d would hide. Before "$@", so a project's own `-c hba_file=` still wins.
if [[ "${1:-}" == 'postgres' ]]; then
  shift
  _first_start_hba=()
  [[ -s "${_pgdata}/PG_VERSION" ]] || _first_start_hba=(-c "hba_file=/etc/postgresql/pg_hba.conf")
  set -- postgres -c "config_file=/etc/postgresql/postgresql.conf" ${_first_start_hba[@]+"${_first_start_hba[@]}"} "$@"
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
