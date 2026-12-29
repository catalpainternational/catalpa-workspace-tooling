#!/usr/bin/env bash
# Local test of the catalpa db image (images/db): contract v1 helper, the password-file guard and its leak
# check, the pgBackRest secret-files step and its marker (new name and deprecated alias), the "no init scripts"
# notice, and the data layout of the chosen Postgres major. Needs Docker and network for the build. CI runs it
# (.github/workflows/db-image.yml, only when images/db changes). From the repo root:
#   bash images/db/tests/test-image.sh                 # PG 18 on the pinned digest
#   PG_MAJOR=17 bash images/db/tests/test-image.sh     # PG 17
#   BASE_DIGEST=$(. images/db/bases.env; echo $LEAKY_DIGEST_18) bash images/db/tests/test-image.sh
#                                                       # case 9 must go RED: a leaky base
#   bash images/db/tests/leak-check.sh                  # the same, asserting that ONLY case 9 fails (CI job)
# TEST_IMAGE=<ref> tests an existing image instead of building one (the release workflow tests the image it pushes).
# Uses `docker build` and `docker run` only (no compose); dummy values only, no S3 account. Everything it creates
# (containers, volumes, image, temp dir) is removed on exit. Runs on the host's native platform; set
# DOCKER_DEFAULT_PLATFORM=linux/amd64 to test the amd64 image (slow under emulation).
#
# Not shown: a real S3 repository, stanza-create/backup/restore, Podman, dk itself.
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

id=$$
prefix="catalpadbt${id}"
image="${prefix}:t"
# TEST_IMAGE=<ref>: test that exact, already built image (the release workflow's) instead of building one here.
if [[ -n ${TEST_IMAGE:-} ]]; then image=$TEST_IMAGE; built_here=0; else built_here=1; fi
work=$(mktemp -d)
pass=0
fail=0

cleanup() {
	docker ps -aq --filter "name=${prefix}-" | xargs -r docker rm -f -v >/dev/null 2>&1 || true
	docker volume ls -q --filter "name=${prefix}-" | xargs -r docker volume rm -f >/dev/null 2>&1 || true
	docker network rm "${prefix}-net" >/dev/null 2>&1 || true
	[[ $built_here -eq 0 ]] || docker image rm -f "$image" >/dev/null 2>&1 || true
	rm -rf "$work"
}
trap cleanup EXIT

has() { grep -q -F -e "$1"; }
ok() { pass=$((pass + 1)); echo "  ok   $1"; }
bad() { fail=$((fail + 1)); echo "  FAIL $1"; }
expect() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got [$2], expected [$3])"; fi; }
expect_has() { if has "$2" <<<"$3"; then ok "$1"; else bad "$1"; fi; }
expect_not() { if has "$2" <<<"$3"; then bad "$1"; else ok "$1"; fi; }

