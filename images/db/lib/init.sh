# The catalpa db init library, version 1 (docs/DB_INIT_LIBRARY.md). Source it from an init script:
#   . /usr/local/lib/catalpa-db/init.sh
# or call a function from a shell: `catalpa-db create-role app --login --secret-file /run/secrets/app_pw`.
#
# Rules every function follows:
#  - It runs psql over the unix socket as POSTGRES_USER (or POSTGRES_USER_FILE's content, else postgres), as whatever OS user runs it (postgres at
#    init time; root or postgres under `docker exec`).
#  - No value is pasted into SQL. Names reach SQL as psql variables (:"x" identifier, :'x' literal), so a quote or
#    a space in a name is quoted correctly. No shell variable keeps a password, and it is never in argv or an
#    exported variable: file -> `cat` -> psql's own memory (\set) -> the socket.
#  - On failure it prints `catalpa-db: <function>: <what>` to stderr and EXITS (not returns) with 64 usage,
#    65 secret problem, 66 database problem; this also ends the calling script when the call is inside `if` or
#    `||` (a function cannot be "tried"). Do not call one inside $(...): the exit would only end the subshell.
#    The one function meant for `if` is table_exists, which RETURNS 1 for "no" and exits only on a real error.
#    (Same 64/65 meaning as pgbackrest-secret-conf; 66 there is "could not write the output", here "the database
#    refused or does not have it".)
#  - Nothing here touches template1 (the default init refuses it as a database), has a flag for SUPERUSER, or lets a role join a superuser role.
# The library sets no shell options: the calling script sets its own.
CATALPA_DB_INIT_LIB=1

_catalpa_die() { # _catalpa_die CODE FUNCTION MESSAGE
	echo "catalpa-db: $2: $3" >&2
	exit "$1"
}

# The superuser's name: POSTGRES_USER, else the file POSTGRES_USER_FILE names (the stock entrypoint exports the
# variable to init scripts only, so `docker exec` sees the *_FILE form), else postgres.
_catalpa_superuser() {
	local su=${POSTGRES_USER:-}
	if [[ -z "$su" && -n "${POSTGRES_USER_FILE:-}" ]]; then
		su=$(cat "$POSTGRES_USER_FILE") || _catalpa_die 65 superuser "cannot read POSTGRES_USER_FILE=$POSTGRES_USER_FILE"
	fi
	printf '%s' "${su:-postgres}"
}

# Run psql on database $1 (rest: psql args). SQL arrives on stdin. A session preamble keeps statements out of
# the server log (statement, duration, sampled logging) and out of pg_stat_statements, whatever the server's
# settings are (a superuser may set these per session; the last one works whether or not the extension is loaded). The stock
# entrypoint exports the superuser password (PGPASSWORD, POSTGRES_PASSWORD) to init scripts; psql and the
# commands it runs get neither.
_catalpa_psql() {
	local db=$1 dbarg su
	shift
	su=$(_catalpa_superuser) || exit
	# a name with `=` (or that looks like a URI) would be read by psql as a connection string: always pass the
	# database as a quoted dbname=... connection string instead
	dbarg=${db//\\/\\\\}
	dbarg="dbname='${dbarg//\'/\\\'}'"
	{
		printf '%s\n' "SET log_min_error_statement = panic;" "SET log_statement = 'none';" "SET log_min_duration_statement = -1;" \
			"SET log_min_duration_sample = -1;" "SET log_statement_sample_rate = 0;" "SET log_transaction_sample_rate = 0;" \
			"SET pg_stat_statements.track_utility = off;"
		cat
	} | env -u PGPASSWORD -u POSTGRES_PASSWORD -u PGHOST -u PGHOSTADDR -u PGSERVICE -u PGPASSFILE \
		psql -X -q -v ON_ERROR_STOP=1 -v VERBOSITY=terse -U "$su" -d "$dbarg" "$@"
}

# Scalar/boolean query: _catalpa_q DB [psql -v args...] with SQL on stdin; prints the single value.
_catalpa_q() {
	local db=$1
	shift
	_catalpa_psql "$db" -At "$@"
}

# Is a name acceptable? $1 function, $2 what (role/database/...), $3 the name, $4 "role" to refuse pg_*.
_catalpa_check_name() {
	local fn=$1 what=$2 name=$3 kind=${4:-}
	[[ -n "$name" ]] || _catalpa_die 64 "$fn" "empty $what name"
	local bytes
	bytes=$(printf '%s' "$name" | LC_ALL=C wc -c)
	[[ $((bytes)) -le 63 ]] || _catalpa_die 64 "$fn" "$what name is longer than 63 bytes (Postgres would silently truncate it): $name"
	if [[ "$kind" == role && "$name" == pg_* ]]; then
		_catalpa_die 64 "$fn" "role name must not start with pg_ (reserved by Postgres): $name"
	fi
	case "$name" in *$'\n'* | *$'\r'*) _catalpa_die 64 "$fn" "$what name holds a line break" ;; esac
	return 0
}

