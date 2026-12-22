#!/usr/bin/env bash
# Pushes the tested per-architecture db images to a registry and joins them into one multi-arch manifest list.
# Used by the `publish` job (ghcr.io) and, with REHEARSAL=1, by the `rehearse` job on pull requests (a throwaway
# local registry), so the code that runs on release day is the code the pull request ran. See docs/RELEASING.md.
#
# Inputs (environment):
#   PG            Postgres major (17 or 18)
#   RELEASE_TAG   db-image-v<semver>
#   DEST_REPO     registry/repo to push to, e.g. ghcr.io/catalpainternational/catalpa-postgres
#   ARTIFACTS     directory holding db-image-<PG>-amd64/ and db-image-<PG>-arm64/, each with image.tar and facts.env
#   TLS_VERIFY    true (default) or false (the local rehearsal registry speaks http)
#   REHEARSAL     1: also prove that a second run of the same release is refused
# What it proves, in order: both architectures were built from the same Postgres version, contract and flavour;
# none of the immutable tags exists yet; each image was copied with its digests preserved; the platform images
# inside the pushed manifest list are exactly the images the tests ran on (same manifest digest); one
# SBOM and one provenance attestation per architecture are attached.
set -euo pipefail

: "${PG:?}" "${RELEASE_TAG:?}" "${DEST_REPO:?}" "${ARTIFACTS:?}"
TLS_VERIFY=${TLS_VERIFY:-true}
here=$(cd "$(dirname "$0")" && pwd)
tags_sh="$here/db-image-tags.sh"
skopeo_tls=(); [[ $TLS_VERIFY == true ]] || skopeo_tls=(--dest-tls-verify=false)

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

echo "== guard: the immutable tags must not exist"
"$tags_sh" check-absent "$DEST_REPO:$IMM" "$DEST_REPO:$T_AMD" "$DEST_REPO:$T_ARM"

echo "== push the tested images (digests preserved)"
for arch in amd64 arm64; do
	tag=$IMM-$arch
	var=A_${arch}_INDEX
	skopeo copy --all --preserve-digests "${skopeo_tls[@]}" "oci-archive:$ARTIFACTS/db-image-$PG-$arch/image.tar" "docker://$DEST_REPO:$tag"
	got=$(docker buildx imagetools inspect "$DEST_REPO:$tag" --format '{{.Manifest.Digest}}')
	[[ $got == "${!var}" ]] || { echo "publish: $tag pushed as $got but the tested archive's index is ${!var}" >&2; exit 1; }
	echo "   $arch: $DEST_REPO:$tag index digest $got (equals the tested archive)"
done

echo "== one manifest list per tag"
create_args=(-t "$DEST_REPO:$IMM"); [[ -z $MOVING ]] || create_args+=(-t "$DEST_REPO:$MOVING")
docker buildx imagetools create "${create_args[@]}" "$DEST_REPO:$T_AMD" "$DEST_REPO:$T_ARM"

echo "== verify the pushed list"
raw=$(docker buildx imagetools inspect "$DEST_REPO:$IMM" --raw)
images=$(jq -r '.manifests[] | select((.annotations["vnd.docker.reference.type"] // "") == "") | .digest' <<<"$raw" | sort | tr '\n' ' ')
want=$(printf '%s\n%s\n' "$A_amd64_IMAGE" "$A_arm64_IMAGE" | sort | tr '\n' ' ')
[[ $images == "$want" ]] || { echo "publish: the list holds [$images], the tested images are [$want]" >&2; exit 1; }
echo "   the platform images in $IMM are exactly the tested ones: $images"
atts=$(jq '[.manifests[] | select((.annotations["vnd.docker.reference.type"] // "") == "attestation-manifest")] | length' <<<"$raw")
[[ $atts -eq 2 ]] || { echo "publish: expected 2 attestation manifests (SBOM+provenance per architecture), found $atts" >&2; exit 1; }
echo "   attestation manifests attached: $atts"
if [[ -n $MOVING ]]; then
	m=$(docker buildx imagetools inspect "$DEST_REPO:$MOVING" --format '{{.Manifest.Digest}}')
	i=$(docker buildx imagetools inspect "$DEST_REPO:$IMM" --format '{{.Manifest.Digest}}')
	[[ $m == "$i" ]] || { echo "publish: $MOVING ($m) is not the same list as $IMM ($i)" >&2; exit 1; }
	echo "   $MOVING -> $i"
fi
echo "   digest to pin: $DEST_REPO@$(docker buildx imagetools inspect "$DEST_REPO:$IMM" --format '{{.Manifest.Digest}}')  (tag $IMM)"

if [[ ${REHEARSAL:-} == 1 ]]; then
	echo "== rehearsal: a second run of the same release must be refused by the guard"
	if "$tags_sh" check-absent "$DEST_REPO:$IMM" "$DEST_REPO:$T_AMD" "$DEST_REPO:$T_ARM"; then
		echo "publish: REHEARSAL FAILED: the guard passed although the tags now exist" >&2
		exit 1
	fi
	echo "   guard refused, as it must"
fi