# Recognisable dummy values so a leak can be grepped for. Not real credentials.
PW="pgpass-${id}"
KEY="AKIATESTKEY${id}"
SECRET="testsecret/with+chars=${id}"
mkdir -p "$work/secrets" "$work/nosecrets"
printf '%s' "$PW" >"$work/secrets/postgres_password"
printf '%s' "$KEY" >"$work/secrets/pgbackrest_s3_key"
printf '%s' "$SECRET" >"$work/secrets/pgbackrest_s3_key_secret"
chmod 0644 "$work"/secrets/* # init and the entrypoint read these as postgres (a 0400 root-only secret is unreadable there)
mkdir -p "$work/emptypw" && : >"$work/emptypw/postgres_password"
mkdir -p "$work/nlpw" && printf '\n' >"$work/nlpw/postgres_password"
chmod 0644 "$work"/emptypw/* "$work"/nlpw/*

n=0
# start NAME [docker run args...]: detached container of the image; prints its name
start() {
	local name="${prefix}-$1"
	shift
	docker run -d --name "$name" "$@" "$image" >/dev/null 2>&1
	echo "$name"
}
# ready NAME: wait until the real server (TCP, so not the init temp server) accepts connections
ready() {
	local i
	for i in $(seq 1 90); do
		docker exec "$1" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null && return 0
		[[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == true ]] || return 1
		sleep 1
	done
	return 1
}
# exited NAME: wait for the container to stop; prints its exit code
exited() {
	local i
	for i in $(seq 1 60); do
		[[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == false ]] && { docker inspect -f '{{.State.ExitCode}}' "$1"; return; }
		sleep 1
	done
	echo running
}
# proc_scan NAME VALUE: read every process environment visible to postgres; "<readable> <containing VALUE>"
proc_scan() {
	docker exec -u postgres "$1" sh -c '
		r=0; l=0
		for f in /proc/[0-9]*/environ; do
			[ -r "$f" ] || continue
			r=$((r+1))
			if tr "\0" "\n" <"$f" 2>/dev/null | grep -q -F -e "$1"; then l=$((l+1)); fi
		done
		echo "$r $l"' sh "$2"
}

echo "== the image (PG $PG_MAJOR, base $BASE_DIGEST)"
if [[ $built_here -eq 1 ]]; then
	docker build -q -t "$image" --build-arg "PG_MAJOR=$PG_MAJOR" --build-arg "BASE_DIGEST=$BASE_DIGEST" "$src" >/dev/null || {
		echo "build failed"
		exit 2
	}
else
	echo "  (testing the given image $image)"
fi
expect "server major matches PG_MAJOR" "$(docker run --rm --entrypoint sh "$image" -c 'postgres --version' | sed -E 's/.* ([0-9]+)\.[0-9]+.*/\1/')" "$PG_MAJOR"
expect "base is Debian trixie" "$(docker run --rm --entrypoint sh "$image" -c '. /etc/os-release; echo $VERSION_CODENAME')" trixie
expect "no USER line: the image runs as root" "$(docker run --rm --entrypoint id "$image" -u)" 0
labels=$(docker inspect -f '{{json .Config.Labels}}' "$image")
expect_has "label io.catalpa.db.contract=1" '"io.catalpa.db.contract":"1"' "$labels"
expect_has "label io.catalpa.db.flavour=plain" '"io.catalpa.db.flavour":"plain"' "$labels"
expect_has "label io.catalpa.db.pg-major=$PG_MAJOR" "\"io.catalpa.db.pg-major\":\"$PG_MAJOR\"" "$labels"
expect_has "label org.opencontainers.image.version" 'org.opencontainers.image.version' "$labels"

echo "== tools the contract needs (rows 1, 6, 8)"
for t in gosu pg_ctl pgbackrest psql pg_isready; do
	expect "$t is on PATH" "$(docker run --rm --entrypoint sh "$image" -c "command -v $t >/dev/null && echo yes")" yes
done
expect "CA bundle is installed" "$(docker run --rm --entrypoint test "$image" -s /etc/ssl/certs/ca-certificates.crt && echo yes)" yes
expect "postgres user exists, uid 999" "$(docker run --rm --entrypoint id "$image" -u postgres)" 999

echo "== build refuses a base that is not the asked-for major, and a missing digest"
other=18; [[ $PG_MAJOR == 18 ]] && other=17
var="BASE_DIGEST_${other}"
if docker build --progress=plain -t "${prefix}-mismatch:t" --build-arg "PG_MAJOR=$other" --build-arg "BASE_DIGEST=$BASE_DIGEST" "$src" >"$work/mismatch.log" 2>&1; then
	bad "PG_MAJOR=$other with the PG $PG_MAJOR digest must fail the build"
	docker image rm -f "${prefix}-mismatch:t" >/dev/null 2>&1
