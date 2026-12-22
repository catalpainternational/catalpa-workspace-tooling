#!/usr/bin/env bash
# Tests of release/db-image-tags.sh (tag computation, the immutable-tag guard) and release/oci_digests.py. No docker, no
# network: the registry is a shim. From the repo root: bash images/db/tests/test-release-tags.sh
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tags="$here/../release/db-image-tags.sh"
oci="$here/../release/oci_digests.py"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pass=0; fail=0
ok() { pass=$((pass + 1)); echo "  ok   $1"; }
bad() { fail=$((fail + 1)); echo "  FAIL $1"; }
expect() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got [$2], expected [$3])"; fi; }
c() { "$tags" compute --git-tag "$1" --pg-version "$2" --flavour "${3:-plain}" --contract "${4:-1}" --major "${5:-${2%%.*}}"; }

echo "== compute: good input"
expect "stable release: 3 immutable tags then the moving tag" "$(c db-image-v1.2.3 18.7 | tr '\n' ' ')" "18.7-plain-c1-1.2.3 18.7-plain-c1-1.2.3-amd64 18.7-plain-c1-1.2.3-arm64 18-plain-c1 "
expect "PG 17" "$(c db-image-v1.0.0 17.12 | head -1)" "17.12-plain-c1-1.0.0"
expect "pre-release: immutable only, no moving tag" "$(c db-image-v1.2.3-rc.1 18.7 | tr '\n' ' ')" "18.7-plain-c1-1.2.3-rc.1 18.7-plain-c1-1.2.3-rc.1-amd64 18.7-plain-c1-1.2.3-rc.1-arm64 "
expect "contract 2" "$(c db-image-v3.0.0 18.8 plain 2 | tail -1)" "18-plain-c2"

echo "== compute: bad input is refused (exit 2, nothing on stdout)"
refuse() { # refuse LABEL args...
	local label=$1 out rc
	shift
	out=$("$tags" compute "$@" 2>"$work/err"); rc=$?
	expect "$label: exit 2" "$rc" 2
	expect "$label: prints no tag" "$out" ""
}
refuse "a v-release tag, not a db-image tag" --git-tag v2.3.0 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "missing patch" --git-tag db-image-v1.2 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "build metadata" --git-tag db-image-v1.2.3+b5 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "uppercase V" --git-tag db-image-V1.2.3 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "latest as a release" --git-tag db-image-vlatest --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "pg version without minor" --git-tag db-image-v1.2.3 --pg-version 18 --flavour plain --contract 1 --major 18
refuse "pg version text" --git-tag db-image-v1.2.3 --pg-version "postgres 18.7" --flavour plain --contract 1 --major 18
refuse "pg version of the wrong major" --git-tag db-image-v1.2.3 --pg-version 17.12 --flavour plain --contract 1 --major 18
refuse "flavour not supported yet" --git-tag db-image-v1.2.3 --pg-version 18.7 --flavour postgis --contract 1 --major 18
refuse "contract not a number" --git-tag db-image-v1.2.3 --pg-version 18.7 --flavour plain --contract one --major 18
refuse "release that collides with the per-arch tag of 1.0.0" --git-tag db-image-v1.0.0-amd64 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "pre-release ending in -arm64" --git-tag db-image-v1.0.0-rc1-arm64 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "leading zero in the major" --git-tag db-image-v01.0.0 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "leading zero in the minor" --git-tag db-image-v1.00.0 --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "empty git tag" --git-tag "" --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "missing options" --git-tag db-image-v1.2.3
refuse "unknown option" --git-tag db-image-v1.2.3 --pg-version 18.7 --flavour plain --contract 1 --major 18 --extra x

