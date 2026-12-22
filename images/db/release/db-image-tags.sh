#!/usr/bin/env bash
# Tag computation and the "never overwrite an immutable tag" guard for the db image release workflow
# (.github/workflows/db-image-publish.yml, docs/RELEASING.md). Pure bash, no registry needed except `check-absent`.
#
#   db-image-tags.sh compute --git-tag db-image-v1.2.3 --pg-version 18.7 --flavour plain --contract 1 --major 18
#       prints the tags to push, one per line, immutable ones first:
#         18.7-plain-c1-1.2.3          immutable (Postgres version, flavour, contract, release)
#         18.7-plain-c1-1.2.3-amd64    immutable, per architecture (the manifest list is built from these)
#         18.7-plain-c1-1.2.3-arm64
#         18-plain-c1                  moving: the latest stable release of this major and contract
#       A pre-release (1.2.3-rc1) gets the immutable tags only, never the moving tag.
#   db-image-tags.sh check-tag REF [EXPECTED_DIGEST]
#       what is at REF (registry/repo:tag)? Exit 0: nothing ("absent"). Exit 3: it exists and its digest equals
#       EXPECTED_DIGEST ("same": a re-run of a partly failed release may skip it). Exit 4: it exists and no digest
#       was given to compare (the caller must check the contents). Exit 1: it exists with a different digest
#       (REFUSED: an immutable tag is never overwritten). Exit 2: the registry answered anything other than
#       "not found" (auth, network, a 5xx): that is an error, NEVER taken as "absent".
#       The command used to look is $DB_IMAGE_INSPECT (default: docker buildx imagetools inspect), called as
#       `$DB_IMAGE_INSPECT REF --format '{{.Manifest.Digest}}'`.
#   db-image-tags.sh release-unused --major 18 --flavour plain --contract 1 --release 1.2.3 --pg-version 18.8   (tags on stdin)
#       exit 1 if any immutable tag of this release number exists for a DIFFERENT Postgres minor (a release number is
#       published once: 18.7-plain-c1-1.2.3 exists, so 18.8-plain-c1-1.2.3 would be a second image under one release).
#       Exit 0 otherwise (nothing yet, or only this same Postgres version: a re-run). The per-arch tags count.
#   db-image-tags.sh moving-allowed --major 18 --flavour plain --contract 1 --release 1.2.3   (tag names on stdin)
#       stdin: the repository's tag list, one per line. Exit 0 if 1.2.3 is the highest stable release among the
#       immutable tags of that major/flavour/contract (so the moving tag may point at it), 5 if a higher stable
#       release exists (an older line was patched: leave the moving tag alone), 2 on bad input or an empty list
#       (the release's own tag must be in it).
# Exit codes: 0 ok, 1 refused, 2 error/bad input, 3/4/5 as above.
set -uo pipefail

die() { echo "db-image-tags: $*" >&2; exit 2; }

compute() {
	local git_tag="" pg="" flavour="" contract="" major=""
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--git-tag) git_tag=${2-}; shift 2 ;;
		--pg-version) pg=${2-}; shift 2 ;;
		--flavour) flavour=${2-}; shift 2 ;;
		--contract) contract=${2-}; shift 2 ;;
		--major) major=${2-}; shift 2 ;;
		*) die "unknown option: $1" ;;
		esac
	done
	[[ -n $git_tag && -n $pg && -n $flavour && -n $contract && -n $major ]] || die "compute needs --git-tag --pg-version --flavour --contract --major"
	local re_tag='^db-image-v((0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z][0-9A-Za-z.]*)?)$'
	[[ $git_tag =~ $re_tag ]] || die "git tag '$git_tag' is not db-image-v<MAJOR>.<MINOR>.<PATCH>[-prerelease] without leading zeros (no '+' build metadata: it is not valid in an image tag)"
	local release=${BASH_REMATCH[1]} pre=${BASH_REMATCH[5]}
	[[ $release != *-amd64 && $release != *-arm64 ]] || die "release '$release' ends in an architecture name: it would collide with the per-architecture tag of another release"
	[[ ! $pre =~ (^|\.)(amd64|arm64)$ ]] || die "pre-release '$pre' ends in an architecture name"

	[[ $pg =~ ^[0-9]+\.[0-9]+$ ]] || die "pg version '$pg' is not <major>.<minor> (read from the built image, e.g. 18.7)"
	[[ $major =~ ^[0-9]+$ ]] || die "major '$major' is not a number"
	[[ ${pg%%.*} == "$major" ]] || die "pg version $pg does not belong to major $major (the base image and PG_MAJOR disagree)"
	[[ $flavour == plain ]] || die "flavour '$flavour' is not supported yet (plain only)"
	[[ $contract =~ ^[0-9]+$ ]] || die "contract '$contract' is not an integer"
	local imm="${pg}-${flavour}-c${contract}-${release}"
	echo "$imm"
	echo "${imm}-amd64"
	echo "${imm}-arm64"
	if [[ -z $pre ]]; then echo "${major}-${flavour}-c${contract}"; fi
}

