#!/usr/bin/env bash
# Local, real-Docker check of #149 slice 4 (restic reads its secrets from files). No S3 account:
# a restic `rest-server` container stands in for the repository, and a small fake S3 endpoint
# shows that restic signs requests with the key from the AWS credentials file.
# Run from the repo root:  bash docs/restic-secret-files/local-e2e.sh
# It creates volumes and containers named dkrs-<pid>-* and removes them on exit. Values are made up.
# Needs the images restic/restic:0.18.1, restic/rest-server and alpine:3.21, and `uv sync`.
set -euo pipefail
cd "$(dirname "$0")/../.."
ID="dkrs-$$"
PW="pw-SECRET-$$"
AK="AKIAFAKEKEY$$"
SK="fake-secret-key-$$"
WORK="$(mktemp -d)"
FAKE_S3_PID=""
cleanup() {
  [ -n "$FAKE_S3_PID" ] && kill "$FAKE_S3_PID" 2>/dev/null || true
  docker rm -f "$ID-srv" "$ID-sleep" >/dev/null 2>&1 || true
  docker volume rm -f "$ID-data" "$ID-restore" "$ID-secrets" "${ID}_django_media" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
RESTIC=restic/restic:0.18.1
say() { printf '\n== %s\n' "$*"; }

say "A restic rest-server stands in for the repository (default bridge, reached by --add-host)"
docker run -d --name "$ID-srv" -e OPTIONS=--no-auth restic/rest-server >/dev/null
sleep 2
SRV_IP="$(docker inspect -f '{{(index .NetworkSettings.Networks "bridge").IPAddress}}' "$ID-srv")"
REPO_URL="rest:http://dkrs-srv:8000/"

say "Some data to back up"
docker volume create "$ID-data" >/dev/null
docker run --rm -v "$ID-data:/d" alpine:3.21 sh -c 'echo hello > /d/a.txt; mkdir /d/sub; echo world > /d/sub/b.txt'

say "1. dk's own one-offs (restic_files._docker_run_restic, secret_files=True): init, backup, snapshots, restore"
dk_restic() {  # <mounts-kind> restic-args...: dk's docker run, with the stand-in server's address added
  uv run --no-sync python - "$@" <<PY
import sys
from catalpa_tooling import restic_files as r
orig = r.run_cmd
def with_host(cmd, **kw):
    cmd = list(cmd)
    if cmd[:3] == ["docker", "run", "--rm"] and "$RESTIC" in cmd:
        cmd[3:3] = ["--add-host", "dkrs-srv:$SRV_IP"]
    return orig(cmd, **kw)
r.run_cmd = with_host
env = {"RESTIC_WRITE_REPOSITORY": "$REPO_URL", "RESTIC_WRITE_PASSWORD": "$PW", "COMPOSE_PROJECT_NAME": "x"}
kind, argv = sys.argv[1], sys.argv[2:]
mounts = {"restore": [("$ID-restore", "/restore", False)], "backup": [("$ID-data", "/backup/data", True)]}.get(kind, [])
sys.exit(r._docker_run_restic(env, mounts, argv, secret_files=True))
PY
}
dk_restic none init
dk_restic backup backup /backup/data
dk_restic none snapshots
docker volume create "$ID-restore" >/dev/null
dk_restic restore restore latest --target /restore
docker run --rm -v "$ID-restore:/r" alpine:3.21 sh -c 'find /r -type f | sort; cat /r/backup/data/a.txt'
echo "throwaway secret volumes left behind by dk: $(docker volume ls -q | grep -c '^dk-restic-secrets-' || true)"

say "2. The container environment and docker inspect hold no secret (a running container shaped like dk's one-off)"
docker volume create "$ID-secrets" >/dev/null
printf '%s' "$REPO_URL" > "$WORK/restic_repository"
printf '%s' "$PW" > "$WORK/restic_password"
printf '[default]\naws_access_key_id = %s\naws_secret_access_key = %s\n' "$AK" "$SK" > "$WORK/aws_credentials"
tar -C "$WORK" -cf - restic_repository restic_password aws_credentials | docker run --rm -i -v "$ID-secrets:/s" alpine:3.21 tar x -C /s
docker run -d --name "$ID-sleep" --add-host "dkrs-srv:$SRV_IP" -v "$ID-secrets:/run/secrets:ro" \
  -e RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository -e RESTIC_PASSWORD_FILE=/run/secrets/restic_password \
  -e AWS_SHARED_CREDENTIALS_FILE=/run/secrets/aws_credentials -e AWS_DEFAULT_REGION=sgp1 \
  --entrypoint sleep "$RESTIC" 300 >/dev/null
echo "Config.Env (names only):"
docker inspect "$ID-sleep" --format '{{range .Config.Env}}{{println .}}{{end}}' | cut -d= -f1 | sort | grep -v '^$'
for needle in "$PW" "$AK" "$SK"; do
  n_inspect="$(docker inspect "$ID-sleep" | grep -c -- "$needle" || true)"
  n_environ="$(docker exec "$ID-sleep" sh -c "cat /proc/1/environ | tr '\\0' '\\n' | grep -c -- '$needle'" || true)"
  n_env="$(docker exec "$ID-sleep" env | grep -c -- "$needle" || true)"
  echo "value $(printf '%s' "$needle" | cut -c1-4)...: in docker inspect: $n_inspect, /proc/1/environ: $n_environ, env: $n_env"
done
echo "restic reads the files:"
docker exec "$ID-sleep" restic --no-lock snapshots | tail -3
docker exec "$ID-sleep" sh -c 'touch /run/secrets/x 2>&1 || true'

say "3. The AWS credentials file is honoured: a fake S3 endpoint that prints the access key id restic signs with"
cat > "$WORK/fake_s3.py" <<'PY'
import http.server, re, sys
class H(http.server.BaseHTTPRequestHandler):
    def _any(self):
        auth = self.headers.get("Authorization", "")
        m = re.search(r"Credential=([^/,]+)/", auth)
        print("request signed with access key id:", m.group(1) if m else "(no Authorization header: anonymous)", flush=True)
        self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
    do_GET = do_HEAD = do_PUT = do_POST = _any
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("0.0.0.0", 0), H)
print(srv.server_address[1], flush=True)
srv.serve_forever()
PY
python3 "$WORK/fake_s3.py" > "$WORK/fake_s3.log" 2>&1 &
FAKE_S3_PID=$!
sleep 1
PORT="$(head -1 "$WORK/fake_s3.log")"
before="$(wc -l < "$WORK/fake_s3.log")"
docker exec "$ID-sleep" sh -c "unset RESTIC_REPOSITORY_FILE; restic -r s3:http://host.docker.internal:$PORT/bucket --no-lock --retry-lock 0s snapshots 2>&1 | head -2" || true
echo "with the file: $(tail -n +$((before + 1)) "$WORK/fake_s3.log" | sort -u | head -2)"
before="$(wc -l < "$WORK/fake_s3.log")"
docker exec "$ID-sleep" sh -c "unset RESTIC_REPOSITORY_FILE AWS_SHARED_CREDENTIALS_FILE; restic -r s3:http://host.docker.internal:$PORT/bucket --no-lock --retry-lock 0s snapshots 2>&1 | head -2" || true
echo "without the file: $(tail -n +$((before + 1)) "$WORK/fake_s3.log" | sort -u | head -2)"

