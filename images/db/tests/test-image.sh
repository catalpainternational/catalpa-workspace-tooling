#!/usr/bin/env bash
# Local test of the catalpa db image (images/db): contract v1 helper, the password-file guard and its leak
# check, the pgBackRest secret-files step and its marker (new name and deprecated alias), the "no init scripts"
# notice, and the data layout of the chosen Postgres major. Needs Docker and network for the build. Not run in
# CI (PR 3 adds that). From the repo root:
#   bash images/db/tests/test-image.sh                 # PG 18 on the pinned digest
#   PG_MAJOR=17 bash images/db/tests/test-image.sh     # PG 17
#   BASE_DIGEST=$(. images/db/bases.env; echo $LEAKY_DIGEST_18) bash images/db/tests/test-image.sh
#                                                       # case 9 must go RED: a leaky base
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
work=$(mktemp -d)
pass=0
fail=0

cleanup() {
	docker ps -aq --filter "name=${prefix}-" | xargs -r docker rm -f -v >/dev/null 2>&1 || true
	docker volume ls -q --filter "name=${prefix}-" | xargs -r docker volume rm -f >/dev/null 2>&1 || true
	docker image rm -f "$image" >/dev/null 2>&1 || true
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

echo "== build the image (PG $PG_MAJOR, base $BASE_DIGEST)"
docker build -q -t "$image" --build-arg "PG_MAJOR=$PG_MAJOR" --build-arg "BASE_DIGEST=$BASE_DIGEST" "$src" >/dev/null || {
	echo "build failed"
	exit 2
}
expect "server major matches PG_MAJOR" "$(docker run --rm --entrypoint sh "$image" -c 'postgres --version' | sed -E 's/.* ([0-9]+)\.[0-9]+.*/\1/')" "$PG_MAJOR"
expect "base is Debian trixie" "$(docker run --rm --entrypoint sh "$image" -c '. /etc/os-release; echo $VERSION_CODENAME')" trixie
expect "no USER line: the image runs as root" "$(docker run --rm --entrypoint id "$image" -u)" 0
labels=$(docker inspect -f '{{json .Config.Labels}}' "$image")
expect_has "label io.catalpa.db.contract=1" '"io.catalpa.db.contract":"1"' "$labels"
expect_has "label io.catalpa.db.flavour=plain" '"io.catalpa.db.flavour":"plain"' "$labels"
expect_has "label io.catalpa.db.pg-major=$PG_MAJOR" "\"io.catalpa.db.pg-major\":\"$PG_MAJOR\"" "$labels"
expect_has "label org.opencontainers.image.version" 'org.opencontainers.image.version' "$labels"

echo "== helper (contract v1)"
expect "helper reports contract version 1" "$(docker run --rm --entrypoint /usr/local/bin/pgbackrest-secret-conf "$image" --version)" 1
if docker run --rm --entrypoint sh -v "$here:/t:ro" "$image" /t/helper-test.sh >"$work/helper.log" 2>&1; then
	ok "the helper's own suite passes in the real image ($(grep -c '^PASS' "$work/helper.log") cases)"
else
	bad "the helper's own suite passes in the real image"
	grep '^FAIL' "$work/helper.log" | sed 's/^/      /'
fi

echo "== case 1: no init scripts, no backups: starts, prints the notice once"
c=$(start 1 -v "$work/secrets:/run/secrets:ro" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password)
if ready "$c"; then ok "starts"; else bad "starts"; fi
logs=$(docker logs "$c" 2>&1)
expect_has "notice: no init scripts" "has no *.sh" "$logs"
docker restart "$c" >/dev/null 2>&1
ready "$c" || true
expect "the notice is printed at first init only" "$(docker logs "$c" 2>&1 | grep -c 'has no \*.sh')" 1
expect_has "pg_hba.conf of the image is the one in PGDATA" "scram-sha-256" "$(docker exec "$c" cat "$(docker exec "$c" sh -c 'echo $PGDATA')/pg_hba.conf")"
echo "== case 9: password file, fresh cluster: the password is in no process environment"
envl=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c")
expect_has "POSTGRES_PASSWORD_FILE points at the secret" "POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password" "$envl"
expect "no POSTGRES_PASSWORD variable in the container config" "$(grep -c '^POSTGRES_PASSWORD=' <<<"$envl" || true)" 0
expect_not "password not in docker inspect" "$PW" "$(docker inspect "$c")"
read -r nread leak < <(proc_scan "$c" "$PW")
if [[ ${nread:-0} -ge 3 ]]; then ok "read $nread process environments as postgres"; else bad "read $nread process environments as postgres (too few)"; fi
expect "password in no process environment" "${leak:-?}" 0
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
expect_has "warning says what to set" "CATALPA_PGBACKREST_SECRET_FILES=1" "$(docker logs "$c" 2>&1)"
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

echo
echo "passed: $pass  failed: $fail"
[[ $fail -eq 0 ]]
