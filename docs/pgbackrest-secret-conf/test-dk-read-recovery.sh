#!/bin/sh
# Real-Docker check of the recovery step of a compose read-mode restore (#149, slice 2a): during the ONE
# recreate that lets PostgreSQL recover, `db` holds the READ settings (the key and secret only as mounted
# secret files); after it, `db` is recreated without them. Dummy credentials, the local-e2e stub image, no S3.
# From the repo root:   sh docs/pgbackrest-secret-conf/test-dk-read-recovery.sh
# Everything it creates (image, project, volumes, temp dir) is removed on exit.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
id=$$
image=dk-stub-recovery-$id
project=dkrecovery$id
work=$(mktemp -d)
cleanup() {
    docker compose -p "$project" -f "$work/compose.yaml" down -v --remove-orphans >/dev/null 2>&1 || true
    docker image rm -f "$image" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

docker build -q -t "$image" "$here/local-e2e" >/dev/null
awk -v img="$image" '{ if ($1 == "image:") print "    image: " img; else print }' \
    "$here/local-e2e/compose.yml" >"$work/compose.yaml"

cd "$root"
PROJECT=$project WORK=$work uv run --no-sync python -I - <<'PY'
import os, subprocess, sys, time
from pathlib import Path

from catalpa_tooling import pgbackrest_db as pg
from catalpa_tooling import pgbackrest_oneoff as oneoff
from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env, pgbackrest_recovery_env

compose = str(Path(os.environ["WORK"]) / "compose.yaml")
project = os.environ["PROJECT"]
KEY, SECRET = "AKIAEXAMPLEKEY", "examplesecretvalue"
env = {
    "COMPOSE_PROJECT_NAME": project,
    "PGBR_S3_READ_BUCKET": "b", "PGBR_S3_READ_REGION": "r", "PGBR_S3_READ_KEY": KEY,
    "PGBR_S3_READ_SECRET": SECRET, "PGBR_S3_READ_REPO_PATH": "/p", "PGBR_S3_READ_STANZA": "x",
    "PGBR_S3_READ_ENDPOINT": "127.0.0.1:9", "PGBR_S3_READ_VERIFY_TLS": "n",
}
cfg = subprocess.run(["docker", "compose", "-f", compose, "config", "--format", "json"],
                     capture_output=True, text=True, check=True, env={**os.environ, "PGBR_S3_WRITE_KEY": "", "PGBR_S3_WRITE_SECRET": ""})
import json
assert apply_pgbackrest_env(json.loads(cfg.stdout), env)
assert oneoff.uses_read_variables(env)
recovery = pgbackrest_recovery_env(env)
assert "PGBACKREST_REPO1_S3_KEY" not in recovery and recovery["PGBR_S3_WRITE_KEY"] == KEY


def sh(*args):
    return subprocess.run(["docker", "exec", f"{project}-db-1", *args], capture_output=True, text=True)


def wait_ready():
    for _ in range(90):
        if sh("pg_isready", "-q", "-h", "/var/run/postgresql").returncode == 0:
            return
        time.sleep(1)
    sys.exit("db did not become ready")


def inspect_env():
    return subprocess.run(["docker", "inspect", "-f", "{{.Config.Env}}", f"{project}-db-1"],
                          capture_output=True, text=True, check=True).stdout


# 1. the recovery recreate: dk's own function, the values only in the process environment
assert pg._compose_up_db(compose, env, force_recreate=True, extra_env=recovery) == 0
wait_ready()
conf = sh("stat", "-c", "%a %U", "/etc/pgbackrest/conf.d/10-secret.conf").stdout.strip()
live = sh("env").stdout
print(f"recovery step: conf file '{conf}'; PGBACKREST_REPO1_S3_BUCKET in env: {'PGBACKREST_REPO1_S3_BUCKET=b' in live}")
assert conf == "600 postgres", conf
assert "PGBACKREST_REPO1_S3_BUCKET=b" in live and "PGBACKREST_STANZA=x" in live
for text, where in ((live, "env"), (inspect_env(), "docker inspect")):
    assert KEY not in text and SECRET not in text, f"the read key/secret is in {where}"
assert "S3_KEY" not in live, "a key variable is in db's env"
secret_files = sh("sh", "-c", "ls /run/secrets").stdout.split()
print("recovery step: secret files:", secret_files)
assert len(secret_files) == 2
# the helper's conf has the read key, readable by postgres only
assert KEY in sh("cat", "/etc/pgbackrest/conf.d/10-secret.conf").stdout

# 2. the final recreate, without them
assert pg._compose_up_db(compose, env, force_recreate=True) == 0
wait_ready()
live = sh("env").stdout
print(f"final state: conf file present: {sh('test', '-e', '/etc/pgbackrest/conf.d/10-secret.conf').returncode == 0}; "
      f"bucket in env: {'PGBACKREST_REPO1_S3_BUCKET=b' in live}; secret files: {sh('sh', '-c', 'ls /run/secrets 2>/dev/null').stdout.split()}")
assert sh("test", "-e", "/etc/pgbackrest/conf.d/10-secret.conf").returncode != 0
assert "PGBACKREST_REPO1_S3_BUCKET=b" not in live and "PGBACKREST_STANZA=x" not in live
assert not sh("sh", "-c", "ls /run/secrets 2>/dev/null").stdout.split()
for text in (live, inspect_env()):
    assert KEY not in text and SECRET not in text
print("OK")
PY
