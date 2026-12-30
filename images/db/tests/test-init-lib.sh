#!/usr/bin/env bash
# Local test of the catalpa db init library (images/db/lib/init.sh, docs/DB_INIT_LIBRARY.md): every function, the
# refusals and their exit codes (64 usage, 65 secret, 66 database), idempotence, the three example init scripts
# and the opt-in default init (CATALPA_DB_SETUP) against golden `describe` output, and the secret checks (no secret in a process environment, in argv, or in the
# server log). Needs Docker and network for the build. CI runs it (.github/workflows/db-image.yml). From the repo root:
#   bash images/db/tests/test-init-lib.sh                 # PG 18 on the pinned digest
#   PG_MAJOR=17 bash images/db/tests/test-init-lib.sh     # PG 17
#   UPDATE_GOLDEN=1 bash images/db/tests/test-init-lib.sh # rewrite tests/golden/*.describe (review the diff!)
# Cases 15-17 each include a PLANTED sentinel run that has to be seen: it proves the check can fail.
# TEST_IMAGE=<ref> tests an existing image instead of building one (the release workflow tests the image it pushes).
# Uses `docker build` and `docker run` only (no compose); dummy values only. Everything it creates is removed on exit.
# Dummy secrets only; a sentinel is a recognisable string the checks look for.
set -uo pipefail

here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
# shellcheck disable=SC1091
. "$src/bases.env"
PG_MAJOR=${PG_MAJOR:-18}
if [[ -z ${BASE_DIGEST:-} ]]; then
	var="BASE_DIGEST_${PG_MAJOR}"
	BASE_DIGEST=${!var:-}
fi
[[ -n $BASE_DIGEST ]] || { echo "no base digest for PG_MAJOR=$PG_MAJOR (set BASE_DIGEST)"; exit 2; }
UPDATE_GOLDEN=${UPDATE_GOLDEN:-}

id=$$
prefix="catalpainit${id}"
image="${prefix}:t"
# TEST_IMAGE=<ref>: test that exact, already built image (the release workflow's) instead of building one here.
if [[ -n ${TEST_IMAGE:-} ]]; then image=$TEST_IMAGE; built_here=0; else built_here=1; fi
work=$(mktemp -d)
pass=0
fail=0

cleanup() {
	docker ps -aq --filter "name=${prefix}-" | xargs -r docker rm -f -v >/dev/null 2>&1 || true
	docker volume ls -q --filter "name=${prefix}-" | xargs -r docker volume rm -f >/dev/null 2>&1 || true
	[[ $built_here -eq 0 ]] || docker image rm -f "$image" >/dev/null 2>&1 || true
	rm -rf "$work"
}
trap cleanup EXIT

ok() { pass=$((pass + 1)); echo "  ok   $1"; }
bad() { fail=$((fail + 1)); echo "  FAIL $1"; }
expect() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got [$2], expected [$3])"; fi; }
expect_has() { if grep -q -F -e "$2" <<<"$3"; then ok "$1"; else bad "$1 (missing [$2] in [${3:0:300}])"; fi; }
expect_not() { if grep -q -F -e "$2" <<<"$3"; then bad "$1 (found [$2])"; else ok "$1"; fi; }

echo "== build the image (PG $PG_MAJOR)"
if [[ $built_here -eq 1 ]]; then docker build -q -t "$image" --build-arg "PG_MAJOR=$PG_MAJOR" --build-arg "BASE_DIGEST=$BASE_DIGEST" "$src" >/dev/null || { echo "build failed"; exit 2; }; fi