# --- secrets ---------------------------------------------------------------------------------------------------
# A secret SOURCE is either `file PATH` or `env VAR`. _catalpa_secret_stream writes the raw value to stdout; it
# is only ever piped, never stored in a variable.
_catalpa_secret_stream() { # kind arg
	case "$1" in
	file) cat -- "$2" ;;
	env) printenv -- "$2" ;;
	esac
}

# Validate a secret source; exits 64 (bad path or variable name) or 65 (bad value). $3 function, $4 role label.
_catalpa_validate_secret() { # kind arg fn label
	local kind=$1 arg=$2 fn=$3 label=$4 what
	if [[ "$kind" == file ]]; then
		what="secret file $arg for $label"
		[[ "$arg" =~ ^[A-Za-z0-9_./-]+$ ]] || _catalpa_die 64 "$fn" "secret file path may hold only letters, digits and _ . / - : $arg"
		if [[ ! -e "$arg" ]]; then _catalpa_die 65 "$fn" "$what does not exist"; fi
		if [[ ! -f "$arg" ]]; then _catalpa_die 65 "$fn" "$what is not a regular file (a pipe, /dev/stdin or process substitution would be read up by the check and then be empty); symlinks to files are fine"; fi
		if [[ ! -r "$arg" ]]; then
			_catalpa_die 65 "$fn" "$what is not readable by $(id -un) (uid $(id -u)): a root-only 0400 secret is unreadable here; make it readable by the user the init runs as (postgres)"
		fi
	else
		what="environment variable $arg for $label"
		[[ "$arg" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || _catalpa_die 64 "$fn" "not a variable name: $arg"
		case "$arg" in
		PGPASSWORD | POSTGRES_PASSWORD | PGHOST | PGHOSTADDR | PGSERVICE | PGPASSFILE)
			_catalpa_die 64 "$fn" "$arg cannot be a --password-env source: the library removes it from psql's environment (it is the superuser's or a connection setting), so the password would be read as empty. Use a secret file, or a differently named variable."
			;;
		esac
		if [[ -z "${!arg+x}" ]]; then _catalpa_die 65 "$fn" "$what is not set"; fi
	fi
	# pipefail off in the subshell: early-exiting readers would turn a good check into a SIGPIPE failure. The
	# subshell's status is taken with `|| rc=$?`: a bare `( ... )` ends a caller that runs under set -e.
	local rc=0
	(
		set +o pipefail
		n=$(_catalpa_secret_stream "$kind" "$arg" | tr -d '[:space:]' | wc -c)
		[[ "$n" -gt 0 ]] || exit 10
		n=$(_catalpa_secret_stream "$kind" "$arg" | tr -cd '\r' | wc -c)
		[[ "$n" -eq 0 ]] || exit 11
		n=$(_catalpa_secret_stream "$kind" "$arg" | head -c3 | od -An -tx1 | tr -d ' \n' | grep -c '^efbbbf$')
		[[ "$n" -eq 0 ]] || exit 12
		n=$(_catalpa_secret_stream "$kind" "$arg" | grep -c '')
		[[ "$n" -le 1 ]] || exit 13
		n=$(_catalpa_secret_stream "$kind" "$arg" | tr -cd '\000' | wc -c)
		[[ "$n" -eq 0 ]] || exit 14
		# psql refuses to send bytes that are not UTF-8, AFTER the role has been created
		_catalpa_secret_stream "$kind" "$arg" | iconv -f UTF-8 -t UTF-32 >/dev/null 2>&1 || exit 15
	) || rc=$?
	case $rc in
	0) return 0 ;;
	10) _catalpa_die 65 "$fn" "$what holds no value (empty or only whitespace)" ;;
	11) _catalpa_die 65 "$fn" "$what contains a carriage return (CR): write the secret without Windows line endings" ;;
	12) _catalpa_die 65 "$fn" "$what starts with a byte-order mark (BOM)" ;;
	13) _catalpa_die 65 "$fn" "$what holds more than one line" ;;
	14) _catalpa_die 65 "$fn" "$what contains a NUL byte" ;;
	15) _catalpa_die 65 "$fn" "$what is not valid UTF-8" ;;
	*) _catalpa_die 65 "$fn" "$what could not be checked" ;;
	esac
}

