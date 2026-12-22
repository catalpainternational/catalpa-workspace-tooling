#!/usr/bin/env bash
# Rehearsal of a db image release against a throwaway local registry (pull requests; see db-image-publish.yml). Runs the
# real publish-image.sh through the situations that matter, and fails if any of them behaves wrongly:
#   1 a publish that fails partway (arch tags pushed, no manifest list)      -> the immutable list tag is absent
#   2 "re-run failed jobs" of that release                                   -> finishes; moving tag set
#   3 the same release again                                                 -> succeeds, pushes nothing
#   4 an OLDER stable release published afterwards                           -> succeeds; moving tag NOT moved backwards
#   5 the same release tag with a different image (digests differ)           -> FAILS, tags untouched
#   6 a registry that cannot be asked (auth/network error)                   -> FAILS, never "absent"
#   7 a NEWER release                                                        -> moving tag moves
# Env: PG, ARTIFACTS (as for publish-image.sh), REG (default localhost:5000).
set -euo pipefail
: "${PG:?}" "${ARTIFACTS:?}"
REG=${REG:-localhost:5000}
# Never anything but a local registry: the workflow-level DEST_REPO (ghcr.io) is deliberately NOT used here.
[[ $REG == localhost:* || $REG == 127.0.0.1:* ]] || { echo "rehearse: REG must be a local registry, got $REG" >&2; exit 2; }
dest=$REG/catalpa-postgres
here=$(cd "$(dirname "$0")" && pwd)
pub() { # pub RELEASE_TAG [ENV=VAL...]  -> runs publish-image.sh, returns its exit code, output to $log
	local rt=$1; shift
	env PG="$PG" RELEASE_TAG="$rt" DEST_REPO="$dest" ARTIFACTS="${ART:-$ARTIFACTS}" TLS_VERIFY=false "$@" bash "$here/publish-image.sh" >"$log" 2>&1
}
log=$(mktemp); trap 'rm -f "$log"' EXIT
step() { echo; echo "######## $*"; }
must_pass() { if "$@"; then sed 's/^/   | /' "$log" | tail -25; else echo "REHEARSAL FAILED: expected success"; cat "$log"; exit 1; fi; }
# must_fail: the command must exit with exactly 1, the script's deliberate refusal. Any other non-zero code (a crash, a
# missing tool, 127) must not pass as "refused".
must_fail() {
	local rc=0
	"$@" || rc=$?
	if [[ $rc -eq 1 ]]; then echo "   (refused with exit 1, as it must)"; sed 's/^/   | /' "$log" | tail -6
	else echo "REHEARSAL FAILED: expected exit 1, got $rc"; cat "$log"; exit 1; fi
}
dig() { docker buildx imagetools inspect "$1" --format '{{.Manifest.Digest}}'; }
exists() { docker buildx imagetools inspect "$1" >/dev/null 2>&1; }
repo=$REG/catalpa-postgres
ver=$(. "$ARTIFACTS/db-image-$PG-amd64/facts.env" && echo "$PG_VERSION")
imm() { echo "$repo:$ver-plain-c1-$1"; }
mov="$repo:$PG-plain-c1"

step "1. a publish that fails partway: 0.0.2 stops after the per-arch pushes"
must_pass pub db-image-v0.0.2 STOP_AFTER=arch-tags
exists "$(imm 0.0.2)-amd64" && exists "$(imm 0.0.2)-arm64" || { echo "FAILED: arch tags missing"; exit 1; }
! exists "$(imm 0.0.2)" || { echo "FAILED: the list tag exists after a partial publish"; exit 1; }
echo "   arch tags exist, the list tag does not"

step "2. 're-run failed jobs': the same release finishes"
must_pass pub db-image-v0.0.2
exists "$(imm 0.0.2)" || { echo "FAILED: list tag missing"; exit 1; }
grep -q "nothing to push" "$log" || { echo "FAILED: the existing arch tags were not recognised as the tested digest"; exit 1; }
D2=$(dig "$(imm 0.0.2)")
[[ $(dig "$mov") == "$D2" ]] || { echo "FAILED: the moving tag is not on 0.0.2"; exit 1; }