mkdir -p "$work/su" "$work/probe"
printf '%s' "superpw-${id}" >"$work/su/postgres_password"
chmod 0644 "$work/su/postgres_password"
cat >"$work/probe/sampler.sh" <<'SAMPLER'
#!/bin/sh
# sampler.sh SENTFILE OUT STOPFILE (run as root: it must see the environment of root-run calls too): until STOPFILE
# exists, repeatedly grep every /proc/<pid>/environ and /proc/<pid>/cmdline for the sentinel in SENTFILE.
# Writes "readable-environs environ-hits samples cmdline-hits max-copies" (max-copies: the most variables
# holding the sentinel in any ONE process environment; 1 is the container's own variable, 2 is a second copy).
sent=$1; out=$2; stop=$3
le=0; lc=0; mx=0; n=0
while [ ! -e "$stop" ]; do
	n=$((n+1))
	# environ: NUL-separated records, so -z -c counts the VARIABLES in each process that contain the sentinel
	for line in $(grep -a -z -c -s -F -f "$sent" /proc/[0-9]*/environ 2>/dev/null); do
		cnt=${line##*:}
		[ "$cnt" -gt 0 ] && le=$((le+1))
		[ "$cnt" -gt "$mx" ] && mx=$cnt
	done
	for hit in $(grep -a -l -s -F -f "$sent" /proc/[0-9]*/cmdline 2>/dev/null); do lc=$((lc+1)); done
done
rd=0; for f in /proc/[0-9]*/environ; do [ -r "$f" ] && rd=$((rd+1)); done
echo "$rd $le $n $lc $mx" >"$out"
SAMPLER
chmod 0755 "$work/probe/sampler.sh"

start() { # start NAME [docker run args]
	local name="${prefix}-$1"
	shift
	docker run -d --name "$name" "$@" "$image" >/dev/null 2>&1
	echo "$name"
}
ready() {
	local i
	for i in $(seq 1 90); do
		docker exec "$1" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null && return 0
		[[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == true ]] || return 1
		sleep 1
	done
	return 1
}
exited() { # prints the exit code once stopped
	local i
	for i in $(seq 1 90); do
		[[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == false ]] && { docker inspect -f '{{.State.ExitCode}}' "$1"; return; }
		sleep 1
	done
	echo running
}

C=$(start main -v "$work/su:/run/secrets:ro" -v "$work/probe:/probe:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e "ENVPW=envsecret-${id}")
ready "$C" || { echo "main container did not start"; docker logs "$C" 2>&1 | tail -5; exit 2; }
ip=$(docker exec "$C" hostname -i | awk '{print $1}')

lib() { docker exec -u postgres "$C" catalpa-db "$@"; }
libroot() { docker exec "$C" catalpa-db "$@"; }
sq() { docker exec -u postgres "$C" psql -X -At -U postgres -d "${2:-postgres}" -c "$1" 2>&1; }
put() { printf '%s' "$2" | docker exec -i "$C" sh -c "cat >'$1' && chmod ${3:-0644} '$1'"; }
login_ok() { [[ "$(docker exec -e "PGPASSWORD=$2" "$C" psql -X -At -h "$ip" -U "$1" -d "${3:-postgres}" -c 'select 1' 2>/dev/null)" == 1 ]] && echo yes || echo no; }
# run CMD...: sets $out (stdout+stderr) and $rc
run() { out=$("$@" 2>&1); rc=$?; }
role_exists() { sq "select count(*) from pg_roles where rolname = \$q\$$1\$q\$"; }

echo "== 0: the library is in the image"
expect "catalpa-db --version" "$(lib --version)" 1
expect "library file is root-owned 0644" "$(docker exec "$C" stat -c '%a %U' /usr/local/lib/catalpa-db/init.sh)" "644 root"
expect_has "label io.catalpa.db.init-lib=1" '"io.catalpa.db.init-lib":"1"' "$(docker inspect -f '{{json .Config.Labels}}' "$image")"
run lib no-such-function
expect "unknown function exits 64" "$rc" 64

echo "== 1: a password with ' \" \$ \\ space and a backtick"
pw1="p'a\"s\$s\\w x\`b"
put /tmp/s1 "$pw1"
run lib create-role r1 --login --secret-file /tmp/s1
expect "create_role r1 succeeds" "$rc" 0
expect "r1 logs in with that password over scram (TCP)" "$(login_ok r1 "$pw1")" yes
expect "a wrong password does not" "$(login_ok r1 "${pw1}x")" no

echo "== 2: secret files that are refused (65), nothing created"
put /tmp/s2cr $'abc\r'
put /tmp/s2bom $'\xef\xbb\xbfabc'
put /tmp/s2nl $'\n'
put /tmp/s2empty ''
put /tmp/s2ws $'  \t '
put /tmp/s2multi $'line1\nline2'
put /tmp/s2latin1 $'p\xe9ss'
printf 'pa\0ss' | docker exec -i "$C" sh -c 'cat >/tmp/s2nul && chmod 0644 /tmp/s2nul'
for f in s2cr s2bom s2nl s2empty s2ws s2multi s2latin1 s2nul; do
	run lib create-role "rbad_$f" --login --secret-file "/tmp/$f"
	expect "$f: exit 65" "$rc" 65
	expect_has "$f: names the file" "/tmp/$f" "$out"
	expect_has "$f: names the role" "rbad_$f" "$out"
	expect "$f: role not created" "$(role_exists "rbad_$f")" 0
done

echo "== 3: missing and unreadable files (65)"
run lib create-role r3 --login --secret-file /tmp/does-not-exist
expect "missing: exit 65" "$rc" 65
put /tmp/utf8 $'p\xc3\xa9ss-\xe2\x82\xac'
run lib create-role r3u --login --secret-file /tmp/utf8
expect "a UTF-8 password (non-ASCII) is accepted" "$rc" 0
expect "... and logs in" "$(login_ok r3u $'p\xc3\xa9ss-\xe2\x82\xac')" yes
put /tmp/rootonly rootsecret 0400
run lib create-role r3 --login --secret-file /tmp/rootonly
expect "root-only 0400 as postgres: exit 65" "$rc" 65
expect_has "says a root-only secret is unreadable here" "root-only 0400 secret is unreadable" "$out"
run libroot create-role r3 --login --secret-file /tmp/rootonly
expect "the same file as root (docker exec default user): works" "$rc" 0

echo "== 4: password sources"
run lib create-role r4 --login --secret-file /tmp/s1 --password-env ENVPW
expect "both sources: exit 65" "$rc" 65
run lib create-role r4 --login
expect "no source for a login role: exit 64" "$rc" 64
expect "no role created by the refusals" "$(role_exists r4)" 0
run lib create-role r4 --login --no-password
expect "--no-password: ok" "$rc" 0
expect "--no-password: the role has no password" "$(sq "select rolpassword is null from pg_authid where rolname='r4'")" t
run lib create-role "r4 x" --login --secret-file "/tmp/a b"
expect "a secret path with a space: exit 64" "$rc" 64
run lib create-role r4e --login --password-env ENVPW
expect "--password-env: ok" "$rc" 0
expect_has "--password-env prints the /proc warning" "stays visible in /proc" "$out"
expect "--password-env: the login works" "$(login_ok r4e "envsecret-${id}")" yes

echo "== 5: re-run, then with a changed file"
put /tmp/s5 "first-$id"
run lib create-role r5 --login --createdb --secret-file /tmp/s5
expect "create" "$rc" 0
run lib create-role r5 --secret-file /tmp/s5
expect "re-run without flags: no error" "$rc" 0
expect "flags not given are left alone (createdb kept)" "$(sq "select rolcreatedb and rolcanlogin from pg_roles where rolname='r5'")" t
put /tmp/s5 "second-$id"
run lib create-role r5 --secret-file /tmp/s5
expect "changed file: ok" "$rc" 0
expect "the new password works" "$(login_ok r5 "second-$id")" yes
expect "the old password fails" "$(login_ok r5 "first-$id")" no

echo "== 6: a role that already exists (made by hand with CREATEDB)"
sq "create role r6 createdb" >/dev/null
put /tmp/s6 "six-$id"
run lib create-role r6 --secret-file /tmp/s6
expect "not an error" "$rc" 0
expect "CREATEDB kept; login not added unless asked (flags not given are left alone)" "$(sq "select rolcreatedb::text||rolcanlogin::text from pg_roles where rolname='r6'")" truefalse
run lib create-role r6 --login --secret-file /tmp/s6
expect "--login turns it on" "$(sq "select rolcanlogin from pg_roles where rolname='r6'")" t

echo "== 7: create_database twice, and with another owner"
run lib create-role o7 --login --no-password
run lib create-role o7b --login --no-password
run lib create-database d7 o7
expect "create" "$rc" 0
run lib create-database d7 o7
expect "twice: ok" "$rc" 0
run lib create-database d7 o7b
expect "other owner: exit 66" "$rc" 66
expect_has "names both owners" "o7b" "$out"
expect_has "names both owners (current)" "o7" "$out"
expect "owner not changed" "$(sq "select pg_get_userbyid(datdba) from pg_database where datname='d7'")" o7

echo "== 8: extensions (plain flavour has no PostGIS)"
run lib create-database d8 o7 --extensions pg_trgm,tablefunc
expect "available extensions: ok" "$rc" 0
expect "owned by postgres" "$(sq "select string_agg(pg_get_userbyid(extowner),',') from pg_extension where extname in ('pg_trgm','tablefunc')" d8)" postgres,postgres
run lib create-database d8b o7 --extensions pg_trgm,postgis
expect "postgis on the plain image: exit 66" "$rc" 66
expect_has "names postgis" "postgis" "$out"
expect "nothing is created on a refused extension (database absent)" "$(sq "select count(*) from pg_database where datname='d8b'")" 0

echo "== 9: owner role missing"
run lib create-database d9 nobody9
expect "exit 66" "$rc" 66
expect "database not created" "$(sq "select count(*) from pg_database where datname='d9'")" 0

echo "== 10: grant_readonly"
run lib create-role o10 --login --no-password
run lib create-role r10 --login --no-password
run lib create-database d10 o10
o10() { docker exec -u postgres "$C" psql -X -At -U o10 -d d10 -c "$1" 2>&1; }
r10() { docker exec -u postgres "$C" psql -X -At -U r10 -d d10 -c "$1" 2>&1; }
o10 "create table t_before(i int); insert into t_before values (1)" >/dev/null
run lib grant-readonly d10 --owner o10 --to r10
expect "grant_readonly: ok" "$rc" 0
o10 "create table t_after(i int); insert into t_after values (2); create view v_after as select * from t_after; create materialized view mv_after as select * from t_after; create table t_serial(i serial); insert into t_serial default values" >/dev/null
sq "create table t_other(i int); insert into t_other values (3)" d10 >/dev/null
expect "reader selects a table that existed before" "$(r10 'select i from t_before')" 1
expect "reader selects a table created after by the owner" "$(r10 'select i from t_after')" 2
expect "reader selects a view created after" "$(r10 'select i from v_after')" 2
expect "reader selects a materialized view created after" "$(r10 'select i from mv_after')" 2
expect_has "reader cannot insert" "permission denied" "$(r10 'insert into t_after values (9)')"
expect_has "a table created by another role is NOT covered (documented)" "permission denied" "$(r10 'select i from t_other')"

echo "== 11: grant_readonly to a role that does not exist"
run lib grant-readonly d10 --owner o10 --to ghost
expect "exit 66" "$rc" 66
run lib grant-readonly d10 --owner o10 --to ghost --if-role-exists
expect "--if-role-exists: exit 0" "$rc" 0
expect_has "--if-role-exists: says it skipped" "skipping: role ghost does not exist" "$out"

echo "== 12: grant_app_all"
run lib create-role a12 --login --no-password
run lib create-role o12 --login --no-password
run lib create-database d12 o12
sq "create table t12pre(id serial primary key, v text); insert into t12pre(v) values ('pre')" d12 >/dev/null
for n in 1 2; do
	run lib grant-app-all d12 a12
	expect "grant_app_all run $n: ok" "$rc" 0
done
a12() { docker exec -u postgres "$C" psql -X -At -U a12 -d d12 -c "$1" 2>&1; }
expect "the app role creates a table in public" "$(a12 'create table made_by_app(i int); select 1')" "CREATE TABLE
1"
expect "a table postgres made BEFORE the call: app reads it" "$(a12 'select v from t12pre')" pre
expect "... and writes it, using its existing sequence" "$(a12 "insert into t12pre(v) values ('p2') returning id")" "2
INSERT 0 1"
sq "create table t12(id serial primary key, v text); insert into t12(v) values ('x')" d12 >/dev/null
expect "table created later by postgres: app reads it" "$(a12 'select v from t12')" x
expect "... and writes it, using the sequence" "$(a12 "insert into t12(v) values ('y') returning id")" "2
INSERT 0 1"

echo "== 13: names"
run lib create-role "" --login --no-password
expect "empty role name: exit 64" "$rc" 64
run lib create-role pg_x --login --no-password
expect "pg_ prefix: exit 64" "$rc" 64
run lib create-database "" o7
expect "empty database name: exit 64" "$rc" 64
q13='my role"q'
run lib create-role "$q13" --login --no-password
expect "a role named with a space and a quote: ok" "$rc" 0
expect "... exactly that name" "$(sq "select count(*) from pg_roles where rolname = \$q\$my role\"q\$q\$")" 1
run lib create-database 'my db"q' "$q13"
expect "a database named with a space and a quote: ok" "$rc" 0
expect "... exactly that name" "$(sq "select count(*) from pg_database where datname = \$q\$my db\"q\$q\$")" 1
long=$(printf 'x%.0s' $(seq 1 70))
run lib create-role "$long" --login --no-password
expect "a name over 63 bytes (PG would truncate it): exit 64" "$rc" 64