else
	ok "PG_MAJOR=$other with the PG $PG_MAJOR digest fails the build"
	expect_has "the failure names both majors" "PG_MAJOR=$other was asked for, but BASE_DIGEST is a PG $PG_MAJOR image" "$(cat "$work/mismatch.log")"
fi
if docker build -q -t "${prefix}-nodigest:t" --build-arg "PG_MAJOR=$PG_MAJOR" "$src" >"$work/nodigest.log" 2>&1; then
	bad "no BASE_DIGEST must fail the build"
	docker image rm -f "${prefix}-nodigest:t" >/dev/null 2>&1
else
	ok "no BASE_DIGEST fails the build"
fi

echo "== helper (contract v1)"
expect "helper reports contract version 1" "$(docker run --rm --entrypoint /usr/local/bin/pgbackrest-secret-conf "$image" --version)" 1
if docker run --rm --entrypoint sh -v "$here:/t:ro" "$image" /t/helper-test.sh >"$work/helper.log" 2>&1; then
	ok "the helper's own suite passes in the real image"
	expect "the helper's suite ran 32 cases" "$(grep -c '^PASS' "$work/helper.log")" 32
else
	bad "the helper's own suite passes in the real image"
	grep '^FAIL' "$work/helper.log" | sed 's/^/      /'
fi

