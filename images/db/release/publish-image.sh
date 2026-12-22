#!/usr/bin/env bash
# Pushes the tested per-architecture db images to a registry and joins them into one multi-arch manifest list.
# Used by the `publish` job (ghcr.io) and by release/rehearse.sh on pull requests (a throwaway
# local registry), so the code that runs on release day is the code the pull request ran. See docs/RELEASING.md.
#
# Inputs (environment):
#   PG            Postgres major (17 or 18)
#   RELEASE_TAG   db-image-v<semver>
#   DEST_REPO     registry/repo to push to, e.g. ghcr.io/catalpainternational/catalpa-postgres
#   ARTIFACTS     directory holding db-image-<PG>-amd64/ and db-image-<PG>-arm64/, each with image.tar and facts.env
#   TLS_VERIFY    true (default) or false (the local rehearsal registry speaks http)
#   STOP_AFTER    arch-tags: stop after the per-architecture pushes (the rehearsal uses it to model a publish that
#                 fails partway)
# What it proves, in order: both architectures were built from the same Postgres version, contract and flavour;
# an immutable tag that already exists must hold exactly the tested digest (then it is skipped, so a re-run of a
# release that failed partway finishes) and otherwise the script fails; each image is copied with its digests
# preserved; the platform images inside the manifest list are exactly the images the tests ran on; one SBOM and one
# provenance attestation per architecture are attached; the moving tag only ever moves to a HIGHER stable release.
set -euo pipefail

: "${PG:?}" "${RELEASE_TAG:?}" "${DEST_REPO:?}" "${ARTIFACTS:?}"
TLS_VERIFY=${TLS_VERIFY:-true}
here=$(cd "$(dirname "$0")" && pwd)
tags_sh="$here/db-image-tags.sh"
skopeo_tls=(); skopeo_tls_src=()
[[ $TLS_VERIFY == true ]] || { skopeo_tls=(--dest-tls-verify=false); skopeo_tls_src=(--tls-verify=false); }

load_facts() { # load_facts ARCH -> sets F_<NAME> variables
	local f="$ARTIFACTS/db-image-$PG-$1/facts.env"
	[[ -f $f ]] || { echo "publish: missing $f" >&2; exit 2; }
	# shellcheck disable=SC1090
	. "$f"
	eval "A_${1}_PG_VERSION=$PG_VERSION A_${1}_CONTRACT=$CONTRACT A_${1}_FLAVOUR=$FLAVOUR A_${1}_MAJOR=$PG_MAJOR A_${1}_IMAGE=$IMAGE_DIGEST A_${1}_INDEX=$INDEX_DIGEST"
}
load_facts amd64
load_facts arm64
for k in PG_VERSION CONTRACT FLAVOUR MAJOR; do
	a=A_amd64_$k; b=A_arm64_$k
	[[ ${!a} == "${!b}" ]] || { echo "publish: the two architectures disagree on $k: amd64=${!a} arm64=${!b}" >&2; exit 2; }
done
[[ $A_amd64_MAJOR == "$PG" ]] || { echo "publish: facts say major $A_amd64_MAJOR, this job is for $PG" >&2; exit 2; }

mapfile -t TAGS < <("$tags_sh" compute --git-tag "$RELEASE_TAG" --pg-version "$A_amd64_PG_VERSION" --flavour "$A_amd64_FLAVOUR" --contract "$A_amd64_CONTRACT" --major "$PG")
IMM=${TAGS[0]}; T_AMD=${TAGS[1]}; T_ARM=${TAGS[2]}; MOVING=${TAGS[3]:-}
echo "== tags computed for $RELEASE_TAG, PG $PG (read from the built image: $A_amd64_PG_VERSION)"
printf '   %s\n' "${TAGS[@]}"
[[ -n $MOVING ]] || echo "   (pre-release: no moving tag)"

# check_one REF DIGEST -> prints state; sets STATE=absent|same|exists. A different digest or a registry error stops the script.
check_one() {
	local rc=0
	"$tags_sh" check-tag "$@" || rc=$?
	case $rc in
	0) STATE=absent ;;
	3) STATE=same ;;
	4) STATE=exists ;;
	1) echo "publish: refusing to overwrite an immutable tag (see above). If this is a re-run, use 'Re-run failed jobs' (it reuses the tested archives); a rebuilt image has other digests and needs a new release version" >&2; exit 1 ;;
	*) echo "publish: the registry did not answer clearly (exit $rc); not guessing, not pushing" >&2; exit 1 ;;
	esac
}