echo "== set_password, table_exists, psql, check_secret_file"
run lib create-role sp --login --no-password
put /tmp/sp "setpw-$id"
run lib set-password sp --secret-file /tmp/sp
expect "set_password: ok" "$rc" 0
expect "set_password: the login works" "$(login_ok sp "setpw-$id")" yes
run lib set-password nobody-here --secret-file /tmp/sp
expect "set_password for a missing role: exit 66" "$rc" 66
run lib table-exists d10 t_before
expect "table_exists: yes is exit 0" "$rc" 0
run lib table-exists d10 no_such_table
expect "table_exists: no is exit 1" "$rc" 1
run lib table-exists no_such_db t
expect "table_exists on a missing database: exit 66 (not 1)" "$rc" 66
expect "psql: reads SQL on stdin" "$(echo 'select 41+1' | docker exec -i -u postgres "$C" catalpa-db psql postgres)" "$(printf ' ?column? \n----------\n       42\n(1 row)\n')"
run lib check-secret-file /tmp/s1 label1
expect "check_secret_file: good file, exit 0, prints nothing" "$rc$out" 0
run lib check-secret-file /tmp/s2cr label2
expect "check_secret_file: CR, exit 65" "$rc" 65
expect_has "check_secret_file: names the label" "label2" "$out"

echo "== 14: describe"
d1=$(lib describe 2>&1)
lib create-role r5 --secret-file /tmp/s5 >/dev/null 2>&1
lib create-database d7 o7 >/dev/null 2>&1
d2=$(lib describe 2>&1)
expect "describe is identical before and after a re-run" "$d1" "$d2"
run lib describe
expect "describe exits 0" "$rc" 0
expect_has "describe goes into a database (extensions of d8)" "extension pg_trgm owner=postgres" "$d1"
expect_has "describe shows default ACLs (d12)" "default_acl for=postgres schema=public type=r" "$d1"
expect_has "describe shows a relation's ACL (d10)" "relation public.t_before kind=r owner=o10" "$d1"
expect_not "describe prints no error" "ERROR" "$d1"
expect_has "describe lists a role" "r5" "$d1"
expect_has "describe lists a database owner" "d7" "$d1"
expect_not "describe carries no password hash" "SCRAM-SHA-256" "$d1"
expect_not "describe carries no password" "second-$id" "$d1"

echo "== 15/16: no secret in any process environment or argv, during and after calls"
sent15="SENTINEL15pw${id}zz"
put /tmp/sent15 "$sent15"
printf '%s' "envsecret-${id}" | docker exec -i "$C" sh -c 'cat >/tmp/sentenv && chmod 644 /tmp/sentenv'
# Two samplers, one per OS user: a process environment is only readable by the same user (the container has no
# CAP_SYS_PTRACE), so a root sampler is blind to calls made as postgres and the other way round. Results are
# kept per sampler (rdR leR smR lcR mxR for root; rdP ... for postgres) so one blind sampler cannot pass for two.
sample() { # sample SENTFILE CALLS(file|env) PLANT(none|env|argv|copy)
	local sentfile=$1 calls=$2 plant=$3 i val
	docker exec "$C" rm -f /tmp/stop /tmp/sample.root /tmp/sample.pg
	docker exec -d "$C" sh /probe/sampler.sh "$sentfile" /tmp/sample.root /tmp/stop
	docker exec -d -u postgres "$C" sh /probe/sampler.sh "$sentfile" /tmp/sample.pg /tmp/stop
	val=$(docker exec "$C" cat "$sentfile")
	case $plant in
	env) docker exec -d -e "PLANTED=$val" "$C" sleep 25; docker exec -d -u postgres -e "PLANTED=$val" "$C" sleep 25 ;;
	copy) docker exec -d -e "LEAKED_COPY=$val" "$C" sleep 25; docker exec -d -u postgres -e "LEAKED_COPY=$val" "$C" sleep 25 ;;
	argv) docker exec -d "$C" sh -c 'sleep 25' "$val" ;;
	esac
	sleep 1
	for i in $(seq 1 15); do
		if [[ $calls == file ]]; then
			lib create-role r15 --login --secret-file /tmp/sent15 >/dev/null 2>&1
			libroot set-password r15 --secret-file /tmp/sent15 >/dev/null 2>&1
		else
			lib create-role r15e --login --password-env ENVPW >/dev/null 2>&1
			libroot set-password r15e --password-env ENVPW >/dev/null 2>&1
		fi
	done
	docker exec "$C" touch /tmp/stop
	for i in $(seq 1 30); do docker exec "$C" test -s /tmp/sample.root && docker exec "$C" test -s /tmp/sample.pg && break; sleep 1; done
	read -r rdR leR smR lcR mxR < <(docker exec "$C" cat /tmp/sample.root)
	read -r rdP leP smP lcP mxP < <(docker exec "$C" cat /tmp/sample.pg)
}
sample /tmp/sent15 file none
if [[ ${rdR:-0} -ge 3 ]]; then ok "root sampler could read $rdR process environments, $smR samples"; else bad "root sampler could read only ${rdR:-?} environments"; fi
if [[ ${rdP:-0} -ge 3 ]]; then ok "postgres sampler could read $rdP process environments, $smP samples"; else bad "postgres sampler could read only ${rdP:-?} environments"; fi
expect "the secret is in no process environment while the library runs (root sampler)" "${leR:-?}" 0
expect "the secret is in no process environment while the library runs (postgres sampler)" "${leP:-?}" 0
expect "the secret is in no process argv while the library runs" "$(( ${lcR:-1} + ${lcP:-1} ))" 0
expect "login with that secret works (the calls did their job)" "$(login_ok r15 "$sent15")" yes
# the scanners must be able to fail: a planted sentinel has to be seen, by EACH sampler
sample /tmp/sent15 file env
if [[ ${leR:-0} -ge 1 ]]; then ok "PLANTED in an environment: the root sampler sees it ($leR hits)"; else bad "PLANTED in an environment: the root sampler saw nothing"; fi
if [[ ${leP:-0} -ge 1 ]]; then ok "PLANTED in an environment: the postgres sampler sees it ($leP hits)"; else bad "PLANTED in an environment: the postgres sampler saw nothing"; fi
sample /tmp/sent15 file argv
if [[ ${lcR:-0} -ge 1 ]]; then ok "PLANTED in argv: the root sampler sees it ($lcR hits)"; else bad "PLANTED in argv: the root sampler saw nothing"; fi
if [[ ${lcP:-0} -ge 1 ]]; then ok "PLANTED in argv: the postgres sampler sees it ($lcP hits)"; else bad "PLANTED in argv: the postgres sampler saw nothing"; fi
echo "== 15c: --password-env: the variable is the project's own; the library adds no second copy and no argv"
sample /tmp/sentenv env none
if [[ ${mxR:-0} -ge 1 ]]; then ok "root sampler saw the container's own copy (max $mxR in one process)"; else bad "root sampler never saw the variable (max ${mxR:-?})"; fi
if [[ ${mxP:-0} -ge 1 ]]; then ok "postgres sampler saw the container's own copy (max $mxP in one process)"; else bad "postgres sampler never saw the variable (max ${mxP:-?})"; fi
expect "no process holds the variable twice (root sampler)" "$([[ ${mxR:-0} -le 1 ]] && echo yes)" yes
expect "no process holds the variable twice (postgres sampler)" "$([[ ${mxP:-0} -le 1 ]] && echo yes)" yes
expect "the value is in no argv" "$(( ${lcR:-1} + ${lcP:-1} ))" 0
expect "the role made with --password-env logs in" "$(login_ok r15e "envsecret-${id}")" yes
sample /tmp/sentenv env copy
if [[ ${mxR:-0} -ge 2 ]]; then ok "PLANTED second copy: the root sampler sees it (max $mxR)"; else bad "PLANTED second copy: the root sampler saw max ${mxR:-?}"; fi
if [[ ${mxP:-0} -ge 2 ]]; then ok "PLANTED second copy: the postgres sampler sees it (max $mxP)"; else bad "PLANTED second copy: the postgres sampler saw max ${mxP:-?}"; fi