# catalpa_check_secret_file PATH LABEL: checks, returns nothing.
catalpa_check_secret_file() {
	[[ $# -eq 2 ]] || _catalpa_die 64 check_secret_file "usage: catalpa_check_secret_file PATH LABEL"
	_catalpa_validate_secret file "$1" check_secret_file "$2"
}

# --- roles -----------------------------------------------------------------------------------------------------
# catalpa_create_role NAME [--login|--nologin] [--createdb] [--member-of ROLE]...
#                          (--secret-file PATH | --password-env VAR | --no-password)
catalpa_create_role() {
	local fn=create_role name=${1-}
	[[ $# -ge 1 ]] || _catalpa_die 64 "$fn" "usage: create_role NAME [flags] (--secret-file PATH | --password-env VAR | --no-password)"
	shift
	_catalpa_check_name "$fn" role "$name" role
	local login="" createdb=0 members=() kind="" arg="" nopw=0 nsrc=0
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--login) login=LOGIN; shift ;;
		--nologin) login=NOLOGIN; shift ;;
		--createdb) createdb=1; shift ;;
		--member-of) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--member-of needs a role"; members+=("$2"); shift 2 ;;
		--secret-file) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--secret-file needs a path"; kind=file; arg=$2; nsrc=$((nsrc + 1)); shift 2 ;;
		--password-env) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--password-env needs a variable name"; kind=env; arg=$2; nsrc=$((nsrc + 1)); shift 2 ;;
		--no-password) nopw=1; shift ;;
		*) _catalpa_die 64 "$fn" "unknown option: $1" ;;
		esac
	done
	if [[ $nsrc -gt 1 ]]; then _catalpa_die 65 "$fn" "$name: give one password source, not both --secret-file and --password-env"; fi
	if [[ $nsrc -eq 1 && $nopw -eq 1 ]]; then _catalpa_die 64 "$fn" "$name: --no-password with a password source"; fi
	if [[ $nsrc -eq 0 && $nopw -eq 0 ]]; then
		_catalpa_die 64 "$fn" "$name: no password source: give --secret-file PATH or --password-env VAR, or --no-password to say that this role has none on purpose"
	fi
	local m
	for m in ${members[@]+"${members[@]}"}; do _catalpa_check_name "$fn" role "$m"; done
	# validate everything that can be validated BEFORE creating anything: a bad file or a bad --member-of must
	# leave no role behind (least of all a passwordless LOGIN role)
	if [[ $nsrc -eq 1 ]]; then _catalpa_validate_secret "$kind" "$arg" "$fn" "role $name"; fi
	local super
	for m in ${members[@]+"${members[@]}"}; do
		super=$(echo "SELECT rolsuper FROM pg_roles WHERE rolname = :'m';" | _catalpa_q postgres -v "m=$m") || _catalpa_die 66 "$fn" "could not query the database"
		[[ -n "$super" ]] || _catalpa_die 66 "$fn" "--member-of: role does not exist: $m (nothing was created)"
		[[ "$super" != t ]] || _catalpa_die 64 "$fn" "--member-of: $m is a superuser role: membership would let $name SET ROLE to it (nothing was created)"
	done
	if [[ "$kind" == env ]]; then
		echo "catalpa-db: warning: $arg is an environment variable; it stays visible in /proc/<pid>/environ of the container. Move it to a secret file (--secret-file)." >&2
	fi

	local create_kw=${login:-LOGIN} alter="" vars=(-v "n=$name") i=0
	[[ -z "$login" ]] || alter+="ALTER ROLE :\"n\" $login;"$'\n'
	[[ $createdb -eq 0 ]] || alter+="ALTER ROLE :\"n\" CREATEDB;"$'\n'
	for m in ${members[@]+"${members[@]}"}; do
		i=$((i + 1))
		vars+=(-v "m$i=$m")
		alter+="GRANT :\"m$i\" TO :\"n\";"$'\n'
	done
	{
		printf '%s\n' "SELECT format('CREATE ROLE %I $create_kw', :'n') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'n') \\gexec"
		printf '%s' "$alter"
		_catalpa_set_pw_lines "$kind" "$arg"
	} | _catalpa_psql postgres "${vars[@]}" || _catalpa_die 66 "$fn" "the database refused the statements for role $name (see the message above)"
}

