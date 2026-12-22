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
refuse "empty git tag" --git-tag "" --pg-version 18.7 --flavour plain --contract 1 --major 18
refuse "missing options" --git-tag db-image-v1.2.3
refuse "unknown option" --git-tag db-image-v1.2.3 --pg-version 18.7 --flavour plain --contract 1 --major 18 --extra x

echo "== check-absent: with a shim registry"
mkdir -p "$work/bin"
cat >"$work/bin/inspect" <<'SHIM'
#!/usr/bin/env bash
# fake `docker buildx imagetools inspect REF`: existing refs listed in $SHIM_EXISTING, "not found" for the rest,
# a transport error when REF contains "flaky"
ref=$1
case "$ref" in *flaky*) echo "ERROR: failed to do request: dial tcp: i/o timeout" >&2; exit 1 ;; esac
for e in $SHIM_EXISTING; do [[ $e == "$ref" ]] && { echo "Name: $ref"; exit 0; }; done
echo "ERROR: $ref: not found" >&2
exit 1
SHIM
chmod +x "$work/bin/inspect"
export DB_IMAGE_INSPECT="$work/bin/inspect"
export SHIM_EXISTING=""
"$tags" check-absent r/x:1 r/x:2 >/dev/null 2>&1; expect "all absent: exit 0" "$?" 0
export SHIM_EXISTING="r/x:2"
out=$("$tags" check-absent r/x:1 r/x:2 2>&1); rc=$?
expect "one exists: exit 1" "$rc" 1
if grep -q "r/x:2 already exists" <<<"$out"; then ok "one exists: names it"; else bad "one exists: names it ($out)"; fi
"$tags" check-absent r/x:1 r/x:flaky >/dev/null 2>&1; expect "a transport error is not 'absent': exit 2" "$?" 2
export SHIM_EXISTING="r/x:1"
"$tags" check-absent r/x:1 r/x:flaky >/dev/null 2>&1; expect "exists and an error: still refused (exit 1)" "$?" 1
"$tags" check-absent >/dev/null 2>&1; expect "no refs: exit 2" "$?" 2
export SHIM_EXISTING="ghcr.io/o/p:18.7-plain-c1-1.2.3-amd64"
mapfile -t t < <(c db-image-v1.2.3 18.7)
refs=(); for x in "${t[@]}"; do refs+=("ghcr.io/o/p:$x"); done
"$tags" check-absent "${refs[@]}" >/dev/null 2>&1; expect "a re-run of the same release finds its tags and is refused" "$?" 1
export SHIM_EXISTING=""
"$tags" check-absent "${refs[@]}" >/dev/null 2>&1; expect "a new release finds nothing and passes" "$?" 0
unset DB_IMAGE_INSPECT SHIM_EXISTING
"$tags" bogus >/dev/null 2>&1; expect "unknown command: exit 2" "$?" 2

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
exp() { python3 -c "import json,sys;print(json.load(open('$work/img.tar.expect'))['$1'])"; }
expect "index digest" "$("$oci" "$work/img.tar" index)" "$(exp index)"
expect "image digest skips the attestation manifest" "$("$oci" "$work/img.tar" image)" "$(exp image)"
expect "config digest" "$("$oci" "$work/img.tar" config)" "$(exp config)"
"$oci" "$work/img.tar" nonsense >/dev/null 2>&1; expect "unknown selector: exit 2" "$?" 2

echo
echo "passed: $pass  failed: $fail"
[[ $fail -eq 0 ]]