echo "== 15b: the same at init time (the library called from an init script, sampled from inside it)"
mkdir -p "$work/init15b"
cat >"$work/init15b/01.sh" <<'EOS'
#!/usr/bin/env bash
set -euo pipefail
. /usr/local/lib/catalpa-db/init.sh
printf '%s' "$ENVPW" >/tmp/sentenv
sh /probe/sampler.sh /tmp/sentenv /tmp/sample.out /tmp/stopi &
sp=$!
sleep 1
if [ "${USE_LIB:-}" = 1 ]; then
	for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do catalpa_create_role renv --login --password-env ENVPW 2>/dev/null; done
fi
if [ "${PLANT:-}" = 1 ]; then env LEAKED_COPY="$ENVPW" sleep 3; fi
sleep 1
touch /tmp/stopi
wait "$sp"
env | cut -d= -f1 | sort >/tmp/script-env-names
echo '\! env' | catalpa_psql postgres | cut -d= -f1 | sort >/tmp/psql-env-names
EOS
chmod 0755 "$work/init15b/01.sh"
init15() { # init15 NAME [extra -e ...]: container with the init script; waits until ready
	local c
	c=$(start "15$1" -v "$work/su:/run/secrets:ro" -v "$work/probe:/probe:ro" -v "$work/init15b:/docker-entrypoint-initdb.d:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e "ENVPW=envsecret-${id}" "${@:2}")
	ready "$c" || bad "init container $1 starts"
	I15=$c
}
init15 a -e USE_LIB=1; cA=$I15
init15 b; cB=$I15
init15 p -e USE_LIB=1 -e PLANT=1; cP=$I15
mx_of() { docker exec "$1" cut -d' ' -f5 /tmp/sample.out; }
nA=$(mx_of "$cA"); nB=$(mx_of "$cB"); nP=$(mx_of "$cP")
if [[ ${nB:-0} -ge 1 ]]; then ok "baseline: the variable is in the environments by the test's own doing (max $nB per process)"; else bad "baseline found no copy (scan broken)"; fi
expect "with 15 library calls at init: no process holds a second copy" "$nA" "$nB"
if [[ ${nP:-0} -ge 2 ]]; then ok "PLANTED second copy at init: seen (max $nP)"; else bad "PLANTED second copy at init: saw max ${nP:-?}"; fi
expect "the role made with --password-env exists" "$(docker exec -u postgres "$cA" psql -X -At -U postgres -c "select count(*) from pg_roles where rolname='renv'")" 1
# the stock entrypoint hands the superuser password to init scripts; psql (and what it runs) must not get it
expect_has "baseline: the init script's own environment has POSTGRES_PASSWORD (stock entrypoint)" "POSTGRES_PASSWORD" "$(docker exec "$cA" cat /tmp/script-env-names)"
expect_has "baseline: ... and PGPASSWORD" "PGPASSWORD" "$(docker exec "$cA" cat /tmp/script-env-names)"
if [[ $(docker exec "$cA" sh -c 'wc -l </tmp/psql-env-names') -ge 3 ]]; then ok "psql's own environment was captured"; else bad "psql's environment capture is empty"; fi
expect_not "psql run by the library has no POSTGRES_PASSWORD" "POSTGRES_PASSWORD" "$(docker exec "$cA" cat /tmp/psql-env-names)"
expect_not "psql run by the library has no PGPASSWORD" "PGPASSWORD" "$(docker exec "$cA" cat /tmp/psql-env-names)"
docker rm -f -v "$cA" "$cB" "$cP" >/dev/null 2>&1

echo "== 17: no secret in the server log or container output"
sent17="SENTINEL17pw${id}zz"
put /tmp/sent17 "$sent17"
put /tmp/conf-log "log_statement = 'all'
log_min_duration_statement = 0
log_min_error_statement = error
log_min_duration_sample = 0
log_statement_sample_rate = 1
log_transaction_sample_rate = 1"
docker exec "$C" sh -c 'cp /tmp/conf-log /etc/postgresql/conf.d/99-log.conf && chown postgres /etc/postgresql/conf.d/99-log.conf'
sq "select pg_reload_conf()" >/dev/null
sleep 1
expect "the server is logging every statement now (the check can see statements)" "$(sq 'show log_statement')" all
sq "select 'marker-17-visible'" >/dev/null
expect_has "baseline: a plain statement shows up in the log" "marker-17-visible" "$(docker logs "$C" 2>&1)"
lib create-role r17 --login --secret-file /tmp/sent17 >/dev/null 2>&1
lib set-password r17 --secret-file /tmp/sent17 >/dev/null 2>&1
expect "success path: the secret is not in docker logs" "$(docker logs "$C" 2>&1 | grep -c -F "$sent17")" 0
lib create-role r17e --login --password-env ENVPW >/dev/null 2>&1
expect "--password-env path: the value is not in docker logs" "$(docker logs "$C" 2>&1 | grep -c -F "envsecret-${id}")" 0
# sampled statement logging alone (statement/duration logging off server-wide, sampling at 100%)
put /tmp/conf-log2 "log_statement = 'none'
log_min_duration_statement = -1
log_min_duration_sample = 0
log_statement_sample_rate = 1
log_transaction_sample_rate = 1"
docker exec "$C" sh -c 'cp /tmp/conf-log2 /etc/postgresql/conf.d/99-log.conf'
sq "select pg_reload_conf()" >/dev/null; sleep 1
sq "select 'marker-17-sampled'" >/dev/null
expect_has "baseline: sampled logging shows a plain statement" "marker-17-sampled" "$(docker logs "$C" 2>&1)"
lib set-password r17 --secret-file /tmp/sent17 >/dev/null 2>&1
expect "sampled logging: the secret is not in docker logs" "$(docker logs "$C" 2>&1 | grep -c -F "$sent17")" 0
docker exec "$C" sh -c 'cp /tmp/conf-log /etc/postgresql/conf.d/99-log.conf'
sq "select pg_reload_conf()" >/dev/null; sleep 1
# a failing statement: every statement is refused by the server, the password statement included
sq "alter database postgres set default_transaction_read_only = on" >/dev/null
run lib set-password r17 --secret-file /tmp/sent17
expect "failure path: set_password fails with 66" "$rc" 66
expect_not "failure path: the secret is not in the command's output" "$sent17" "$out"
docker exec -u postgres "$C" psql -X -At -U postgres -d postgres -c "set default_transaction_read_only = off" -c "alter database postgres reset default_transaction_read_only" >/dev/null 2>&1
expect "the read-only setting is gone again" "$(sq 'show default_transaction_read_only')" off
expect "failure path: the secret is not in docker logs" "$(docker logs "$C" 2>&1 | grep -c -F "$sent17")" 0
if [[ $(docker logs "$C" 2>&1 | grep -c 'read-only transaction') -ge 1 ]]; then ok "failure path really hit the server (read-only error in the log)"; else bad "failure path never reached the server"; fi
expect_has "failure path really hit the server (error reached the output)" "read-only" "$out"
# the check can fail: a statement that carries the sentinel under the same logging IS found
docker exec -u postgres "$C" psql -X -At -U postgres -d postgres -c "select '$sent17'" >/dev/null 2>&1
if [[ $(docker logs "$C" 2>&1 | grep -c -F "$sent17") -ge 1 ]]; then ok "PLANTED in a logged statement: the log check sees it"; else bad "PLANTED in a logged statement: the log check saw nothing"; fi
docker exec "$C" rm -f /etc/postgresql/conf.d/99-log.conf
sq "select pg_reload_conf()" >/dev/null

echo "== 17b: pg_stat_statements does not keep the password statement"
sent17b="SENTINEL17bpw${id}zz"
mkdir -p "$work/pss" && printf '%s' "$sent17b" >"$work/pss/sent" && chmod 0644 "$work/pss/sent"
cs=${prefix}-pss
docker run -d --name "$cs" -v "$work/su:/run/secrets:ro" -v "$work/pss:/pss:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password "$image" postgres -c shared_preload_libraries=pg_stat_statements >/dev/null 2>&1
ready "$cs" || bad "pg_stat_statements container starts"
docker exec -u postgres "$cs" psql -X -At -U postgres -c 'create extension pg_stat_statements' >/dev/null 2>&1
docker exec -u postgres "$cs" catalpa-db create-role r17b --login --secret-file /pss/sent >/dev/null 2>&1
docker exec -u postgres "$cs" catalpa-db set-password r17b --secret-file /pss/sent >/dev/null 2>&1
pss_count() { docker exec -u postgres "$cs" psql -X -At -U postgres -c "select count(*) from pg_stat_statements where query like '%${1}%'" 2>&1; }
docker exec -u postgres "$cs" psql -X -At -U postgres -c "select 1 /* $sent17b */" >/dev/null 2>&1
if [[ $(pss_count "$sent17b") -ge 1 ]]; then ok "PLANTED: pg_stat_statements shows a statement carrying the sentinel (in a comment: constants are normalised away)"; else bad "PLANTED: pg_stat_statements saw nothing (check is blind)"; fi
expect "the library's ALTER ROLE ... PASSWORD is not in pg_stat_statements" "$(pss_count 'ALTER ROLE')" 0
docker rm -f -v "$cs" >/dev/null 2>&1

echo "== 18: the three example init scripts on an empty volume, describe against golden files"
secrets_for() { # secrets_for DIR: password files for the examples
	mkdir -p "$1"
	for n in postgres_password django_db_password metabase_db_password monitor_password; do printf '%s' "pw-$n-fixed" >"$1/$n"; done
	chmod 0644 "$1"/*
}
secrets_for "$work/ex"
run_example() { # run_example NAME FILE [extra -e args...]
	local name=$1 file=$2 d="$work/init-$1"
	shift 2
	mkdir -p "$d" && cp "$src/examples/$file" "$d/01-init.sh"
	local c
	c=$(start "ex-$name" -v "$work/ex:/run/secrets:ro" -v "$d:/docker-entrypoint-initdb.d:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password \
		-e DJANGO_DB_USER=dj -e DJANGO_DB=djdb -e METABASE_DB_USER=mb -e METABASE_DB=mbdb "$@")
	ready "$c" || { bad "example $name starts"; docker logs "$c" 2>&1 | tail -5 | sed 's/^/      /'; }
	RX=$c
}
golden() { # golden NAME CONTAINER
	local want="$here/golden/$1.describe" got
	got=$(docker exec -u postgres "$2" catalpa-db describe 2>&1)
	if [[ -n $UPDATE_GOLDEN ]]; then printf '%s\n' "$got" >"$want"; ok "$1: golden file written"; return; fi
	if [[ "$got" == "$(cat "$want")" ]]; then ok "$1: describe matches the golden file"; else bad "$1: describe differs from tests/golden/$1.describe"; diff <(echo "$got") "$want" | head -20 | sed 's/^/      /'; fi
}
run_example owner owner-model.sh; cx=$RX; golden owner-model "$cx"
expect "owner-model: Django role logs in with its secret" "$(docker exec -e PGPASSWORD=pw-django_db_password-fixed "$cx" psql -X -At -h "$(docker exec "$cx" hostname -i | awk '{print $1}')" -U dj -d djdb -c 'select 1' 2>/dev/null)" 1
docker rm -f -v "$cx" >/dev/null 2>&1
run_example grant "grant-all.sh" -e DJANGO_APP_DB_USER=app -e DJANGO_APP_DB=appdb -e DJANGO_APP_DB_PASSWORD=apppw-fixed; cx=$RX; golden grant-all "$cx"
docker rm -f -v "$cx" >/dev/null 2>&1
run_example cross cross-db.sh; cx=$RX; golden cross-db "$cx"
docker rm -f -v "$cx" >/dev/null 2>&1

echo "== 19: an init-time failure aborts the init and the container"
mkdir -p "$work/init19" "$work/s19"
printf '%s' good19 >"$work/s19/good"
printf '%s' postgres19 >"$work/s19/postgres_password"
chmod 0644 "$work"/s19/*
cat >"$work/init19/01.sh" <<'EOS'
#!/usr/bin/env bash
set -euo pipefail
. /usr/local/lib/catalpa-db/init.sh
catalpa_create_role ok19 --login --secret-file /run/secrets/good
catalpa_create_role bad19 --login --secret-file /run/secrets/missing
echo CATALPA-TEST-INIT-CONTINUED
EOS
chmod 0755 "$work/init19/01.sh"
c=$(start 19 -v "$work/s19:/run/secrets:ro" -v "$work/init19:/docker-entrypoint-initdb.d:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
ec=$(exited "$c")
expect "the container exits non-zero" "$([[ $ec != 0 && $ec != running ]] && echo yes)" yes
expect_has "the log names the failing function and file" "catalpa-db: create_role" "$(docker logs "$c" 2>&1)"
expect_not "the script did not continue past the failure" "CATALPA-TEST-INIT-CONTINUED" "$(docker logs "$c" 2>&1)"
# a restart does NOT redo or flag the failed init: the cluster is initialised, comes up, and lacks the role
docker start "$c" >/dev/null 2>&1
ready "$c" || bad "restart after a failed init comes up"
expect_has "restart: the stock entrypoint skips initialisation" "Skipping initialization" "$(docker logs "$c" 2>&1)"
expect "restart: the role after the failure is missing (remove the volume and start again)" "$(docker exec -u postgres "$c" psql -X -At -U postgres -c "select count(*) from pg_roles where rolname='bad19'" 2>&1)" 0
docker rm -f -v "$c" >/dev/null 2>&1
# baseline: the same script without the failing call does print the marker (so the check above can see it)
mkdir -p "$work/init19ok"
grep -v bad19 "$work/init19/01.sh" >"$work/init19ok/01.sh"; chmod 0755 "$work/init19ok/01.sh"
c=$(start 19ok -v "$work/s19:/run/secrets:ro" -v "$work/init19ok:/docker-entrypoint-initdb.d:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
ready "$c" || bad "baseline init starts"
expect_has "baseline: without the failing call the script continues and the marker is in the log" "CATALPA-TEST-INIT-CONTINUED" "$(docker logs "$c" 2>&1)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== 20: the same calls as root (docker exec default) and in a --user postgres container"
cu=$(start nonroot --user postgres -v "$work/su:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
ready "$cu" || bad "non-root container starts"
docker exec -i "$cu" sh -c 'cat >/tmp/p && chmod 644 /tmp/p' <<<"nonrootpw"
run docker exec "$cu" catalpa-db create-role nr --login --secret-file /tmp/p
expect "create_role in a --user postgres container" "$rc" 0
run docker exec "$cu" catalpa-db create-database nrdb nr --extensions pg_trgm
expect "create_database in a --user postgres container" "$rc" 0
run docker exec "$cu" catalpa-db grant-app-all nrdb nr
expect "grant_app_all in a --user postgres container" "$rc" 0
expect_has "describe lists it" "nrdb" "$(docker exec "$cu" catalpa-db describe 2>&1)"
docker rm -f -v "$cu" >/dev/null 2>&1
run libroot create-role rootcall --login --no-password
expect "create_role via docker exec as root" "$rc" 0
run libroot create-database rootdb rootcall
expect "create_database via docker exec as root" "$rc" 0
run libroot grant-readonly rootdb --owner rootcall --to r10
expect "grant_readonly via docker exec as root" "$rc" 0

echo "== 21: from a sourced script under set -euo pipefail, a bad secret exits 65 with a message (not silently with 10-13)"
for f in s2cr s2bom s2nl s2empty s2ws s2multi; do
	run docker exec -u postgres "$C" bash -c 'set -euo pipefail; . /usr/local/lib/catalpa-db/init.sh; catalpa_create_role "$1" --login --secret-file "$2"; echo AFTER-THE-CALL' _ "e21_$f" "/tmp/$f"
	expect "$f under set -e: exit 65" "$rc" 65
	expect_has "$f under set -e: a message names the function" "catalpa-db: create_role" "$out"
	expect_not "$f under set -e: the script stopped" "AFTER-THE-CALL" "$out"
done
run docker exec -u postgres "$C" bash -c 'set -euo pipefail; . /usr/local/lib/catalpa-db/init.sh; catalpa_check_secret_file /tmp/s2cr lbl'
expect "check_secret_file under set -e: exit 65" "$rc" 65

echo "== 21b: --password-env names the library strips from psql are refused (they would CLEAR the password)"
put /tmp/s21 "orig21-$id"
lib create-role r21 --login --secret-file /tmp/s21 >/dev/null 2>&1
for v in POSTGRES_PASSWORD PGPASSWORD PGHOST; do
	run docker exec -u postgres -e "$v=zzz-21" "$C" catalpa-db set-password r21 --password-env "$v"
	expect "set_password --password-env $v: exit 64" "$rc" 64
	run docker exec -u postgres -e "$v=zzz-21" "$C" catalpa-db create-role r21 --login --password-env "$v"
	expect "create_role --password-env $v: exit 64" "$rc" 64
	expect "the old password still works after $v" "$(login_ok r21 "orig21-$id")" yes
done

echo "== 21c: a secret file must be a regular file (a pipe would be consumed by the check, then read empty)"
run bash -c "printf 'pipe-secret' | docker exec -i -u postgres '$C' catalpa-db set-password r21 --secret-file /dev/stdin"
expect "/dev/stdin: exit 65" "$rc" 65
expect_has "/dev/stdin: says it is not a regular file" "not a regular file" "$out"
run bash -c "printf 'pipe-secret' | docker exec -i -u postgres '$C' catalpa-db create-role r21 --login --secret-file /dev/fd/0"
expect "/dev/fd/0: exit 65" "$rc" 65
expect "the old password still works after the pipe attempts" "$(login_ok r21 "orig21-$id")" yes
docker exec "$C" ln -sf /tmp/s21 /tmp/s21link
run lib create-role r21 --login --secret-file /tmp/s21link
expect "a symlink to a regular file works (like /run/secrets)" "$rc" 0

echo "== 21d: backstop: an empty value is never sent as a password"
run docker exec -u postgres "$C" bash -c '. /usr/local/lib/catalpa-db/init.sh; _catalpa_validate_secret() { :; }; catalpa_set_password r21 --password-env SURELY_UNSET_VAR'
if [[ $rc -ne 0 ]]; then ok "set_password with validation bypassed and an empty value fails (exit $rc)"; else bad "empty value accepted"; fi
expect_has "the backstop says why" "empty password" "$out"
expect "the old password still works" "$(login_ok r21 "orig21-$id")" yes

echo "== 21e: names"
run lib create-role "$(printf 'é%.0s' $(seq 1 40))" --login --no-password
expect "40 x é (80 bytes) is refused: names count bytes" "$rc" 64
run lib create-role ok21 --login --no-password --member-of postgres
expect "--member-of a superuser role: exit 64" "$rc" 64
expect "... and no role was left behind" "$(role_exists ok21)" 0
run lib create-role ok21b --login --no-password --member-of no_such_role_21
expect "--member-of a missing role: exit 66" "$rc" 66
expect "... and no passwordless LOGIN role was left behind" "$(role_exists ok21b)" 0
run lib create-database 'we=ird' o7
expect "a database named with '=': ok (passed as a quoted dbname)" "$rc" 0
expect "describe still works with such a database present" "$(lib describe >/dev/null 2>&1; echo $?)" 0
expect_has "... and lists it" "we=ird" "$(lib describe 2>&1)"
run lib create-database 'postgresql://x' o7
expect "a database named like a URI: ok" "$rc" 0
expect "describe works with that too" "$(lib describe >/dev/null 2>&1; echo $?)" 0

echo "== 22: the opt-in default init (CATALPA_DB_SETUP)"
expect_has "label io.catalpa.db.setup=1" '"io.catalpa.db.setup":"1"' "$(docker inspect -f '{{json .Config.Labels}}' "$image")"
mkdir -p "$work/s22"
for n in postgres_password app mb zabbix; do printf '%s' "pw22-$n" >"$work/s22/$n"; done
: >"$work/s22/empty"
printf 'crlf\r\n' >"$work/s22/crlf"
printf 'p\351ss' >"$work/s22/latin1"
printf boss >"$work/s22/superuser"
chmod 0644 "$work"/s22/*
# the settings every case starts from (bero's shape, plus extensions); a later -e of the same name wins
base22=(-v "$work/s22:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
app22=(-e DJANGO_DB=djdb -e DJANGO_DB_USER=dj -e DJANGO_DB_PASSWORD_FILE=/run/secrets/app)
full22=("${app22[@]}" -e METABASE_DB=mbdb -e METABASE_DB_USER=mb -e METABASE_DB_PASSWORD_FILE=/run/secrets/mb
	-e CATALPA_DB_CROSS_READ=1 -e ZABBIX_PASSWORD_FILE=/run/secrets/zabbix)
up22() { # up22 NAME [docker run args]: sets cx
	local name=$1
	shift
	cx=$(start "22-$name" "${base22[@]}" "$@")
	ready "$cx" || { bad "22 $name starts"; docker logs "$cx" 2>&1 | tail -5 | sed 's/^/      /'; }
}
down22() { docker rm -f -v "$cx" >/dev/null 2>&1; }
net_login() { docker exec -e "PGPASSWORD=$2" "$cx" psql -X -At -h "$(docker exec "$cx" hostname -i | awk '{print $1}')" -U "$1" -d "$3" -c 'select 1' 2>/dev/null; }
as() { docker exec "$cx" psql -X -At -h 127.0.0.1 -U "$1" -d "$2" -c "$3" 2>&1; }
su22() { docker exec -u postgres "$cx" psql -X -q -At -d "${2:-postgres}" -c "$1" 2>&1; }

echo "-- unset: nothing happens, whatever else is set"
up22 unset "${full22[@]}" -e CATALPA_DB_EXTENSIONS=pg_trgm
d=$(docker exec -u postgres "$cx" catalpa-db describe 2>&1)
expect "only the superuser role" "$(sed -n '/^== roles/,/^== databases/p' <<<"$d" | grep -v '^==' | awk '{print $1}')" postgres
expect "only the postgres database" "$(sed -n '/^== databases/,/^== database /p' <<<"$d" | grep -v '^==' | awk '{print $1}')" postgres
expect_has "the no-init-scripts notice is still printed" "has no init scripts" "$(docker logs "$cx" 2>&1)"
run docker exec "$cx" catalpa-db setup-grants
expect "setup-grants without CATALPA_DB_SETUP exits 64" "$rc" 64
down22

echo "-- owner"
up22 owner -e CATALPA_DB_SETUP=owner -e DJANGO_DB=appdb -e DJANGO_DB_USER=app -e DJANGO_DB_PASSWORD_FILE=/run/secrets/app
golden setup-owner "$cx"
expect "the app role logs in over the network with its secret" "$(net_login app pw22-app appdb)" 1
expect_not "no no-init-scripts notice" "has no init scripts" "$(docker logs "$cx" 2>&1)"
expect_not "no password in the container log" "pw22-" "$(docker logs "$cx" 2>&1)"
down22

echo "-- grant-all, DJANGO_APP_DB* winning over DJANGO_DB*: the same result as the grant-all example"
up22 grant -e CATALPA_DB_SETUP=grant-all -e DJANGO_APP_DB=appdb -e DJANGO_APP_DB_USER=app -e DJANGO_APP_DB_PASSWORD_FILE=/run/secrets/app \
	-e DJANGO_DB=other -e DJANGO_DB_USER=other -e DJANGO_DB_PASSWORD_FILE=/run/secrets/missing
golden grant-all "$cx"
su22 'revoke all on schema public from app' appdb >/dev/null
run docker exec "$cx" catalpa-db setup-grants
expect "grant-all: setup-grants exits 0" "$rc" 0
golden grant-all "$cx"
down22

echo "-- owner + metabase + cross read + zabbix + extensions"
up22 full -e CATALPA_DB_SETUP=owner "${full22[@]}" -e CATALPA_DB_EXTENSIONS=pg_trgm,cube,earthdistance
golden setup-full "$cx"
for r in "dj pw22-app djdb" "mb pw22-mb mbdb" "zabbix pw22-zabbix djdb"; do
	read -r u pw db <<<"$r"
	expect "$u logs in over the network with its secret" "$(net_login "$u" "$pw" "$db")" 1
done
as dj djdb 'create table t_dj(i int)' >/dev/null
as mb mbdb 'create table t_mb(i int)' >/dev/null
expect "metabase reads the app's new table" "$(as mb djdb 'select count(*) from t_dj')" 0
expect "the app reads metabase's new table" "$(as dj mbdb 'select count(*) from t_mb')" 0
expect "zabbix reads the app's table" "$(as zabbix djdb 'select count(*) from t_dj')" 0
expect "zabbix reads metabase's table" "$(as zabbix mbdb 'select count(*) from t_mb')" 0
expect_has "metabase cannot write the app's table" "permission denied" "$(as mb djdb 'insert into t_dj values (1)')"
as dj djdb 'drop table t_dj' >/dev/null
# as after a dump restore: the database is dropped and recreated, its tables made by the superuser
su22 'drop database mbdb' >/dev/null
su22 'create database mbdb owner mb' >/dev/null
su22 'create table restored(i int)' mbdb >/dev/null
expect_has "before setup-grants the app cannot read the restored table" "permission denied" "$(as dj mbdb 'select count(*) from restored')"
run docker exec "$cx" catalpa-db setup-grants
expect "setup-grants (as root) exits 0" "$rc" 0
run docker exec -u postgres "$cx" catalpa-db setup-grants
expect "setup-grants again (as postgres) exits 0" "$rc" 0
expect "after it the app reads the restored table" "$(as dj mbdb 'select count(*) from restored')" 0
expect "and zabbix does" "$(as zabbix mbdb 'select count(*) from restored')" 0
su22 'drop table restored' mbdb >/dev/null
golden setup-full "$cx"
su22 'drop database mbdb' >/dev/null
run docker exec "$cx" catalpa-db setup-grants
expect "setup-grants with a database gone exits 66" "$rc" 66
expect "... and does not create it" "$(su22 "select count(*) from pg_database where datname='mbdb'")" 0
down22

echo "-- a project's own later init script runs after the setup (COPYed in, as a Dockerfile would)"
cat >"$work/20-seed.sh" <<'EOS'
#!/bin/bash
set -eu
psql -v ON_ERROR_STOP=1 -U "$DJANGO_DB_USER" -d "$DJANGO_DB" -c 'create table seeded(i int)'
EOS
chmod 0755 "$work/20-seed.sh"
cx="${prefix}-22-seed"
docker create --name "$cx" "${base22[@]}" -e CATALPA_DB_SETUP=owner "${app22[@]}" "$image" >/dev/null
docker cp "$work/20-seed.sh" "$cx:/docker-entrypoint-initdb.d/20-seed.sh" >/dev/null
docker start "$cx" >/dev/null
ready "$cx" || { bad "22 seed starts"; docker logs "$cx" 2>&1 | tail -5 | sed 's/^/      /'; }
expect "the seed script found the role and database" "$(as dj djdb 'select count(*) from seeded')" 0
down22

echo "-- metabase WITHOUT cross read: neither app role reads the other's tables"
up22 nocross -e CATALPA_DB_SETUP=owner "${app22[@]}" -e METABASE_DB=mbdb -e METABASE_DB_USER=mb -e METABASE_DB_PASSWORD_FILE=/run/secrets/mb
as dj djdb 'create table t_dj(i int)' >/dev/null
as mb mbdb 'create table t_mb(i int)' >/dev/null
expect_has "metabase cannot read the app's table" "permission denied" "$(as mb djdb 'select count(*) from t_dj')"
expect_has "the app cannot read metabase's table" "permission denied" "$(as dj mbdb 'select count(*) from t_mb')"
run docker exec "$cx" catalpa-db setup-grants
expect "setup-grants exits 0" "$rc" 0
expect_has "... and still grants no cross read" "permission denied" "$(as mb djdb 'select count(*) from t_dj')"
down22

echo "-- grant-all with metabase: both app roles get the grants on their own database"
up22 grantmb -e CATALPA_DB_SETUP=grant-all "${app22[@]}" -e METABASE_DB=mbdb -e METABASE_DB_USER=mb -e METABASE_DB_PASSWORD_FILE=/run/secrets/mb
su22 'create table by_su(i int)' djdb >/dev/null
su22 'create table by_su(i int)' mbdb >/dev/null
expect "the app may write a superuser's table" "$(as dj djdb 'insert into by_su values (1)')" "INSERT 0 1"
expect "metabase may write a superuser's table in its own database" "$(as mb mbdb 'insert into by_su values (1)')" "INSERT 0 1"
down22

echo "-- setup-grants leaves passwords alone"
up22 pw -e CATALPA_DB_SETUP=owner "${full22[@]}"
for r in dj mb zabbix; do su22 "alter role $r password 'changed22'" >/dev/null; done
run docker exec "$cx" catalpa-db setup-grants
expect "setup-grants exits 0" "$rc" 0
for r in "dj djdb" "mb mbdb" "zabbix djdb"; do
	read -r u db <<<"$r"
	expect "$u keeps the changed password" "$(net_login "$u" changed22 "$db")" 1
done
down22

echo "-- zabbix without metabase"
up22 zbx -e CATALPA_DB_SETUP=owner "${app22[@]}" -e ZABBIX_PASSWORD_FILE=/run/secrets/zabbix
as dj djdb 'create table t_dj(i int)' >/dev/null
expect "zabbix logs in" "$(net_login zabbix pw22-zabbix djdb)" 1
expect "zabbix reads the app's table" "$(as zabbix djdb 'select count(*) from t_dj')" 0
expect "zabbix is in pg_monitor" "$(su22 "select pg_has_role('zabbix', 'pg_monitor', 'member')")" t
expect "no second database" "$(su22 "select count(*) from pg_database where datname='mbdb'")" 0
down22

echo "-- the superuser named by POSTGRES_USER_FILE"
up22 boss -e POSTGRES_USER_FILE=/run/secrets/superuser -e CATALPA_DB_SETUP=owner "${app22[@]}"
expect "the app role logs in" "$(net_login dj pw22-app djdb)" 1
run docker exec "$cx" catalpa-db setup-grants
expect "setup-grants exits 0" "$rc" 0
run docker exec "$cx" catalpa-db describe
expect "describe (the library under docker exec) exits 0" "$rc" 0
down22

echo "-- a project script that sorts BEFORE the default init is named at first init"
cx="${prefix}-22-order"
docker create --name "$cx" "${base22[@]}" -e CATALPA_DB_SETUP=owner "${app22[@]}" "$image" >/dev/null
printf 'select 1;\n' >"$work/one.sql"
chmod 644 "$work/one.sql"
for f in 01-early.sql 100-seed.sql 10_b.sql 20-late.sql 99-late.sql seed.sql; do docker cp "$work/one.sql" "$cx:/docker-entrypoint-initdb.d/$f" >/dev/null; done
docker start "$cx" >/dev/null
ready "$cx" || bad "22 order starts"
logs=$(docker logs "$cx" 2>&1)
ran=$(sed -n 's|.*running /docker-entrypoint-initdb.d/||p' <<<"$logs" | tr '\n' ' ')
expect "the order the stock entrypoint runs them in" "$ran" "01-early.sql 100-seed.sql 10_b.sql 10-catalpa-setup.sh 20-late.sql 99-late.sql seed.sql "
warned=$(grep 'BEFORE the default init' <<<"$logs")
for f in 01-early.sql 100-seed.sql 10_b.sql; do expect_has "warns about $f" "/$f runs" "$warned"; done
for f in 20-late.sql 99-late.sql seed.sql; do expect_not "no warning about $f" "/$f runs" "$warned"; done
down22

echo "-- --user postgres"
up22 nonroot --user postgres -e CATALPA_DB_SETUP=owner "${app22[@]}"
expect "the app role logs in" "$(net_login dj pw22-app djdb)" 1
down22

echo "-- refused: nothing is created, not even a cluster"
vol22="${prefix}-22-refused"
if [[ $PG_MAJOR -ge 18 ]]; then mnt22=/var/lib/postgresql; else mnt22=/var/lib/postgresql/data; fi
docker volume create "$vol22" >/dev/null
# a root-only secret, unreadable by the postgres user that runs the init (a volume: host modes do not carry over)
rootonly="${prefix}-22-rootonly"
docker volume create "$rootonly" >/dev/null
docker run --rm -v "$rootonly:/r" --entrypoint sh "$image" -c 'echo pw >/r/s; chmod 0400 /r/s'
refused() { # refused NAME EXIT MESSAGE [docker run args]
	local name=$1 want=$2 msg=$3 c ec logs
	shift 3
	c=$(start "22-r" -v "$vol22:$mnt22" "${base22[@]}" -e CATALPA_DB_SETUP=owner "${full22[@]}" "$@")
	ec=$(exited "$c")
	logs=$(docker logs "$c" 2>&1)
	expect "$name: exit $want" "$ec" "$want"
	expect_has "$name: says why" "$msg" "$logs"
	expect "$name: the data volume is still empty" "$(docker run --rm -v "$vol22:/v" --entrypoint sh "$image" -c 'find /v -name PG_VERSION | wc -l' | tr -d ' ')" 0
	docker rm -f -v "$c" >/dev/null 2>&1
}
refused "unknown CATALPA_DB_SETUP" 64 "CATALPA_DB_SETUP" -e CATALPA_DB_SETUP=owners
refused "no app database name" 64 "DJANGO_DB" -e DJANGO_DB=
refused "no app role name" 64 "DJANGO_DB_USER" -e DJANGO_DB_USER=
refused "no password file variable" 65 "DJANGO_DB_PASSWORD_FILE" -e DJANGO_DB_PASSWORD_FILE= -e DJANGO_DB_PASSWORD=inline
refused "missing app secret" 65 "does not exist" -e DJANGO_DB_PASSWORD_FILE=/run/secrets/missing
refused "empty app secret" 65 "holds no value" -e DJANGO_DB_PASSWORD_FILE=/run/secrets/empty
refused "CR in the metabase secret" 65 "carriage return" -e METABASE_DB_PASSWORD_FILE=/run/secrets/crlf
refused "a password file that is not UTF-8" 65 "not valid UTF-8" -e METABASE_DB_PASSWORD_FILE=/run/secrets/latin1
refused "a newline in CATALPA_DB_EXTENSIONS" 64 "CATALPA_DB_EXTENSIONS" -e $'CATALPA_DB_EXTENSIONS=pg_trgm,\ncube'
refused "a trailing newline in CATALPA_DB_EXTENSIONS" 64 "CATALPA_DB_EXTENSIONS" -e $'CATALPA_DB_EXTENSIONS=pg_trgm\n'
refused "missing zabbix secret" 65 "does not exist" -e ZABBIX_PASSWORD_FILE=/run/secrets/missing
refused "root-only secret" 65 "not readable" -v "$rootonly:/rootonly:ro" -e METABASE_DB_PASSWORD_FILE=/rootonly/s
refused "no metabase role name" 64 "METABASE_DB_USER" -e METABASE_DB_USER=
refused "the app role is the superuser" 64 "superuser" -e DJANGO_DB_USER=postgres
refused "a reserved role name" 64 "reserved" -e DJANGO_DB_USER=public
refused "a pg_ role name" 64 "pg_" -e METABASE_DB_USER=pg_mb
refused "one role for both" 64 "must differ" -e METABASE_DB_USER=dj
refused "one database for both" 64 "must differ" -e METABASE_DB=djdb
refused "the app role is zabbix" 64 "must differ" -e DJANGO_DB_USER=zabbix
refused "the app database is postgres" 64 "POSTGRES_DB" -e DJANGO_DB=postgres
refused "the app database is template1" 64 "template1" -e DJANGO_DB=template1
refused "the app database is POSTGRES_DB" 64 "POSTGRES_DB" -e POSTGRES_DB=djdb
refused "CROSS_READ is not 1" 64 "CATALPA_DB_CROSS_READ" -e CATALPA_DB_CROSS_READ=yes
refused "CROSS_READ without metabase" 64 "METABASE_DB" -e METABASE_DB=
refused "unavailable extension" 66 "postgis" -e CATALPA_DB_EXTENSIONS=pg_trgm,postgis
refused "extension without the one it needs" 66 "cube" -e CATALPA_DB_EXTENSIONS=earthdistance
refused "a bad extension name" 64 "extension" -e 'CATALPA_DB_EXTENSIONS=../x'
c="${prefix}-22-rc"
docker run -d --name "$c" -v "$vol22:$mnt22" "${base22[@]}" -e CATALPA_DB_SETUP=owner "${full22[@]}" \
	-e DJANGO_DB_PASSWORD_FILE=/run/secrets/missing "$image" -c max_connections=57 >/dev/null 2>&1
expect "command starting with -c, missing secret: exit 65" "$(exited "$c")" 65
expect "... the data volume is still empty" "$(docker run --rm -v "$vol22:/v" --entrypoint sh "$image" -c 'find /v -name PG_VERSION | wc -l' | tr -d ' ')" 0
docker rm -f -v "$c" >/dev/null 2>&1
# (a failure of that case leaves a cluster behind: start the rest from an empty volume)
docker volume rm -f "$vol22" >/dev/null && docker volume create "$vol22" >/dev/null
mkdir -p "$work/empty-initdb"
refused "the image's script hidden by a mount" 64 "10-catalpa-setup.sh" -v "$work/empty-initdb:/docker-entrypoint-initdb.d:ro"
echo "-- ... and the same volume starts once the cause is fixed; a bad value then is ignored (not a new cluster)"
up22 r -v "$vol22:$mnt22" -e CATALPA_DB_SETUP=owner "${full22[@]}"
expect "set up on the volume that was refused" "$(net_login dj pw22-app djdb)" 1
down22
up22 r -v "$vol22:$mnt22" -e CATALPA_DB_SETUP=nonsense
expect "an existing cluster starts whatever the value" "$(su22 'select 1')" 1
down22

echo
echo "passed: $pass  failed: $fail"
[[ $fail -eq 0 ]]