# verify_list REF: the platform images in the manifest list at REF are exactly the tested ones, each with an SBOM and a provenance attestation.
verify_list() {
	local raw images want atts
	raw=$(docker buildx imagetools inspect "$1" --raw)
	images=$(jq -r '.manifests[] | select((.annotations["vnd.docker.reference.type"] // "") == "") | .digest' <<<"$raw" | sort | tr '\n' ' ')
	want=$(printf '%s\n%s\n' "$A_amd64_IMAGE" "$A_arm64_IMAGE" | sort | tr '\n' ' ')
	[[ $images == "$want" ]] || { echo "publish: $1 holds [$images], the tested images are [$want]" >&2; exit 1; }
	echo "   the platform images in $1 are exactly the tested ones: $images"
	local d att preds
	for d in "$A_amd64_IMAGE" "$A_arm64_IMAGE"; do
		preds=""
		for att in $(jq -r --arg d "$d" '.manifests[] | select(.annotations["vnd.docker.reference.type"] == "attestation-manifest" and .annotations["vnd.docker.reference.digest"] == $d) | .digest' <<<"$raw"); do
			preds+=$(docker buildx imagetools inspect "${1%:*}@$att" --raw | jq -r '.layers[].annotations["in-toto.io/predicate-type"] // empty')$'\n'
		done
		grep -q '^https://spdx.dev/Document' <<<"$preds" || { echo "publish: no SBOM (SPDX) attestation for $d in $1" >&2; exit 1; }
		grep -q '^https://slsa.dev/provenance' <<<"$preds" || { echo "publish: no provenance (SLSA) attestation for $d in $1" >&2; exit 1; }
		echo "   $d: SBOM (SPDX) and provenance (SLSA) attestations attached"
	done
}

# list_tags: the repository's tags, one per line. A repository that does not exist yet (the very first release) has none;
# any other failure is an error.
list_tags() {
	local out
	if out=$(skopeo list-tags "${skopeo_tls_src[@]}" "docker://$DEST_REPO" 2>&1); then
		jq -r '.Tags[]?' <<<"$out"
	elif grep -qiE 'name unknown|NAME_UNKNOWN|not known to registry|repository.*not found' <<<"$out" && ! grep -qiE 'unauthorized|denied|timeout|refused' <<<"$out"; then
		return 0
	else
		echo "publish: could not list the tags of $DEST_REPO: $out" >&2
		return 1
	fi
}

echo "== a release number is published once"
tag_list=$(list_tags)
"$tags_sh" release-unused --major "$PG" --flavour "$A_amd64_FLAVOUR" --contract "$A_amd64_CONTRACT" --release "${RELEASE_TAG#db-image-v}" --pg-version "$A_amd64_PG_VERSION" <<<"$tag_list" || {
	echo "publish: stopping before any push" >&2
	exit 1
}

echo "== push the tested images (a tag that already holds the tested digest is skipped: this makes 'Re-run failed jobs' safe)"
for arch in amd64 arm64; do
	tag=$IMM-$arch
	var=A_${arch}_INDEX
	check_one "$DEST_REPO:$tag" "${!var}"
	if [[ $STATE == absent ]]; then
		skopeo copy --all --preserve-digests "${skopeo_tls[@]}" "oci-archive:$ARTIFACTS/db-image-$PG-$arch/image.tar" "docker://$DEST_REPO:$tag"
		got=$(docker buildx imagetools inspect "$DEST_REPO:$tag" --format '{{.Manifest.Digest}}')
		[[ $got == "${!var}" ]] || { echo "publish: $tag pushed as $got but the tested archive's index is ${!var}" >&2; exit 1; }
		echo "   $arch: pushed $DEST_REPO:$tag, index digest $got (equals the tested archive)"
	fi
done
[[ ${STOP_AFTER:-} != arch-tags ]] || { echo "STOP_AFTER=arch-tags (rehearsal of a publish that fails partway)"; exit 0; }

echo "== one manifest list for the immutable tag"
check_one "$DEST_REPO:$IMM"
if [[ $STATE == absent ]]; then
	docker buildx imagetools create -t "$DEST_REPO:$IMM" "$DEST_REPO:$T_AMD" "$DEST_REPO:$T_ARM"
else
	echo "   $IMM exists; checking that it holds the tested images instead of rewriting it"
fi
verify_list "$DEST_REPO:$IMM"
IMM_DIGEST=$(docker buildx imagetools inspect "$DEST_REPO:$IMM" --format '{{.Manifest.Digest}}')

if [[ -n $MOVING ]]; then
	echo "== moving tag $MOVING: only forwards"
	tag_list=$(list_tags)
	rc=0
	"$tags_sh" moving-allowed --major "$PG" --flavour "$A_amd64_FLAVOUR" --contract "$A_amd64_CONTRACT" --release "${RELEASE_TAG#db-image-v}" <<<"$tag_list" || rc=$?
	case $rc in
	0)
		docker buildx imagetools create -t "$DEST_REPO:$MOVING" "$DEST_REPO:$IMM"
		m=$(docker buildx imagetools inspect "$DEST_REPO:$MOVING" --format '{{.Manifest.Digest}}')
		[[ $m == "$IMM_DIGEST" ]] || { echo "publish: $MOVING ($m) is not the same list as $IMM ($IMM_DIGEST)" >&2; exit 1; }
		echo "   $MOVING -> $IMM_DIGEST" ;;
	5) echo "   $MOVING left where it is" ;;
	*) echo "publish: could not decide about the moving tag (exit $rc)" >&2; exit 1 ;;
	esac
fi
echo "   digest to pin: $DEST_REPO@$IMM_DIGEST  (tag $IMM)"