# The psql lines that set the password from a secret source (none: no lines). The value stays in psql.
_catalpa_set_pw_lines() { # kind arg
	[[ -n "$1" ]] || return 0
	case "$1" in
	file) printf '%s\n' "\\set pw \`cat -- '$2'\`" ;;
	env) printf '%s\n' "\\set pw \`printenv -- $2\`" ;;
	esac
	# backstop: never send an empty value as a password (an empty string CLEARS it)
	printf '%s\n' "SELECT (:'pw' = '') AS catalpa_empty \\gset" '\if :catalpa_empty' \
		"DO \$\$ BEGIN RAISE EXCEPTION 'catalpa-db: empty password value: refusing to clear the password of the role'; END \$\$;" '\endif'
	printf '%s\n' "ALTER ROLE :\"n\" PASSWORD :'pw';"
}

# catalpa_set_password ROLE (--secret-file PATH | --password-env VAR)
catalpa_set_password() {
	local fn=set_password name=${1-} kind="" arg="" nsrc=0
	[[ $# -ge 1 ]] || _catalpa_die 64 "$fn" "usage: set_password ROLE (--secret-file PATH | --password-env VAR)"
	shift
	_catalpa_check_name "$fn" role "$name"
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--secret-file) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--secret-file needs a path"; kind=file; arg=$2; nsrc=$((nsrc + 1)); shift 2 ;;
		--password-env) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--password-env needs a variable name"; kind=env; arg=$2; nsrc=$((nsrc + 1)); shift 2 ;;
		*) _catalpa_die 64 "$fn" "unknown option: $1" ;;
		esac
	done
	[[ $nsrc -ge 1 ]] || _catalpa_die 64 "$fn" "$name: no password source"
	[[ $nsrc -eq 1 ]] || _catalpa_die 65 "$fn" "$name: give one password source, not both"
	_catalpa_validate_secret "$kind" "$arg" "$fn" "role $name"
	local has
	has=$(echo "SELECT 1 FROM pg_roles WHERE rolname = :'n';" | _catalpa_q postgres -v "n=$name") || _catalpa_die 66 "$fn" "could not query the database"
	[[ "$has" == 1 ]] || _catalpa_die 66 "$fn" "role does not exist: $name"
	if [[ "$kind" == env ]]; then
		echo "catalpa-db: warning: $arg is an environment variable; it stays visible in /proc/<pid>/environ of the container. Move it to a secret file (--secret-file)." >&2
	fi
	_catalpa_set_pw_lines "$kind" "$arg" | _catalpa_psql postgres -v "n=$name" || _catalpa_die 66 "$fn" "the database refused to set the password of $name"
}

# --- databases -------------------------------------------------------------------------------------------------
# catalpa_create_database NAME OWNER [--extensions a,b,c]
catalpa_create_database() {
	local fn=create_database name=${1-} owner=${2-} exts=""
	[[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "usage: create_database NAME OWNER [--extensions a,b,c]"
	shift 2
	_catalpa_check_name "$fn" database "$name"
	_catalpa_check_name "$fn" role "$owner"
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--extensions) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--extensions needs a list"; exts=$2; shift 2 ;;
		*) _catalpa_die 64 "$fn" "unknown option: $1" ;;
		esac
	done
	local has cur e list=()
	has=$(echo "SELECT 1 FROM pg_roles WHERE rolname = :'o';" | _catalpa_q postgres -v "o=$owner") || _catalpa_die 66 "$fn" "could not query the database"
	[[ "$has" == 1 ]] || _catalpa_die 66 "$fn" "owner role does not exist: $owner"
	cur=$(echo "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = :'n';" | _catalpa_q postgres -v "n=$name") || _catalpa_die 66 "$fn" "could not query the database"
	if [[ -n "$cur" && "$cur" != "$owner" ]]; then
		_catalpa_die 66 "$fn" "database $name exists with owner $cur, not $owner (not changed)"
	fi
	if [[ -n "$exts" ]]; then
		# `read` stops at the first line break and would install only what came before it
		[[ "$exts" != *[[:space:]]* ]] || _catalpa_die 64 "$fn" "the extension list must not hold spaces or line breaks"
		IFS=',' read -r -a list <<<"$exts"
		for e in "${list[@]}"; do
			[[ -n "$e" ]] || _catalpa_die 64 "$fn" "empty extension name in --extensions $exts"
			has=$(echo "SELECT 1 FROM pg_available_extensions WHERE name = :'e';" | _catalpa_q postgres -v "e=$e") || _catalpa_die 66 "$fn" "could not query the database"
			[[ "$has" == 1 ]] || _catalpa_die 66 "$fn" "extension '$e' is not available in this image (is this the plain flavour? nothing was created)"
		done
	fi
	printf '%s\n' "SELECT format('CREATE DATABASE %I OWNER %I', :'n', :'o') WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'n') \\gexec" |
		_catalpa_psql postgres -v "n=$name" -v "o=$owner" || _catalpa_die 66 "$fn" "could not create database $name"
	for e in ${list[@]+"${list[@]}"}; do
		echo 'CREATE EXTENSION IF NOT EXISTS :"e";' | _catalpa_psql "$name" -v "e=$e" || _catalpa_die 66 "$fn" "could not create extension $e in $name"
	done
}