echo "== case 1: no init scripts, no backups: starts, prints the notice once"
c=$(start 1 -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
if ready "$c"; then ok "starts"; else bad "starts"; fi
logs=$(docker logs "$c" 2>&1)
expect_has "notice: no init scripts" "has no init scripts" "$logs"
echo "== case 9: password file, fresh cluster: the password is in no process environment"
envl=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c")
expect_has "POSTGRES_PASSWORD_FILE points at the secret" "POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password" "$envl"
expect "no POSTGRES_PASSWORD variable in the container config" "$(grep -c '^POSTGRES_PASSWORD=' <<<"$envl" || true)" 0
expect_not "password not in docker inspect" "$PW" "$(docker inspect "$c")"
read -r nread leak < <(proc_scan "$c" "$PW")
if [[ ${nread:-0} -ge 3 ]]; then ok "read $nread process environments as postgres"; else bad "read $nread process environments as postgres (too few)"; fi
expect "password in no process environment" "${leak:-?}" 0
# restart: the notice is for the first init only
docker restart "$c" >/dev/null 2>&1
ready "$c" || true
expect "the notice is printed at first init only" "$(docker logs "$c" 2>&1 | grep -c 'has no init scripts')" 1
expect_has "pg_hba.conf of the image is the one in PGDATA" "scram-sha-256" "$(docker exec "$c" cat "$(docker exec "$c" sh -c 'echo $PGDATA')/pg_hba.conf")"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 2: marker unset, stanza and keys present: strict no-op"
c=$(start 2 -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e PGBACKREST_STANZA=s)
ready "$c" || bad "starts"
expect "no 10-secret.conf" "$(docker exec "$c" sh -c 'ls /etc/pgbackrest/conf.d | grep -c 10-secret' || true)" 0
expect "no archive drop-in" "$(docker exec "$c" sh -c 'ls /etc/postgresql/conf.d | grep -c archive' || true)" 0
expect_not "no deprecation warning" "deprecated" "$(docker logs "$c" 2>&1)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 4: CATALPA_PGBACKREST_SECRET_FILES=1 + stanza + both secret files"
c=$(start 4 -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e PGBACKREST_STANZA=s -e CATALPA_PGBACKREST_SECRET_FILES=1)
if ready "$c"; then ok "starts"; else bad "starts"; docker logs "$c" 2>&1 | tail -3 | sed 's/^/      /'; fi
expect "10-secret.conf is 0600 owned by postgres" "$(docker exec "$c" stat -c '%a %U' /etc/pgbackrest/conf.d/10-secret.conf)" "600 postgres"
expect_has "the key is in the conf" "repo1-s3-key=$KEY" "$(docker exec "$c" cat /etc/pgbackrest/conf.d/10-secret.conf)"
expect_has "archive drop-in written" "archive_command" "$(docker exec "$c" cat /etc/postgresql/conf.d/60-pgbackrest-archive-env.conf)"
expect_not "no deprecation warning for the new name" "deprecated" "$(docker logs "$c" 2>&1)"
read -r nread leak < <(proc_scan "$c" "$SECRET")
expect "S3 secret in no process environment" "${leak:-?}" 0
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 4b: the old name BERO_PGBACKREST_SECRET_FILES=1: same result plus a deprecation warning"
c=$(start 4b -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e PGBACKREST_STANZA=s -e BERO_PGBACKREST_SECRET_FILES=1)
if ready "$c"; then ok "starts"; else bad "starts"; fi
expect "10-secret.conf written" "$(docker exec "$c" stat -c '%a %U' /etc/pgbackrest/conf.d/10-secret.conf)" "600 postgres"
expect_has "warning names the deprecated alias and the new name" "deprecated alias" "$(docker logs "$c" 2>&1)"
expect_has "warning says what to set" "set CATALPA_PGBACKREST_SECRET_FILES=1 instead" "$(docker logs "$c" 2>&1)"
expect_has "drop-in header names the variable actually set" "(BERO_PGBACKREST_SECRET_FILES=1," "$(docker exec "$c" cat /etc/postgresql/conf.d/60-pgbackrest-archive-env.conf)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 5: marker + stanza, no secret files: refuses to start"
c=$(start 5 -v "$work/nosecrets:/run/secrets:ro" -e POSTGRES_PASSWORD=x -e PGBACKREST_STANZA=s -e CATALPA_PGBACKREST_SECRET_FILES=1)
expect "exits non-zero" "$([[ $(exited "$c") != 0 && $(exited "$c") != running ]] && echo yes)" yes
expect_has "names the missing file" "pgbackrest_s3_key" "$(docker logs "$c" 2>&1)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 7: the old conf volume still mounted, holding repo1-s3-key: refuses"
mkdir -p "$work/oldconf" && printf '[global]\nrepo1-s3-key=old\n' >"$work/oldconf/50-managed.conf"
c=$(start 7 -v "$work/secrets:/run/secrets:ro" -v "$work/oldconf:/etc/pgbackrest/conf.d" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e PGBACKREST_STANZA=s -e CATALPA_PGBACKREST_SECRET_FILES=1)
expect "exits non-zero" "$([[ $(exited "$c") != 0 && $(exited "$c") != running ]] && echo yes)" yes
expect_has "names the old conf volume" "already sets repo1-s3-key" "$(docker logs "$c" 2>&1)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 11: the password file is empty, or holds only a newline: refuses"
for d in emptypw nlpw; do
	c=$(start "11$d" -v "$work/$d:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	expect "$d: exits non-zero" "$([[ $(exited "$c") != 0 && $(exited "$c") != running ]] && echo yes)" yes
	expect_has "$d: says why" "missing or holds no value" "$(docker logs "$c" 2>&1)"
	docker rm -f -v "$c" >/dev/null 2>&1
done
echo "== case 12: POSTGRES_PASSWORD set next to the file: refuses, naming the cause"
c=$(start 12 -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password -e POSTGRES_PASSWORD=x)
expect "exits non-zero" "$([[ $(exited "$c") != 0 && $(exited "$c") != running ]] && echo yes)" yes
expect_has "names the cause" "remove POSTGRES_PASSWORD from the db environment" "$(docker logs "$c" 2>&1)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 5b: the alias alone, no secret files: the refusal names the variable that is set"
log=$(docker run --rm -v "$work/nosecrets:/run/secrets:ro" -e PGBACKREST_STANZA=s -e BERO_PGBACKREST_SECRET_FILES=1 "$image" true 2>&1)
expect_has "names BERO_PGBACKREST_SECRET_FILES=1 in the refusal" "refusing to start: BERO_PGBACKREST_SECRET_FILES=1 and PGBACKREST_STANZA is set" "$log"
expect_not "does not claim CATALPA_ is set" "refusing to start: CATALPA_PGBACKREST_SECRET_FILES=1" "$log"

echo "== case 6: marker values (fast: runs the entrypoint with 'ls', no server)"
lsconf() { docker run --rm -v "$work/secrets:/run/secrets:ro" -e PGBACKREST_STANZA=s "$@" "$image" sh -c 'ls /etc/pgbackrest/conf.d' 2>&1; }
log=$(lsconf -e CATALPA_PGBACKREST_SECRET_FILES=0 -e BERO_PGBACKREST_SECRET_FILES=1)
expect_not "CATALPA=0 wins over BERO=1: no secret conf" "10-secret" "$log"
expect_not "CATALPA=0 wins over BERO=1: no warning" "warning" "$log"
log=$(lsconf -e CATALPA_PGBACKREST_SECRET_FILES= -e BERO_PGBACKREST_SECRET_FILES=1)
expect_has "CATALPA empty, BERO=1: the alias is used" "10-secret" "$log"
expect_has "CATALPA empty, BERO=1: deprecation warning" "deprecated alias" "$log"
log=$(lsconf -e CATALPA_PGBACKREST_SECRET_FILES=1 -e BERO_PGBACKREST_SECRET_FILES=1)
expect_has "both =1: enabled" "10-secret" "$log"
expect_not "both =1: no deprecation warning" "deprecated" "$log"
log=$(lsconf -e CATALPA_PGBACKREST_SECRET_FILES=true)
expect_not "CATALPA=true: not enabled" "10-secret" "$log"
expect_has "CATALPA=true: says only 1 enables" "only the literal 1 enables" "$log"
log=$(lsconf -e CATALPA_PGBACKREST_SECRET_FILES=0)
expect_not "CATALPA=0: not enabled" "10-secret" "$log"
expect_not "CATALPA=0: silent" "postgres-entrypoint" "$log"
log=$(docker run --rm -v "$work/secrets:/run/secrets:ro" -e BERO_PGBACKREST_SECRET_FILES=1 "$image" sh -c 'ls /etc/pgbackrest/conf.d' 2>&1)
expect_has "marker set, no stanza: says so" "PGBACKREST_STANZA is not set" "$log"
expect_not "marker set, no stanza: no secret conf" "10-secret" "$log"

echo "== case 8: non-root (--user postgres): starts, accepts a connection, has its conf; the marker is refused"
vol8="${prefix}-v8"
docker volume create "$vol8" >/dev/null
if [[ $PG_MAJOR -ge 18 ]]; then mnt8=/var/lib/postgresql; else mnt8=/var/lib/postgresql/data; fi
c=$(start 8 --user postgres -v "$vol8:$mnt8" -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
if ready "$c"; then ok "starts as postgres"; else bad "starts as postgres"; docker logs "$c" 2>&1 | tail -4 | sed 's/^/      /'; fi
expect "the server runs as uid 999" "$(docker exec "$c" id -u)" 999
expect "accepts a connection" "$(docker exec "$c" psql -U postgres -h 127.0.0.1 -Atc 'select 1' 2>/dev/null)" 1
expect "postgresql.conf written" "$(docker exec "$c" test -s /etc/postgresql/postgresql.conf && echo yes)" yes
expect "pgbackrest.conf present" "$(docker exec "$c" test -s /etc/pgbackrest/pgbackrest.conf && echo yes)" yes
expect "conf.d stub written" "$(docker exec "$c" test -s /etc/pgbackrest/conf.d/50-managed.conf && echo yes)" yes
docker restart "$c" >/dev/null 2>&1
if ready "$c"; then ok "restarts as postgres"; else bad "restarts as postgres"; fi
docker rm -f -v "$c" >/dev/null 2>&1
log=$(docker run --rm --user postgres -v "$work/secrets:/run/secrets:ro" -e PGBACKREST_STANZA=s -e CATALPA_PGBACKREST_SECRET_FILES=1 "$image" true 2>&1)
expect_has "marker + stanza as non-root: refuses and says the helper needs root" "needs root" "$log"
expect_not "marker + stanza as non-root: no secret conf written" "10-secret" "$(docker run --rm --user postgres -v "$work/secrets:/run/secrets:ro" -e PGBACKREST_STANZA=s -e CATALPA_PGBACKREST_SECRET_FILES=1 "$image" sh -c 'ls /etc/pgbackrest/conf.d' 2>&1)"
docker run --rm --user postgres -v "$work/secrets:/run/secrets:ro" -e PGBACKREST_STANZA=s -e CATALPA_PGBACKREST_SECRET_FILES=1 "$image" true >/dev/null 2>&1
expect "marker + stanza as non-root: exits non-zero" "$([[ $? != 0 ]] && echo yes)" yes
log=$(docker run --rm --user postgres -v "$work/secrets:/run/secrets:ro" -e CATALPA_PGBACKREST_SECRET_FILES=1 "$image" true 2>&1)
expect_not "marker without stanza as non-root: not refused (no backups configured)" "needs root" "$log"

echo "== case 3: an init *.sql file counts as an init script: no notice"
mkdir -p "$work/initsql" && printf 'select 1;\n' >"$work/initsql/10-a.sql"
c=$(start 3 -v "$work/secrets:/run/secrets:ro" -v "$work/initsql:/docker-entrypoint-initdb.d:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
ready "$c" || bad "starts"
expect_not "no notice when a .sql is present" "has no init scripts" "$(docker logs "$c" 2>&1)"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 13: data layout of PG $PG_MAJOR, and a restart keeps the data"
if [[ $PG_MAJOR -ge 18 ]]; then
	vol="${prefix}-v13"
	docker volume create "$vol" >/dev/null
	c=$(start 13 -v "$vol:/var/lib/postgresql" -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	ready "$c" || bad "starts"
	expect "cluster is in the versioned directory" "$(docker exec "$c" test -s "/var/lib/postgresql/$PG_MAJOR/docker/PG_VERSION" && echo yes)" yes
else
	vol="${prefix}-v13"
	docker volume create "$vol" >/dev/null
	c=$(start 13 -v "$vol:/var/lib/postgresql/data" -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	ready "$c" || bad "starts"
	expect "cluster is in /var/lib/postgresql/data" "$(docker exec "$c" test -s /var/lib/postgresql/data/PG_VERSION && echo yes)" yes
fi
docker exec -u postgres "$c" psql -U postgres -qAtc 'create table keep(i int); insert into keep values (42)' >/dev/null 2>&1
docker restart "$c" >/dev/null 2>&1
ready "$c" || bad "restarts"
expect "data survives a restart" "$(docker exec -u postgres "$c" psql -U postgres -Atc 'select i from keep' 2>/dev/null)" 42
if [[ $PG_MAJOR -ge 18 ]]; then
	echo "== case 14: a cluster restored to the legacy .../data path is moved into the versioned layout (PG 18)"
	docker rm -f -v "$c" >/dev/null 2>&1
	vol14="${prefix}-v14"
	docker volume create "$vol14" >/dev/null
	# build a cluster at the legacy path with the stock entrypoint (PGDATA override), then start without the override
	c14=$(start 14a -v "$vol14:/var/lib/postgresql" -v "$work/secrets:/run/secrets:ro" -e PGDATA=/var/lib/postgresql/data -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	ready "$c14" || bad "legacy-path cluster starts"
	expect "legacy cluster is at .../data" "$(docker exec "$c14" test -s /var/lib/postgresql/data/PG_VERSION && echo yes)" yes
	docker rm -f "$c14" >/dev/null 2>&1
	c14=$(start 14b -v "$vol14:/var/lib/postgresql" -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	if ready "$c14"; then ok "starts on the legacy volume with the default layout"; else bad "starts on the legacy volume with the default layout"; docker logs "$c14" 2>&1 | tail -3 | sed 's/^/      /'; fi
	expect "cluster moved to the versioned directory" "$(docker exec "$c14" test -s "/var/lib/postgresql/$PG_MAJOR/docker/PG_VERSION" && echo yes)" yes
	docker rm -f -v "$c14" >/dev/null 2>&1
fi
docker rm -f -v "$c" >/dev/null 2>&1

if [[ $PG_MAJOR -ge 18 ]]; then
	echo "== case 15: PGDATA=/var/lib/postgresql/data/pgdata (inside the legacy path), populated volume: a restart keeps the cluster"
	vol15="${prefix}-v15"
	docker volume create "$vol15" >/dev/null
	c15=$(start 15 -v "$vol15:/var/lib/postgresql" -v "$work/secrets:/run/secrets:ro" -e PGDATA=/var/lib/postgresql/data/pgdata -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	ready "$c15" || bad "starts"
	docker exec -u postgres "$c15" psql -U postgres -qAtc 'create table keep(i int); insert into keep values (42)' >/dev/null 2>&1
	docker restart "$c15" >/dev/null 2>&1
	ready "$c15" || bad "restarts"
	expect "the cluster and its data survive the restart" "$(docker exec -u postgres "$c15" psql -U postgres -Atc 'select i from keep' 2>/dev/null)" 42
	expect "the parent of PGDATA is still there" "$(docker exec "$c15" test -s /var/lib/postgresql/data/pgdata/PG_VERSION && echo yes)" yes
	docker rm -f -v "$c15" >/dev/null 2>&1
else
	echo "== case 13b: PG 17: the PG 18 layout reconcile is a no-op on a populated volume"
	vol13b="${prefix}-v13b"
	docker volume create "$vol13b" >/dev/null
	# PGDATA is .../data; a decoy PG_VERSION and a stray file at the volume root are exactly what the PG 18
	# reconcile would delete (it would take the cluster with them)
	c=$(start 13b -v "$vol13b:/var/lib/postgresql" -v "$work/secrets:/run/secrets:ro" -e PGDATA=/var/lib/postgresql/data -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
	ready "$c" || bad "starts"
	docker exec "$c" sh -c 'echo 17 >/var/lib/postgresql/PG_VERSION; echo x >/var/lib/postgresql/stray'
	docker exec -u postgres "$c" psql -U postgres -qAtc 'create table keep(i int); insert into keep values (7)' >/dev/null 2>&1
	docker restart "$c" >/dev/null 2>&1
	ready "$c" || bad "restarts"
	expect "stray file at the volume root untouched" "$(docker exec "$c" test -s /var/lib/postgresql/stray && echo yes)" yes
	expect "data untouched" "$(docker exec -u postgres "$c" psql -U postgres -Atc 'select i from keep' 2>/dev/null)" 7
	docker rm -f -v "$c" >/dev/null 2>&1
fi

echo "== case 16: a new cluster uses the image's pg_hba.conf from its FIRST start, seen from the network"
net="${prefix}-net"
docker network create "$net" >/dev/null
# netlogin SERVER PASSWORD: select 1 as postgres from another container (not loopback); empty PASSWORD = none sent
netlogin() { docker run --rm --network "$net" -e PGPASSWORD="$2" -e PGCONNECT_TIMEOUT=5 --entrypoint psql "$image" -h "$1" -U postgres -d postgres -w -Atc 'select 1' 2>/dev/null; }
q() { docker exec -u postgres "$1" psql -Atc "$2" 2>/dev/null; }
# POSTGRES_HOST_AUTH_METHOD=trust makes the stock entrypoint's own file trust the whole network
c=$(start 16 --network "$net" -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_PASSWORD="$PW")
ready "$c" || bad "starts"
expect "first start: network login without a password is refused" "$(netlogin "$c" '')" ""
expect "first start: network login with a wrong password is refused" "$(netlogin "$c" wrong)" ""
expect "first start: network login with the password works" "$(netlogin "$c" "$PW")" 1
expect "first start: the server reads the image's file" "$(q "$c" 'show hba_file')" /etc/postgresql/pg_hba.conf
docker restart "$c" >/dev/null 2>&1
ready "$c" || bad "restarts"
expect "second start: network login without a password is still refused" "$(netlogin "$c" '')" ""
expect "second start: the server reads PGDATA again (the synced copy)" "$(q "$c" 'show hba_file')" "$(docker exec "$c" sh -c 'echo $PGDATA')/pg_hba.conf"
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 17: a project that still ships its own 99-sync-pg-hba.sh keeps working"
mkdir -p "$work/synchba"
cat >"$work/synchba/99-sync-pg-hba.sh" <<'EOS'
#!/usr/bin/env bash
set -euo pipefail
cp -f /etc/postgresql/pg_hba.conf "$PGDATA/pg_hba.conf"
chmod 644 "$PGDATA/pg_hba.conf"
EOS
chmod -R 0755 "$work/synchba"
c=$(start 17 --network "$net" -v "$work/synchba:/docker-entrypoint-initdb.d:ro" -e POSTGRES_PASSWORD="$PW")
if ready "$c"; then ok "starts"; else bad "starts"; docker logs "$c" 2>&1 | tail -3 | sed 's/^/      /'; fi
expect "network login with the password works" "$(netlogin "$c" "$PW")" 1
expect "network login without a password is refused" "$(netlogin "$c" '')" ""
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 18: compose's command: [postgres, -c, name=value] reaches the server, on the first start and later"
# the same argv compose's `command:` gives the entrypoint
docker run -d --name "${prefix}-18" -e POSTGRES_PASSWORD="$PW" "$image" postgres -c max_connections=57 -c work_mem=9MB >/dev/null 2>&1
c="${prefix}-18"
for start_no in first second; do
	ready "$c" || bad "$start_no start"
	expect "$start_no start: max_connections" "$(q "$c" 'show max_connections')" 57
	expect "$start_no start: work_mem" "$(q "$c" 'show work_mem')" 9MB
	expect "$start_no start: the image's config file (and so conf.d) is still used" "$(q "$c" 'show config_file')" /etc/postgresql/postgresql.conf
	docker restart "$c" >/dev/null 2>&1
done
docker rm -f -v "$c" >/dev/null 2>&1

echo "== case 19: a command that starts with -c is a postgres command, as for the stock entrypoint"
docker run -d --name "${prefix}-19" -e POSTGRES_PASSWORD="$PW" "$image" -c max_connections=57 >/dev/null 2>&1
c="${prefix}-19"
ready "$c" || bad "starts"
expect "the setting reaches the server" "$(q "$c" 'show max_connections')" 57
expect "the image's config file (and so conf.d) is used" "$(q "$c" 'show config_file')" /etc/postgresql/postgresql.conf
expect "the first start reads the image's pg_hba.conf" "$(q "$c" 'show hba_file')" /etc/postgresql/pg_hba.conf
docker rm -f -v "$c" >/dev/null 2>&1
for flag in --version -V; do
	expect_has "'$flag' still prints the version" "postgres (PostgreSQL) $PG_MAJOR" "$(docker run --rm "$image" $flag 2>/dev/null)"
	expect_has "'postgres $flag' prints the version" "postgres (PostgreSQL) $PG_MAJOR" "$(docker run --rm "$image" postgres $flag 2>/dev/null)"
done

echo
echo "passed: $pass  failed: $fail"
[[ $fail -eq 0 ]]