echo "== check-tag: with a shim registry (REF=digest pairs in \$SHIM_EXISTING)"
mkdir -p "$work/bin"
cat >"$work/bin/inspect" <<'SHIM'
#!/usr/bin/env bash
# fake `docker buildx imagetools inspect REF --format ...`: refs listed in $SHIM_EXISTING as REF=DIGEST print their
# digest; others fail with "not found"; REF containing "flaky" is a transport error, "denied" an auth error
ref=$1
case "$ref" in
*flaky*) echo "ERROR: failed to do request: dial tcp: i/o timeout" >&2; exit 1 ;;
*denied*) echo "ERROR: unauthorized: authentication required" >&2; exit 1 ;;
*5xx*) echo "ERROR: 503 Service Unavailable" >&2; exit 1 ;;
esac
for e in $SHIM_EXISTING; do [[ ${e%%=*} == "$ref" ]] && { echo "${e#*=}"; exit 0; }; done
echo "ERROR: $ref: not found" >&2
exit 1
SHIM
chmod +x "$work/bin/inspect"
export DB_IMAGE_INSPECT="$work/bin/inspect"
export SHIM_EXISTING="r/x:old=sha256:aaa"
ct() { "$tags" check-tag "$@" >"$work/o" 2>&1; echo $?; }
expect "absent: exit 0" "$(ct r/x:new sha256:aaa)" 0
expect "exists with the same digest: exit 3 (a re-run skips it)" "$(ct r/x:old sha256:aaa)" 3
expect "exists with a different digest: exit 1 (refused)" "$(ct r/x:old sha256:bbb)" 1
grep -q "DIFFERENT digest" "$work/o" && ok "different digest: says so" || bad "different digest: says so ($(cat "$work/o"))"
expect "exists, no digest given: exit 4" "$(ct r/x:old)" 4
expect "absent, no digest given: exit 0" "$(ct r/x:new)" 0
expect "transport error: exit 2, not 'absent'" "$(ct r/x:flaky sha256:aaa)" 2
expect "auth error: exit 2, not 'absent'" "$(ct r/x:denied sha256:aaa)" 2
expect "5xx: exit 2, not 'absent'" "$(ct r/x:5xx sha256:aaa)" 2
expect "transport error without a digest: exit 2" "$(ct r/x:flaky)" 2
expect "no refs: exit 2" "$(ct)" 2
unset DB_IMAGE_INSPECT SHIM_EXISTING
"$tags" bogus >/dev/null 2>&1; expect "unknown command: exit 2" "$?" 2

echo "== check-tag: only a clear 'not found' means absent"
export DB_IMAGE_INSPECT="$work/bin/inspect404"
cat >"$work/bin/inspect404" <<'SHIM'
#!/usr/bin/env bash
echo "ERROR: unexpected response 404 from a proxy that is not the registry" >&2
exit 1
SHIM
chmod +x "$work/bin/inspect404"
expect "a stray 404 in an error text is not 'absent'" "$(ct r/x:new sha256:aaa)" 2
cat >"$work/bin/inspect404" <<'SHIM'
#!/usr/bin/env bash
echo "ERROR: ghcr.io/o/p:1.2.3: not found" >&2
exit 1
SHIM
expect "the registry's own 'not found' is absent" "$(ct r/x:new sha256:aaa)" 0
cat >"$work/bin/inspect404" <<'SHIM'
#!/usr/bin/env bash
echo "ERROR: could not resolve host; the ref was not found in the cache directory" >&2
exit 1
SHIM
expect "'not found' in the middle of another error is not 'absent'" "$(ct r/x:new sha256:aaa)" 2
unset DB_IMAGE_INSPECT

echo "== release-unused: a release number is published once, for one Postgres minor"
ru() { local pg=$1; shift; printf '%s\n' "$@" | "$tags" release-unused --major 18 --flavour plain --contract 1 --release 1.0.0 --pg-version "$pg" >"$work/o" 2>&1; echo $?; }
expect "nothing published yet" "$(ru 18.7 18.7-plain-c1-0.9.0)" 0
expect "same release, same minor (a re-run)" "$(ru 18.7 18.7-plain-c1-1.0.0 18.7-plain-c1-1.0.0-amd64)" 0
expect "same release number on a NEW minor is refused" "$(ru 18.8 18.7-plain-c1-1.0.0 18.7-plain-c1-1.0.0-amd64 18.7-plain-c1-1.0.0-arm64)" 1
grep -q "already published" "$work/o" && ok "says it is already published" || bad "message ($(cat "$work/o"))"
expect "only the per-arch tags exist for the other minor: still refused" "$(ru 18.8 18.7-plain-c1-1.0.0-amd64)" 1
expect "another major is unrelated" "$(ru 18.7 17.12-plain-c1-1.0.0)" 0
expect "an empty list is fine for this check (first ever release)" "$(ru 18.7)" 0