# --- grants ----------------------------------------------------------------------------------------------------
# catalpa_grant_app_all DB ROLE
catalpa_grant_app_all() {
	local fn=grant_app_all db=${1-} role=${2-}
	[[ $# -eq 2 ]] || _catalpa_die 64 "$fn" "usage: grant_app_all DB ROLE"
	_catalpa_check_name "$fn" database "$db"
	_catalpa_check_name "$fn" role "$role"
	_catalpa_psql "$db" -v "db=$db" -v "r=$role" <<'SQL' || _catalpa_die 66 "$fn" "could not grant on $db to $role"
GRANT ALL PRIVILEGES ON DATABASE :"db" TO :"r";
GRANT ALL ON SCHEMA public TO :"r";
GRANT ALL ON ALL TABLES IN SCHEMA public TO :"r";
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO :"r";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO :"r";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO :"r";
SQL
}

# catalpa_grant_readonly DB --owner OWNER --to ROLE [--if-role-exists]
catalpa_grant_readonly() {
	local fn=grant_readonly db=${1-} owner="" to="" ifexists=0
	[[ $# -ge 1 ]] || _catalpa_die 64 "$fn" "usage: grant_readonly DB --owner OWNER --to ROLE [--if-role-exists]"
	shift
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--owner) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--owner needs a role"; owner=$2; shift 2 ;;
		--to) [[ $# -ge 2 ]] || _catalpa_die 64 "$fn" "--to needs a role"; to=$2; shift 2 ;;
		--if-role-exists) ifexists=1; shift ;;
		*) _catalpa_die 64 "$fn" "unknown option: $1" ;;
		esac
	done
	_catalpa_check_name "$fn" database "$db"
	_catalpa_check_name "$fn" role "$owner"
	_catalpa_check_name "$fn" role "$to"
	local has
	has=$(echo "SELECT 1 FROM pg_roles WHERE rolname = :'r';" | _catalpa_q postgres -v "r=$to") || _catalpa_die 66 "$fn" "could not query the database"
	if [[ "$has" != 1 ]]; then
		if [[ $ifexists -eq 1 ]]; then
			echo "catalpa-db: $fn: skipping: role $to does not exist" >&2
			return 0
		fi
		_catalpa_die 66 "$fn" "role does not exist: $to"
	fi
	_catalpa_psql "$db" -v "db=$db" -v "owner=$owner" -v "to=$to" <<'SQL' || _catalpa_die 66 "$fn" "could not grant read access on $db to $to"
GRANT CONNECT ON DATABASE :"db" TO :"to";
GRANT USAGE ON SCHEMA public TO :"to";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public GRANT SELECT ON TABLES TO :"to";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"to";
SQL
}

# --- escape hatches --------------------------------------------------------------------------------------------
# catalpa_psql DB: SQL on stdin, as the superuser over the socket, with the same guards as the other functions.
catalpa_psql() {
	[[ $# -eq 1 ]] || _catalpa_die 64 psql "usage: psql DB   (SQL on stdin)"
	_catalpa_check_name psql database "$1"
	_catalpa_psql "$1" || exit 66
}

# catalpa_table_exists DB TABLE: exit 0 yes, 1 no (66 if the database cannot be queried). In schema public.
catalpa_table_exists() {
	local fn=table_exists r
	[[ $# -eq 2 ]] || _catalpa_die 64 "$fn" "usage: table_exists DB TABLE"
	_catalpa_check_name "$fn" database "$1"
	r=$(echo "SELECT to_regclass(format('%I.%I', 'public', :'t')) IS NOT NULL;" | _catalpa_q "$1" -v "t=$2") || _catalpa_die 66 "$fn" "could not query database $1"
	[[ "$r" == t ]]
}

# catalpa_describe: read-only catalog summary, sorted, no password hashes. For diffing two inits.
catalpa_describe() {
	local fn=describe db
	echo "== roles"
	_catalpa_q postgres <<'SQL' || _catalpa_die 66 "$fn" "could not read roles"
SELECT r.rolname || ' super=' || r.rolsuper || ' login=' || r.rolcanlogin || ' createdb=' || r.rolcreatedb
  || ' createrole=' || r.rolcreaterole || ' inherit=' || r.rolinherit || ' replication=' || r.rolreplication
  || ' member_of=' || coalesce((SELECT string_agg(g.rolname, ',' ORDER BY g.rolname)
       FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid WHERE m.member = r.oid), '')
FROM pg_roles r WHERE r.rolname NOT LIKE 'pg\_%' ORDER BY r.rolname;
SQL
	echo "== databases"
	_catalpa_q postgres <<'SQL' || _catalpa_die 66 "$fn" "could not read databases"
SELECT d.datname || ' owner=' || pg_get_userbyid(d.datdba) || ' encoding=' || pg_encoding_to_char(d.encoding)
  || ' collate=' || d.datcollate || ' ctype=' || d.datctype
  || ' acl=' || coalesce((SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(d.datacl) a), '')
FROM pg_database d WHERE NOT d.datistemplate AND d.datallowconn ORDER BY d.datname;
SQL
	local dbs
	dbs=$(_catalpa_q postgres <<<"SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn ORDER BY datname;") || _catalpa_die 66 "$fn" "could not list databases"
	while IFS= read -r db; do
		[[ -n "$db" ]] || continue
		echo "== database $db"
		_catalpa_q "$db" <<'SQL' || _catalpa_die 66 "$fn" "could not describe database $db"
SELECT 'extension ' || e.extname || ' owner=' || pg_get_userbyid(e.extowner) FROM pg_extension e
UNION ALL
SELECT 'schema ' || n.nspname || ' owner=' || pg_get_userbyid(n.nspowner) || ' acl='
  || coalesce((SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(n.nspacl) a), '')
  FROM pg_namespace n WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
UNION ALL
SELECT 'default_acl for=' || pg_get_userbyid(d.defaclrole) || ' schema=' || coalesce(n.nspname, '*') || ' type=' || d.defaclobjtype::text
  || ' acl=' || coalesce((SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(d.defaclacl) a), '')
  FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
UNION ALL
SELECT 'relation ' || n.nspname || '.' || c.relname || ' kind=' || c.relkind::text || ' owner=' || pg_get_userbyid(c.relowner)
  || ' acl=' || coalesce((SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(c.relacl) a), '')
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema' AND c.relkind IN ('r', 'v', 'm', 'f', 'p', 'S')
ORDER BY 1;
SQL
	done <<<"$dbs"
}

# --- the opt-in default init (CATALPA_DB_SETUP) ----------------------------------------------------------------
# /docker-entrypoint-initdb.d/10-catalpa-setup.sh calls _catalpa_setup_run; the entrypoint calls
# _catalpa_setup_check before initdb, so that a wrong setting or secret leaves the data volume empty;
# `catalpa-db setup-grants` calls catalpa_setup_grants. The variables are in docs/DB_INIT_LIBRARY.md.

# Read the settings into _cs_* and check the mode and every name. Needs no server and reads no secret.
_catalpa_setup_load() {
	local fn=setup r d su default_db
	_cs_mode=${CATALPA_DB_SETUP:-}
	case "$_cs_mode" in
	owner | grant-all) ;;
	'') _catalpa_die 64 "$fn" "CATALPA_DB_SETUP is not set (owner or grant-all)" ;;
	*) _catalpa_die 64 "$fn" "CATALPA_DB_SETUP must be owner or grant-all, not '$_cs_mode'" ;;
	esac
	_cs_app_db=${DJANGO_APP_DB:-${DJANGO_DB:-}}
	_cs_app_user=${DJANGO_APP_DB_USER:-${DJANGO_DB_USER:-}}
	[[ -n "$_cs_app_db" ]] || _catalpa_die 64 "$fn" "no app database name: set DJANGO_APP_DB or DJANGO_DB"
	[[ -n "$_cs_app_user" ]] || _catalpa_die 64 "$fn" "no app role name: set DJANGO_APP_DB_USER or DJANGO_DB_USER"
	_cs_mb_db=${METABASE_DB:-} _cs_mb_user=""
	if [[ -n "$_cs_mb_db" ]]; then
		_cs_mb_user=${METABASE_DB_USER:-}
		[[ -n "$_cs_mb_user" ]] || _catalpa_die 64 "$fn" "METABASE_DB is set but METABASE_DB_USER is not"
	fi
	_cs_zabbix=""
	[[ -z "${ZABBIX_PASSWORD_FILE:-}" ]] || _cs_zabbix=zabbix
	_cs_cross=0
	case "${CATALPA_DB_CROSS_READ:-}" in
	'' | 0) ;;
	1)
		[[ -n "$_cs_mb_db" ]] || _catalpa_die 64 "$fn" "CATALPA_DB_CROSS_READ=1 needs a second database: METABASE_DB is not set"
		_cs_cross=1
		;;
	*) _catalpa_die 64 "$fn" "CATALPA_DB_CROSS_READ must be 1, 0 or unset, not '$CATALPA_DB_CROSS_READ'" ;;
	esac

	# the superuser and the database the stock entrypoint creates for it, before it has read any *_FILE
	su=$(_catalpa_superuser) || exit
	default_db=${POSTGRES_DB:-}
	if [[ -z "$default_db" && -n "${POSTGRES_DB_FILE:-}" ]]; then default_db=$(cat "$POSTGRES_DB_FILE"); fi
	default_db=${default_db:-$su}

	for r in "$_cs_app_user" ${_cs_mb_user:+"$_cs_mb_user"}; do
		_catalpa_check_name "$fn" role "$r" role
		case "$r" in
		public | none) _catalpa_die 64 "$fn" "role name '$r' is reserved by Postgres" ;;
		"$su" | postgres) _catalpa_die 64 "$fn" "role '$r' is the superuser: an app needs a role of its own" ;;
		esac
	done
	for d in "$_cs_app_db" ${_cs_mb_db:+"$_cs_mb_db"}; do
		_catalpa_check_name "$fn" database "$d"
		case "$d" in
		postgres | template0 | template1 | "$default_db")
			_catalpa_die 64 "$fn" "database '$d' cannot be an app database: postgres, template0, template1 and POSTGRES_DB are the server's own (leave POSTGRES_DB unset or set it to postgres)"
			;;
		esac
	done
	[[ "$_cs_app_db" != "$_cs_mb_db" ]] || _catalpa_die 64 "$fn" "the app and Metabase databases must differ"
	if [[ "$_cs_app_user" == "$_cs_mb_user" || "$_cs_app_user" == "$_cs_zabbix" || (-n "$_cs_zabbix" && "$_cs_mb_user" == "$_cs_zabbix") ]]; then
		_catalpa_die 64 "$fn" "the app, Metabase and zabbix roles must differ"
	fi
}

