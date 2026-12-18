#!/bin/sh
# dk's own `db` helpers against a real postgres:18 with the superuser password only as a file
# (#149 slice 7). Not run in CI (needs Docker and the postgres:18 image). From the repo root:
#   sh docs/postgres-password-file/test-dk-db-helpers.sh
# Everything it creates (compose project, volumes, temp dir) is removed on exit. Dummy values only.
#
# What it shows, for two stacks:
#   file : POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password, no POSTGRES_PASSWORD anywhere in the
#          container: dk's drop/create (`run_drop_create_app_database`) and pg_dump (`run_pg_dump`)
#          connect over TCP (scram, so a password really is needed), and neither `docker inspect` nor
#          any process's /proc/<pid>/environ (read as `postgres`, the server's own user) holds it.
#   env  : the old way, POSTGRES_PASSWORD in the environment: the same two helpers still work.
# What it cannot show: the Bero db image, a quadlet host, pg_restore of a real dump.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
id=$$
work=$(mktemp -d)
pw="dummy-pw-$id-not-a-secret"
projects=""
cleanup() {
    for p in $projects; do
        docker compose -p "$p" -f "$work/$p.yaml" down -v --remove-orphans >/dev/null 2>&1 || true
    done
    rm -rf "$work"
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

run_dk() { # compose-file; env var POSTGRES_PASSWORD is passed to compose only when set by the caller
    (cd "$root" && uv run --no-sync python - "$1" <<'PY'
import sys
from catalpa_tooling import pgbackrest_db as pg
f = sys.argv[1]
assert pg.run_drop_create_app_database(f, {}) == 0, "drop/create failed"
dump = pg.run_pg_dump(f, {}, ["--schema-only"])
assert dump == 0, "pg_dump failed"
PY
    )
}

stack() { # name mode
    name=$1 mode=$2
    projects="$projects $name"
    if [ "$mode" = file ]; then
        pwblock="      POSTGRES_PASSWORD_FILE: /run/secrets/postgres_password
    secrets: [postgres_password]"
        secrets="secrets:
  postgres_password:
    environment: DK_TEST_PGPW"
    else
        pwblock="      POSTGRES_PASSWORD: \${DK_TEST_PGPW}"
        secrets=""
    fi
    cat >"$work/$name.yaml" <<YAML
name: $name
services:
  db:
    image: postgres:18
    environment:
      DJANGO_DB: appdb
      DJANGO_DB_USER: appuser
$pwblock
$secrets
YAML
    export DK_TEST_PGPW="$pw"
    docker compose -p "$name" -f "$work/$name.yaml" up -d --wait >/dev/null
    # the init server listens on the socket only; TCP answering means the real server is up
    n=0
    until docker compose -p "$name" -f "$work/$name.yaml" exec -T db pg_isready -q -h 127.0.0.1; do
        n=$((n + 1)); [ "$n" -lt 60 ] || fail "postgres did not come up"; sleep 1
    done
    # the app role (the helpers create the database owned by it)
    docker compose -p "$name" -f "$work/$name.yaml" exec -T db psql -U postgres -c "CREATE ROLE appuser LOGIN" >/dev/null
}

# --- file only ---------------------------------------------------------------------------------
stack dkpwfile "$(echo file)"
f="$work/dkpwfile.yaml"
cid=$(docker compose -p dkpwfile -f "$f" ps -q db)
docker inspect "$cid" | grep -q "$pw" && fail "the password is in docker inspect"
ok "file: password not in docker inspect"
docker compose -p dkpwfile -f "$f" exec -T -u postgres db sh -c 'cat /proc/*/environ 2>/dev/null' | tr '\0' '\n' | grep -q "$pw" \
    && fail "the password is in a process environment (read as postgres)"
ok "file: password in no process environment visible to postgres"
docker compose -p dkpwfile -f "$f" exec -T db sh -c 'test -z "${POSTGRES_PASSWORD-}"' || fail "POSTGRES_PASSWORD is set in the db container"
# The stock image trusts 127.0.0.1 (initdb's default), which is where dk's snippets connect, so
# the helpers below would pass with no password at all. To prove the password really is read from
# the file, use dk's fragment against the container's own address, which asks for scram.
frag=$(cd "$root" && uv run --no-sync python -c 'from catalpa_tooling.db_password import PGPASSWORD_EXPORT as e; print(e)')
via_ip="psql -w -h \$(hostname -i) -U postgres -Atc 'select 42'"
out=$(docker compose -p dkpwfile -f "$f" exec -T db sh -c "PGPASSWORD= $via_ip" 2>&1 || true)
[ "$out" = 42 ] && fail "control: a connect from the container's address without a password worked"
ok "file: control: scram refuses a connect without the password"
out=$(docker compose -p dkpwfile -f "$f" exec -T db sh -c "$frag $via_ip" 2>&1) || fail "dk's fragment could not connect: $out"
[ "$out" = 42 ] || fail "unexpected output from the fragment's connect"
ok "file: dk's fragment reads the file and authenticates over scram"
run_dk "$f" >/dev/null 2>"$work/err.txt" || { cat "$work/err.txt" >&2; fail "dk's helpers failed with the password only in the file"; }
ok "file: dk drop/create + pg_dump work with POSTGRES_PASSWORD absent from the container"
grep -q "$pw" "$work/err.txt" && fail "dk printed the password"
ok "file: dk printed no password"

# --- env only (a project not migrated yet) -------------------------------------------------------
stack dkpwenv env
f="$work/dkpwenv.yaml"
run_dk "$f" >/dev/null 2>"$work/err.txt" || { cat "$work/err.txt" >&2; fail "dk's helpers failed with the password only in the environment"; }
out=$(docker compose -p dkpwenv -f "$f" exec -T db sh -c "$frag $via_ip" 2>&1) || fail "env: the fragment could not connect: $out"
ok "env: dk's fragment authenticates over scram from the environment variable"
ok "env: dk drop/create + pg_dump still work with POSTGRES_PASSWORD in the environment"
echo "all passed"