say "4. The rendered backup script (src/catalpa_tooling/systemd/restic-files-backup.sh) with the pushed files on the host"
HOSTDIR="$WORK/restic-secrets"
mkdir -p "$HOSTDIR"
printf '%s' "$REPO_URL" > "$HOSTDIR/restic_repository"
printf '%s\n' "$PW" > "$HOSTDIR/restic_password"      # a trailing newline, as an editor leaves one
printf 'AWS_DEFAULT_REGION=sgp1\n' > "$HOSTDIR/region.env"
chmod 700 "$HOSTDIR"; chmod 600 "$HOSTDIR"/*
docker volume create "${ID}_django_media" >/dev/null
docker run --rm -v "${ID}_django_media:/d" alpine:3.21 sh -c 'echo from-the-unit > /d/unit.txt'
COMPOSE_PROJECT_NAME="$ID" RESTIC_FILES_DATA_VOLUME=django_media RESTIC_SECRETS_DIR="$HOSTDIR" RESTIC_IMAGE="$RESTIC" \
  DOCKER_ADD_HOST="dkrs-srv:$SRV_IP" bash src/catalpa_tooling/systemd/restic-files-backup.sh 2>&1 | tail -6
echo "-- same script, a secret file missing:"
mv "$HOSTDIR/restic_password" "$HOSTDIR/restic_password.away"
COMPOSE_PROJECT_NAME="$ID" RESTIC_SECRETS_DIR="$HOSTDIR" bash src/catalpa_tooling/systemd/restic-files-backup.sh 2>&1 | tail -2 || true
mv "$HOSTDIR/restic_password.away" "$HOSTDIR/restic_password"

say "5. password and repository file with and without a trailing newline (restic 0.18.1)"
for nl in "" '\n'; do
  printf "%b" "$REPO_URL$nl" > "$HOSTDIR/restic_repository"
  printf "%b" "$PW$nl" > "$HOSTDIR/restic_password"
  echo "-- trailing newline: ${nl:-no}"
  docker run --rm --add-host "dkrs-srv:$SRV_IP" -v "$HOSTDIR:/run/secrets:ro" \
    -e RESTIC_REPOSITORY_FILE=/run/secrets/restic_repository -e RESTIC_PASSWORD_FILE=/run/secrets/restic_password \
    "$RESTIC" --no-lock snapshots 2>&1 | tail -4
done
say "6. Cleanup of the throwaway secrets volume: a killed dk must not leave secrets on the Docker host"
cat > "$WORK/hang.py" <<PY
import signal, sys
from catalpa_tooling import restic_files as r
signal.signal(signal.SIGINT, signal.default_int_handler)   # a background job in a script ignores SIGINT by default
# an unreachable repository: restic retries for minutes, so the container stays up until it is killed
env = {"RESTIC_WRITE_REPOSITORY": "rest:http://10.255.255.1:8000/", "RESTIC_WRITE_PASSWORD": "$PW", "COMPOSE_PROJECT_NAME": "x"}
sys.exit(r._docker_run_restic(env, [], ["snapshots"], secret_files=True))
PY
wait_container() { for _ in $(seq 1 60); do docker ps --format '{{.Names}}' | grep -q '^dk-restic-[0-9a-f]*$' && return 0; sleep 1; done; return 1; }
leftovers() { echo "  restic containers: $(docker ps -a --format '{{.Names}}' | grep -c '^dk-restic-[0-9a-f]*$' || true), labelled secrets volumes: $(docker volume ls -q --filter label=com.catalpa.dk=restic-secrets | wc -l | tr -d ' ')"; }
echo "-- SIGTERM to dk while restic runs: the container is removed, then the volume"
uv run --no-sync python "$WORK/hang.py" > "$WORK/hang.log" 2>&1 &
HP=$!
wait_container; leftovers
kill -TERM "$HP"; wait "$HP" 2>/dev/null || true
leftovers
echo "-- SIGINT (Ctrl-C):"
uv run --no-sync python "$WORK/hang.py" > "$WORK/hang.log" 2>&1 &
HP=$!
wait_container
kill -INT "$HP"; wait "$HP" 2>/dev/null || true
leftovers
echo "-- SIGKILL to dk (cannot be caught): the volume and the container are left behind ..."
uv run --no-sync python "$WORK/hang.py" > "$WORK/hang.log" 2>&1 &
HP=$!
wait_container
pkill -KILL -P "$HP" 2>/dev/null || true; kill -KILL "$HP"; wait "$HP" 2>/dev/null || true
leftovers
echo "-- ... the next dk run's sweep leaves a volume that is still in use alone (container still running):"
DK_RESTIC_SECRETS_SWEEP_MIN_AGE=0 dk_restic none version >/dev/null 2>&1
leftovers
echo "-- ... and removes it once the orphaned container is gone:"
docker rm -f $(docker ps -aq --filter name='^dk-restic-[0-9a-f]*$') >/dev/null 2>&1 || true
DK_RESTIC_SECRETS_SWEEP_MIN_AGE=0 dk_restic none version 2>&1 | grep -E "leftover|^restic [0-9]" | cut -c1-120
leftovers

say "done"