# Every extension in CATALPA_DB_EXTENSIONS is in the image, and what it requires is listed before it.
_catalpa_setup_check_extensions() {
	local fn=setup e need dir seen=" plpgsql " list=()
	[[ -n "${CATALPA_DB_EXTENSIONS:-}" ]] || return 0
	dir="/usr/share/postgresql/${PG_MAJOR}/extension"
	[[ "$CATALPA_DB_EXTENSIONS" != *[[:space:]]* ]] ||
		_catalpa_die 64 "$fn" "CATALPA_DB_EXTENSIONS must be a comma list without spaces or line breaks (a YAML block scalar adds one)"
	IFS=',' read -r -a list <<<"$CATALPA_DB_EXTENSIONS"
	for e in "${list[@]}"; do
		[[ "$e" =~ ^[A-Za-z0-9_-]+$ ]] || _catalpa_die 64 "$fn" "bad extension name '$e' in CATALPA_DB_EXTENSIONS (a comma list without spaces)"
		[[ -f "$dir/$e.control" ]] || _catalpa_die 66 "$fn" "extension '$e' is not available in this image (is this the plain flavour?)"
		for need in $(sed -n "s/^requires[[:space:]]*=[[:space:]]*'\([^']*\)'.*/\1/p" "$dir/$e.control" | tr ',' ' '); do
			[[ "$seen" == *" $need "* ]] || _catalpa_die 66 "$fn" "extension '$e' needs '$need': list '$need' before it in CATALPA_DB_EXTENSIONS"
		done
		seen+="$e "
	done
}