step "3. the same release again is a no-op"
must_pass pub db-image-v0.0.2
grep -q "nothing to push" "$log" || { echo "FAILED: expected skips"; exit 1; }
[[ $(dig "$(imm 0.0.2)") == "$D2" ]] || { echo "FAILED: the list changed"; exit 1; }

# (after step 3, which re-ran the newest release and so legitimately set the moving tag again) park the moving tag on something else so that 'moved' and 'not moved' are distinguishable (the same images give the same list digest)
docker buildx imagetools create -t "$mov" "$(imm 0.0.2)-amd64"
SENT=$(dig "$mov"); [[ $SENT != "$D2" ]] || { echo "FAILED: sentinel equals the list"; exit 1; }

step "4. an older stable release (0.0.1) published after 0.0.2 must not move $PG-plain-c1 backwards"
must_pass pub db-image-v0.0.1
exists "$(imm 0.0.1)" || { echo "FAILED: 0.0.1 immutable tag missing"; exit 1; }
grep -q "NOT moving" "$log" || { echo "FAILED: no 'NOT moving' notice"; exit 1; }
[[ $(dig "$mov") == "$SENT" ]] || { echo "FAILED: the moving tag moved backwards"; exit 1; }
echo "   moving tag untouched"

step "5. the same release tag with a different image must fail and change nothing"
bad=$(mktemp -d); trap 'rm -rf "$bad" "$log"' EXIT
cp -R "$ARTIFACTS"/. "$bad"/
rm -rf "$bad/db-image-$PG-amd64"; cp -R "$ARTIFACTS/db-image-$PG-arm64" "$bad/db-image-$PG-amd64"
before=$(dig "$(imm 0.0.2)-amd64")
( ART=$bad; must_fail pub db-image-v0.0.2 )
grep -q "DIFFERENT digest" "$log" || { echo "FAILED: expected the different-digest refusal"; exit 1; }
[[ $(dig "$(imm 0.0.2)-amd64") == "$before" ]] || { echo "FAILED: an immutable tag changed"; exit 1; }

step "5b. the same release number on a different Postgres minor is refused before any push"
alt=$(mktemp -d); trap 'rm -rf "$bad" "$alt" "$log"' EXIT
cp -R "$ARTIFACTS"/. "$alt"/
for a in amd64 arm64; do sed -i "s/^PG_VERSION=.*/PG_VERSION=$PG.99/" "$alt/db-image-$PG-$a/facts.env"; done
( ART=$alt; must_fail pub db-image-v0.0.2 )
grep -q "already published" "$log" || { echo "FAILED: expected the already-published refusal"; cat "$log"; exit 1; }
! exists "$repo:$PG.99-plain-c1-0.0.2" || { echo "FAILED: something was pushed for the second minor"; exit 1; }

step "6. a registry that cannot be asked is an error, not 'absent'"
( dest=localhost:1/catalpa-postgres; must_fail pub db-image-v0.0.9 )
grep -q "could not tell\|did not answer clearly\|could not list" "$log" || { echo "FAILED: expected the could-not-tell error"; cat "$log"; exit 1; }

step "7. a newer release (0.0.3) moves $PG-plain-c1"
must_pass pub db-image-v0.0.3
[[ $(dig "$mov") == "$(dig "$(imm 0.0.3)")" ]] || { echo "FAILED: the moving tag did not move to 0.0.3"; exit 1; }
echo "   moving tag -> 0.0.3"

step "8. a pre-release never touches the moving tag"
before=$(dig "$mov")
must_pass pub db-image-v0.0.4-rc1
[[ $(dig "$mov") == "$before" ]] || { echo "FAILED: a pre-release moved the moving tag"; exit 1; }
echo
echo "REHEARSAL OK (PG $PG)"
