#!/bin/sh
# Real-Docker run of dk's whole read-mode `db restore` for an opted-in compose project (#149, slice 2a), with a
# POSIX pgBackRest repository in a Docker volume instead of S3 (the only substitution: the repository settings
# of the one-offs). From the repo root:   sh docs/pgbackrest-secret-conf/test-dk-read-recovery.sh
#
# 1. a source cluster (stub image = postgres:18 + pgBackRest + the reference helper) is backed up to the repo,
#    with WAL archived after the backup (a row the backup does not contain);
# 2. dk's run_restore_offline restores into an empty PGDATA volume (restore one-off), replays the WAL in a second
#    one-off (temporary PostgreSQL, archive-get, promote, stop), then recreates `db` ONCE, normally;
# 3. checks: the cluster is promoted and has both rows; the final `db` container has no PGBACKREST_REPO1_S3_*, no
#    secret files, no conf file, no key in `env` or `docker inspect`.
# What it cannot show: S3 itself (credentials are dummies and unused), the real Bero image/entrypoint, Podman.
# Everything it creates (image, project, volumes, temp dir) is removed on exit.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
id=$$
image=dk-stub-replay-$id
project=dkreplay$id
work=$(mktemp -d)
cleanup() {
    docker compose -p "$project" -f "$work/compose.yaml" down -v --remove-orphans >/dev/null 2>&1 || true
    docker volume rm -f "${project}_srcdata" "${project}_repo" >/dev/null 2>&1 || true
    docker image rm -f "$image" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

docker build -q -t "$image" "$here/local-e2e" >/dev/null
cat >"$work/compose.yaml" <<YAML
services:
  db:
    image: $image
    command: [postgres, -c, wal_level=replica, -c, archive_mode=on, -c, "archive_command=pgbackrest archive-push %p"]
    environment:
      POSTGRES_HOST_AUTH_METHOD: trust
      PGBACKREST_PG1_PATH: /var/lib/postgresql/18/docker
      PGBACKREST_REPO1_TYPE:
      PGBACKREST_STANZA:
      PGBACKREST_REPO1_S3_BUCKET:
      PGBACKREST_REPO1_PATH:
    volumes:
      - postgres_data:/var/lib/postgresql
      - repo:/repo
    secrets: [pgbackrest_s3_key, pgbackrest_s3_key_secret]
secrets:
  pgbackrest_s3_key: {environment: PGBR_S3_WRITE_KEY}
  pgbackrest_s3_key_secret: {environment: PGBR_S3_WRITE_SECRET}
volumes:
  postgres_data:
  repo:
    name: ${project}_repo
YAML

# 1. the source: a cluster with a backup and archived WAL after it
docker volume create "${project}_srcdata" >/dev/null
docker run --rm -u root --entrypoint chown -v "${project}_repo:/repo" "$image" postgres /repo
cat >"$work/source.sh" <<'SRC'
set -e
D=/var/lib/postgresql/18/docker
mkdir -p -m 700 $D && initdb -D $D >/dev/null
cat >>$D/postgresql.conf <<CONF
archive_mode = on
archive_command = 'pgbackrest --stanza=x archive-push %p'
listen_addresses = ''
CONF
pg_ctl -s -D $D -w start
pgbackrest --stanza=x stanza-create
psql -X -q -c "create table dk_marker as select 1 as i"
pgbackrest --stanza=x --type=full backup
psql -X -q -c "create table dk_after (i int)"
psql -X -q -c "select pg_switch_wal()" >/dev/null
sleep 3
pg_ctl -s -D $D -m fast -w stop
SRC
docker run --rm -u postgres --entrypoint sh \
    -e PGBACKREST_REPO1_TYPE=posix -e PGBACKREST_REPO1_PATH=/repo -e PGBACKREST_STANZA=x \
    -e PGBACKREST_PG1_PATH=/var/lib/postgresql/18/docker -e PGBACKREST_REPO1_BUNDLE=y \
    -v "${project}_srcdata:/var/lib/postgresql" -v "${project}_repo:/repo" -v "$work/source.sh:/source.sh:ro" \
    "$image" /source.sh >/dev/null
echo "source: backup taken, WAL archived after it"

cd "$root"
PROJECT=$project WORK=$work uv run --no-sync python -I - <<'PY'
import json, os, subprocess, sys
from pathlib import Path

from catalpa_tooling import pgbackrest_db as pg
from catalpa_tooling import pgbackrest_oneoff as oneoff
from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env

compose = str(Path(os.environ["WORK"]) / "compose.yaml")
project = os.environ["PROJECT"]
KEY, SECRET = "AKIAEXAMPLEKEY", "examplesecretvalue"
env = {
    "COMPOSE_PROJECT_NAME": project,
    "PGBR_S3_READ_BUCKET": "b", "PGBR_S3_READ_REGION": "r", "PGBR_S3_READ_KEY": KEY,
    "PGBR_S3_READ_SECRET": SECRET, "PGBR_S3_READ_REPO_PATH": "/repo", "PGBR_S3_READ_STANZA": "x",
}
cfg = subprocess.run(["docker", "compose", "-f", compose, "config", "--format", "json"], capture_output=True,
                     text=True, check=True, env={**os.environ, "PGBR_S3_WRITE_KEY": "", "PGBR_S3_WRITE_SECRET": ""})
assert apply_pgbackrest_env(json.loads(cfg.stdout), env) and oneoff.uses_read_variables(env)

# The one substitution: the repository of the one-offs is the POSIX repo volume, not S3. Everything else
# (argv, bare -e names, the flow, the recreate) is dk's own.
real = pg.read_one_off_env


def posix_env(e, config=None):
    out = {k: v for k, v in real(e, config).items() if "S3" not in k and k != "PGBACKREST_REPO1_TYPE"}
    return {**out, "PGBACKREST_REPO1_TYPE": "posix", "PGBACKREST_REPO1_PATH": "/repo",
            "PGBACKREST_PG1_PATH": "/var/lib/postgresql/18/docker",
            "PGBACKREST_REPO1_S3_KEY": KEY, "PGBACKREST_REPO1_S3_KEY_SECRET": SECRET}  # present, unused: as the real one-offs


pg.read_one_off_env = posix_env
name = f"{project}-db-1"


def sh(*a):
    return subprocess.run(["docker", "exec", name, *a], capture_output=True, text=True)


def cluster():
    return sh("psql", "-U", "postgres", "-tA", "-c",
              "select to_regclass('public.dk_marker'), to_regclass('public.dk_after'), pg_is_in_recovery()").stdout.strip()


# a) --type=immediate: only the backup's own consistent point; dk adds --target-action=promote
rc = pg.run_restore_offline(env, compose_file=compose, env_name="reader", skip_confirm=True,
                            extra_pgbackrest_args=["--type=immediate"])
print("run_restore_offline (--type=immediate) exit:", rc, "cluster:", cluster())
assert rc == 0 and cluster() == "dk_marker||f"  # promoted and writable, the later table is not there

# The restored `db` has no repository, so its archive_command fails and a shutdown can outlast `compose stop`'s
# 10 s default (a stale postmaster.pid then stops the next restore: pgBackRest [038]). Not part of what is tested
# here, so stop it patiently before restoring again.
subprocess.run(["docker", "compose", "-f", compose, "stop", "-t", "120", "db"], check=True, capture_output=True,
               env={**os.environ, "COMPOSE_PROJECT_NAME": project})

# b) no --type: the archived WAL after the backup is replayed through archive-get, then promoted
rc = pg.run_restore_offline(env, compose_file=compose, env_name="reader", skip_confirm=True)
print("run_restore_offline (latest) exit:", rc, "cluster:", cluster())
assert rc == 0 and cluster() == "dk_marker|dk_after|f"

# c) a replay that really fails (the restore worked, the replay's repository is unreadable) does not start db
real_script = oneoff.replay_wal_script
oneoff.replay_wal_script = lambda src: "export PGBACKREST_REPO1_PATH=/nonexistent; " + real_script(src)
subprocess.run(["docker", "compose", "-f", compose, "stop", "-t", "120", "db"], check=True, capture_output=True,
               env={**os.environ, "COMPOSE_PROJECT_NAME": project})
rc = pg.run_restore_offline(env, compose_file=compose, env_name="reader", skip_confirm=True)
oneoff.replay_wal_script = real_script
print("run_restore_offline (replay fails) exit:", rc)
assert rc != 0
state = subprocess.run(["docker", "ps", "-q", "--filter", f"name={name}"], capture_output=True, text=True).stdout.strip()
assert not state, "db was started after a failed restore"
rc = pg.run_restore_offline(env, compose_file=compose, env_name="reader", skip_confirm=True,
                            extra_pgbackrest_args=["--type=immediate"])
assert rc == 0 and cluster() == "dk_marker||f"

assert sh("psql", "-U", "postgres", "-tA", "-c", "create table dk_w (i int)").returncode == 0

live = sh("env").stdout
inspect = subprocess.run(["docker", "inspect", "-f", "{{.Config.Env}} {{.HostConfig.Binds}}", name],
                         capture_output=True, text=True, check=True).stdout
secrets = sh("sh", "-c", "ls /run/secrets 2>/dev/null").stdout.split()
conf = sh("sh", "-c", "ls /etc/pgbackrest/conf.d").stdout.split()
print(f"final db: secret files={secrets}; conf.d={conf}; PGBACKREST_REPO1_S3 vars={live.count('PGBACKREST_REPO1_S3')}")
assert not secrets and "10-secret.conf" not in conf and "PGBACKREST_REPO1_S3" not in live
for text in (live, inspect):
    assert KEY not in text and SECRET not in text
ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}",
                      "--filter", "label=com.docker.compose.oneoff=True"], capture_output=True, text=True).stdout.split()
assert not ids, "a one-off container was left behind"
print("OK")
PY