_catalpa_setup_password_file() { # ROLE PATH VARIABLE-NAMES
	[[ -n "$2" ]] || _catalpa_die 65 setup "no password file for role $1: set $3 (the default init takes passwords from files only)"
	_catalpa_validate_secret file "$2" setup "role $1"
}

# Everything that can be checked without a server: run before anything is created.
_catalpa_setup_check() {
	_catalpa_setup_load
	_cs_app_pw=${DJANGO_APP_DB_PASSWORD_FILE:-${DJANGO_DB_PASSWORD_FILE:-}}
	_catalpa_setup_password_file "$_cs_app_user" "$_cs_app_pw" "DJANGO_APP_DB_PASSWORD_FILE or DJANGO_DB_PASSWORD_FILE"
	if [[ -n "$_cs_mb_db" ]]; then
		_catalpa_setup_password_file "$_cs_mb_user" "${METABASE_DB_PASSWORD_FILE:-}" METABASE_DB_PASSWORD_FILE
	fi
	if [[ -n "$_cs_zabbix" ]]; then
		_catalpa_setup_password_file "$_cs_zabbix" "$ZABBIX_PASSWORD_FILE" ZABBIX_PASSWORD_FILE
	fi
	_catalpa_setup_check_extensions
}

_catalpa_setup_run() {
	_catalpa_setup_check
	local exts=()
	[[ -z "${CATALPA_DB_EXTENSIONS:-}" ]] || exts=(--extensions "$CATALPA_DB_EXTENSIONS")
	catalpa_create_role "$_cs_app_user" --login --secret-file "$_cs_app_pw"
	catalpa_create_database "$_cs_app_db" "$_cs_app_user" ${exts[@]+"${exts[@]}"}
	if [[ -n "$_cs_mb_db" ]]; then
		catalpa_create_role "$_cs_mb_user" --login --secret-file "$METABASE_DB_PASSWORD_FILE"
		catalpa_create_database "$_cs_mb_db" "$_cs_mb_user"
	fi
	if [[ -n "$_cs_zabbix" ]]; then
		catalpa_create_role "$_cs_zabbix" --login --member-of pg_monitor --secret-file "$ZABBIX_PASSWORD_FILE"
	fi
	catalpa_setup_grants
}