echo "== moving-allowed: an older stable release never moves the moving tag backwards"
ma() { local rel=$1; shift; printf '%s\n' "$@" | "$tags" moving-allowed --major 18 --flavour plain --contract 1 --release "$rel" >"$work/o" 2>&1; echo $?; }
expect "first release" "$(ma 1.0.0 18.7-plain-c1-1.0.0 18.7-plain-c1-1.0.0-amd64)" 0
expect "newer than the existing" "$(ma 1.1.0 18.7-plain-c1-1.0.0 18.8-plain-c1-1.1.0)" 0
expect "a patch on an old line: 1.0.1 while 1.1.0 exists" "$(ma 1.0.1 18.7-plain-c1-1.0.0 18.7-plain-c1-1.0.1 18.8-plain-c1-1.1.0)" 5
grep -q "NOT moving" "$work/o" && ok "old line: says it leaves the moving tag" || bad "old line message"
expect "numeric, not lexical: 1.10.0 beats 1.9.0" "$(ma 1.10.0 18.7-plain-c1-1.9.0 18.7-plain-c1-1.10.0)" 0
expect "numeric, not lexical: 1.9.1 loses to 1.10.0" "$(ma 1.9.1 18.7-plain-c1-1.9.1 18.7-plain-c1-1.10.0)" 5
expect "re-run of the newest release" "$(ma 1.1.0 18.8-plain-c1-1.1.0 18.7-plain-c1-1.0.0)" 0
expect "pre-release tags in the list do not count" "$(ma 1.0.0 18.7-plain-c1-1.0.0 18.7-plain-c1-2.0.0-rc1)" 0
expect "other majors and contracts do not count" "$(ma 1.0.0 18.7-plain-c1-1.0.0 17.12-plain-c1-9.0.0 18.7-plain-c2-9.0.0 18-plain-c1)" 0
expect "-amd64 tags do not count" "$(ma 1.0.0 18.7-plain-c1-1.0.0 18.7-plain-c1-2.0.0-amd64)" 0
expect "an empty tag list is an error, not permission" "$(ma 1.0.0)" 2
expect "a list without the release's own tag is an error" "$(ma 1.0.0 18.7-plain-c1-0.9.0)" 2
expect "a pre-release never moves" "$(ma 1.0.0-rc1 18.7-plain-c1-1.0.0-rc1)" 2

echo "== oci_digests.py on a synthetic buildx-style archive"
python3 - "$work/img.tar" <<'PY'
import hashlib, io, json, sys, tarfile
def sha(b): return "sha256:" + hashlib.sha256(b).hexdigest()
blobs = {}
def put(doc):
    b = json.dumps(doc, sort_keys=True).encode(); d = sha(b); blobs[d] = b; return d, len(b)
cfg_d, cfg_n = put({"architecture": "amd64", "os": "linux"})
img_d, img_n = put({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json", "config": {"digest": cfg_d, "size": cfg_n, "mediaType": "application/vnd.oci.image.config.v1+json"}, "layers": []})
att_d, att_n = put({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json", "config": {"digest": cfg_d, "size": cfg_n, "mediaType": "application/vnd.oci.image.config.v1+json"}, "layers": []})
idx_d, idx_n = put({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": [
    {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": att_d, "size": att_n, "annotations": {"vnd.docker.reference.type": "attestation-manifest"}, "platform": {"architecture": "unknown", "os": "unknown"}},
    {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": img_d, "size": img_n, "platform": {"architecture": "amd64", "os": "linux"}}]})
top = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": [{"mediaType": "application/vnd.oci.image.index.v1+json", "digest": idx_d, "size": idx_n}]}
with tarfile.open(sys.argv[1], "w") as t:
    def add(name, data):
        i = tarfile.TarInfo(name); i.size = len(data); t.addfile(i, io.BytesIO(data))
    add("index.json", json.dumps(top).encode())
    for d, b in blobs.items(): add("blobs/sha256/" + d.split(":")[1], b)
json.dump({"index": idx_d, "image": img_d, "config": cfg_d, "att": att_d}, open(sys.argv[1] + ".expect", "w"))
PY
[[ -s $work/img.tar.expect ]] || { bad "fixture generation failed"; echo "passed: $pass  failed: $fail"; exit 1; }
exp() { python3 -c "import json,sys;print(json.load(open('$work/img.tar.expect'))['$1'])"; }
for k in index image config; do [[ -n $(exp $k) ]] && ok "fixture has a non-empty $k digest" || bad "fixture $k digest is empty"; done
expect "index digest" "$("$oci" "$work/img.tar" index)" "$(exp index)"
expect "image digest skips the attestation manifest" "$("$oci" "$work/img.tar" image)" "$(exp image)"
expect "config digest" "$("$oci" "$work/img.tar" config)" "$(exp config)"
"$oci" "$work/img.tar" nonsense >/dev/null 2>&1; expect "unknown selector: exit 2" "$?" 2

echo
echo "passed: $pass  failed: $fail"
[[ $fail -eq 0 ]]