check_tag() {
	[[ $# -ge 1 && $# -le 2 ]] || die "check-tag needs REF [EXPECTED_DIGEST]"
	local ref=$1 want=${2-} out rc inspect
	inspect=${DB_IMAGE_INSPECT:-docker buildx imagetools inspect}
	# shellcheck disable=SC2086
	out=$($inspect "$ref" --format '{{.Manifest.Digest}}' 2>&1)
	rc=$?
	if [[ $rc -eq 0 ]]; then
		out=${out//[$'\r\n ']/}
		if [[ -z $want ]]; then
			echo "db-image-tags: $ref exists ($out)"
			return 4
		elif [[ $out == "$want" ]]; then
			echo "db-image-tags: $ref exists with the tested digest ($out): nothing to push"
			return 3
		fi
		echo "db-image-tags: REFUSED: $ref already exists with a DIFFERENT digest ($out, tested image: $want). Immutable tags are never overwritten; cut a new release version" >&2
		return 1
	elif grep -qE ': not found$|MANIFEST_UNKNOWN|NAME_UNKNOWN|manifest unknown|name unknown' <<<"$out"; then
		echo "db-image-tags: ok: $ref does not exist yet"
		return 0
	fi
	echo "db-image-tags: ERROR: could not tell whether $ref exists (not treating that as absent): $out" >&2
	return 2
}

release_unused() {
	local major="" flavour="" contract="" release="" pg=""
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--major) major=${2-}; shift 2 ;;
		--flavour) flavour=${2-}; shift 2 ;;
		--contract) contract=${2-}; shift 2 ;;
		--release) release=${2-}; shift 2 ;;
		--pg-version) pg=${2-}; shift 2 ;;
		*) die "unknown option: $1" ;;
		esac
	done
	[[ $major =~ ^[0-9]+$ && $contract =~ ^[0-9]+$ && -n $flavour && -n $release && $pg =~ ^[0-9]+\.[0-9]+$ ]] || die "release-unused needs --major --flavour --contract --release --pg-version"
	local rel_re=${release//./\\.}
	local re="^(${major}\\.[0-9]+)-${flavour}-c${contract}-${rel_re}(-amd64|-arm64)?\$" line bad=0
	while IFS= read -r line || [[ -n $line ]]; do
		line=${line//$'\r'/}
		if [[ $line =~ $re && ${BASH_REMATCH[1]} != "$pg" ]]; then
			echo "db-image-tags: REFUSED: release $release is already published as $line (Postgres ${BASH_REMATCH[1]}); this build has Postgres $pg. A release number is published once: cut a new release version" >&2
			bad=1
		fi
	done
	return $bad
}

moving_allowed() {
	local major="" flavour="" contract="" release=""
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--major) major=${2-}; shift 2 ;;
		--flavour) flavour=${2-}; shift 2 ;;
		--contract) contract=${2-}; shift 2 ;;
		--release) release=${2-}; shift 2 ;;
		*) die "unknown option: $1" ;;
		esac
	done
	[[ $major =~ ^[0-9]+$ && $contract =~ ^[0-9]+$ && -n $flavour ]] || die "moving-allowed needs --major --flavour --contract"
	[[ $release =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "release '$release' is not a stable X.Y.Z (pre-releases never move the moving tag)"
	local re="^${major}\\.[0-9]+-${flavour}-c${contract}-([0-9]+\\.[0-9]+\\.[0-9]+)\$" line best="" seen_self=0 n=0
	while IFS= read -r line || [[ -n $line ]]; do
		n=$((n + 1))
		line=${line//$'\r'/}
		if [[ $line =~ $re ]]; then
			[[ ${BASH_REMATCH[1]} != "$release" ]] || seen_self=1
			best=$(printf '%s\n%s\n' "$best" "${BASH_REMATCH[1]}" | grep -v '^$' | sort -V | tail -1)
		fi
	done
	[[ $n -gt 0 && $seen_self -eq 1 ]] || die "the tag list does not contain this release's own immutable tag (an empty or wrong list is an error, not permission)"
	if [[ $best == "$release" ]]; then
		echo "db-image-tags: $release is the highest stable release of $major-$flavour-c$contract: the moving tag may move"
		return 0
	fi
	echo "db-image-tags: NOT moving ${major}-${flavour}-c${contract}: release $best is higher than $release (a patch on an older line); only the immutable tags are published"
	return 5
}

cmd=${1-}
[[ $# -gt 0 ]] && shift
case "$cmd" in
compute) compute "$@" ;;
check-tag) check_tag "$@" ;;
moving-allowed) moving_allowed "$@" ;;
release-unused) release_unused "$@" ;;
*) die "usage: db-image-tags.sh compute ... | check-tag REF [DIGEST] | moving-allowed ..." ;;
esac