# catalpa_setup_grants: re-apply the grants of CATALPA_DB_SETUP (after a dump restore). Creates nothing and reads
# no password. Every role and database must exist; all are checked before the first grant.
catalpa_setup_grants() {
	local fn=setup_grants r d owner has
	[[ $# -eq 0 ]] || _catalpa_die 64 "$fn" "usage: setup_grants   (it reads the CATALPA_DB_SETUP variables)"
	_catalpa_setup_load
	for r in "$_cs_app_user" ${_cs_mb_user:+"$_cs_mb_user"} ${_cs_zabbix:+"$_cs_zabbix"}; do
		has=$(echo "SELECT 1 FROM pg_roles WHERE rolname = :'r';" | _catalpa_q postgres -v "r=$r") || _catalpa_die 66 "$fn" "could not query the database"
		[[ "$has" == 1 ]] || _catalpa_die 66 "$fn" "role does not exist: $r (nothing was granted)"
	done
	local pairs=("$_cs_app_db" "$_cs_app_user")
	[[ -z "$_cs_mb_db" ]] || pairs+=("$_cs_mb_db" "$_cs_mb_user")
	local i
	for ((i = 0; i < ${#pairs[@]}; i += 2)); do
		d=${pairs[i]}
		owner=$(echo "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = :'n';" | _catalpa_q postgres -v "n=$d") || _catalpa_die 66 "$fn" "could not query the database"
		[[ -n "$owner" ]] || _catalpa_die 66 "$fn" "database does not exist: $d (nothing was granted)"
		[[ "$owner" == "${pairs[i + 1]}" ]] || echo "catalpa-db: $fn: warning: database $d is owned by $owner, not ${pairs[i + 1]}; ownership is not changed" >&2
	done
	if [[ "$_cs_mode" == grant-all ]]; then
		for ((i = 0; i < ${#pairs[@]}; i += 2)); do catalpa_grant_app_all "${pairs[i]}" "${pairs[i + 1]}"; done
	fi
	if [[ "$_cs_cross" == 1 ]]; then
		catalpa_grant_readonly "$_cs_app_db" --owner "$_cs_app_user" --to "$_cs_mb_user"
		catalpa_grant_readonly "$_cs_mb_db" --owner "$_cs_mb_user" --to "$_cs_app_user"
	fi
	if [[ -n "$_cs_zabbix" ]]; then
		for ((i = 0; i < ${#pairs[@]}; i += 2)); do
			catalpa_grant_readonly "${pairs[i]}" --owner "${pairs[i + 1]}" --to "$_cs_zabbix"
		done
	fi
}
