#!/bin/sh
# Runs the one-off argv dk builds for an opted-in project (#149 slice 2a) against the real db image
# (images/db), built locally. Not run in CI (it needs a compose project, which db-image.yml does not run). From the repo root:
#   sh images/db/tests/dk-one-offs.sh
# Everything it creates (image, compose project, volumes, temp dir) is removed on exit.
#
# What it shows: dk's helper-wrapped `compose run` one-off reads the two secret files (here mounted at a
# NON-default target, so --secret-file is exercised), writes a 0600 conf owned by postgres, has no
# secret in its environment, and pgBackRest gets past `requires option: repo1-s3-key` to a connection
# error. What it cannot show: a real S3 repository, a successful stanza-create.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
id=$$
image=dk-stub-db-$id
project=dkstub$id
work=$(mktemp -d)
cleanup() {
    docker compose -p "$project" -f "$work/compose.yaml" down -v --remove-orphans >/dev/null 2>&1 || true
    docker image rm -f "$image" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

# shellcheck disable=SC1091
. "$here/../bases.env"
docker build -q -t "$image" --build-arg PG_MAJOR=18 --build-arg "BASE_DIGEST=$BASE_DIGEST_18" "$here/.." >/dev/null

cat >"$work/compose.yaml" <<YAML
services:
  db:
    image: $image
    environment:
      - PGBACKREST_STANZA
      - PGBACKREST_REPO1_TYPE
      - PGBACKREST_REPO1_S3_BUCKET
      - PGBACKREST_REPO1_S3_REGION
      - PGBACKREST_REPO1_S3_ENDPOINT
      - PGBACKREST_REPO1_PATH
      - PGBACKREST_REPO1_STORAGE_VERIFY_TLS
      - PGBACKREST_PG1_PATH=/var/lib/postgresql/data
    volumes:
      - pgdata:/var/lib/postgresql/data
    secrets:
      - pgbackrest_s3_key
      - source: pgbackrest_s3_key_secret
        target: s3_secret_elsewhere
        mode: "0400"
secrets:
  pgbackrest_s3_key:
    environment: PGBR_S3_WRITE_KEY
  pgbackrest_s3_key_secret:
    environment: PGBR_S3_WRITE_SECRET
volumes:
  pgdata:
YAML

# The same project with an image that has no helper (the official postgres image).
sed_image=postgres:18
awk -v img="$sed_image" -v real="$image" '{ if ($1 == "image:") print "    image: " img; else print }' \
    "$work/compose.yaml" >"$work/compose-nohelper.yaml"

cd "$root"
PROJECT=$project WORK=$work IMAGE=$image uv run --no-sync python -I - <<'PY'
import os, subprocess, sys
from pathlib import Path
from types import SimpleNamespace

from catalpa_tooling import pgbackrest_oneoff as oneoff
from catalpa_tooling import pgbackrest_volume_config as vc
from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env_from_compose

work, image = Path(os.environ["WORK"]), os.environ["IMAGE"]
KEY, SECRET = "AKIAEXAMPLEKEY", "examplesecretvalue"
env = {
    "COMPOSE_PROJECT_NAME": os.environ["PROJECT"],
    "PGBR_S3_WRITE_BUCKET": "b", "PGBR_S3_WRITE_REGION": "r", "PGBR_S3_WRITE_KEY": KEY,
    "PGBR_S3_WRITE_SECRET": SECRET, "PGBR_S3_WRITE_REPO_PATH": "/p", "PGBR_S3_WRITE_STANZA": "x",
    "PGBR_S3_WRITE_ENDPOINT": "127.0.0.1:9", "PGBR_S3_WRITE_VERIFY_TLS": "n",
}
compose = str(work / "compose.yaml")
assert apply_pgbackrest_env_from_compose(SimpleNamespace(repo_root=work), compose, env), "not opted in?"
assert env[oneoff.SECRET_FILE_ENV] == "/run/secrets/s3_secret_elsewhere", env.get(oneoff.SECRET_FILE_ENV)
assert oneoff.KEY_FILE_ENV not in env
print("opt-in marker:", {k: v for k, v in env.items() if k.startswith("DK_")})

vc.require_pgbackrest_helper(env, compose_file=compose)
print("helper --version (through the db service's own container): ok")


def one_off(*command):
    return vc.compose_helper_run(env, compose_file=compose, config=None, dk_env_name=None,
                                 command=list(command), capture_output=True, text=True, check=False)


r = one_off("sh", "-c", "id -un; stat -c '%a %U' /etc/pgbackrest/conf.d/10-secret.conf; "
            "env | grep -c -i -E 'S3_KEY|SECRET' || true")
user, mode_owner, leaked = r.stdout.split("\n")[:3]
print(f"one-off runs as {user}; conf mode/owner: {mode_owner}; secret-looking env vars: {leaked}")
assert (r.returncode, user, mode_owner, leaked) == (0, "postgres", "600 postgres", "0"), r
assert KEY not in r.stdout + r.stderr and SECRET not in r.stdout + r.stderr

for label, command in (
    ("probe (pgbackrest info)", ["pgbackrest", "--stanza=x", "--output=json", "info"]),
    ("stanza-create --no-online", ["pgbackrest", "--stanza=x", "--no-online", "stanza-create"]),
):
    r = one_off(*command)
    text = (r.stdout + r.stderr).strip()
    print(f"--- {label}: exit {r.returncode}\n    " + "\n    ".join(text.splitlines()[:3]))
    assert "requires option: repo1-s3-key" not in text, "the one-off did not get the credentials"
    assert KEY not in text and SECRET not in text

# A db image without the helper: stopped with the message (exit 127 inside the container).
nohelper = str(work / "compose-nohelper.yaml")
try:
    vc.require_pgbackrest_helper(env, compose_file=nohelper)
except vc.PgbackrestHelperMissing as exc:
    assert "PGBACKREST_ENV.md#one-off-containers" in str(exc)
    print("image without the helper: stopped with the message")
else:
    sys.exit("postgres:18 has no helper but was accepted")

# An unreachable Docker daemon is "could not check", never "no helper" (it exits 1, not 127).
vc._HELPER_CHECKED.clear()
try:
    vc.require_pgbackrest_helper({**env, "DOCKER_HOST": "tcp://127.0.0.1:1"}, compose_file=compose)
except vc.PgbackrestProbeUnavailable as exc:
    assert "remove the two secrets" not in str(exc) and "could not check" in str(exc)
    print("unreachable daemon: reported as could-not-check")
else:
    sys.exit("an unreachable daemon was not reported")
# Read mode (restore_from) of the same opted-in project: dk's own restore argv passes the READ settings
# as bare -e NAME with the values in the process environment; pgBackRest must see them (here: it gets
# as far as resolving the bucket host), and no value may be in argv.
import subprocess

from catalpa_tooling import pgbackrest_db as pg
from catalpa_tooling.pgbackrest_env import apply_pgbackrest_env_from_compose as apply_env

renv = {
    "COMPOSE_PROJECT_NAME": os.environ["PROJECT"],
    "PGBR_S3_READ_BUCKET": "b", "PGBR_S3_READ_REGION": "r", "PGBR_S3_READ_KEY": KEY,
    "PGBR_S3_READ_SECRET": SECRET, "PGBR_S3_READ_REPO_PATH": "/p", "PGBR_S3_READ_STANZA": "x",
    "PGBR_S3_READ_ENDPOINT": "127.0.0.1:9", "PGBR_S3_READ_VERIFY_TLS": "n",
    "PGBR_LOG_LEVEL_CONSOLE": "detail",
}
assert apply_env(SimpleNamespace(repo_root=work), compose, renv)
assert oneoff.uses_read_variables(renv) and not oneoff.uses_helper(renv)
argv = pg.build_restore_offline_argv(renv, compose_file=compose, extra_pgbackrest_args=["--type=immediate"])
assert KEY not in " ".join(argv) and SECRET not in " ".join(argv), "a value is in argv"
run_env = {**os.environ, **renv, **pg.read_one_off_env(renv)}
r = subprocess.run(argv, env=run_env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
text = r.stdout + r.stderr
print(f"--- read-mode restore one-off: exit {r.returncode}")
print("    " + "\n    ".join(l for l in text.splitlines() if "ERROR" in l or "repo1" in l)[:600])
assert "unable to get address for 'b.127.0.0.1'" in text, "pgBackRest did not get the read settings"
assert "/var/lib/pgbackrest" not in text.split("repo1-path")[-1][:40] and KEY not in text and SECRET not in text
print("read mode: the one-off got the READ settings as variables, no value in argv")
print("OK")
PY
