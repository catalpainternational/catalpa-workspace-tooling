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
#   db-image-tags.sh check-absent REF...
#       exits 1 if any REF (registry/repo:tag) already exists, 2 if the registry answered anything other than
#       "not found" (a network or auth problem is NOT taken as "absent"), 0 if all are absent.
#       The command used to look is $DB_IMAGE_INSPECT (default: docker buildx imagetools inspect).
# Exit codes: 0 ok, 1 refused (exists), 2 error/bad input.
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
	local re_tag='^db-image-v([0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z][0-9A-Za-z.]*)?)$'
	[[ $git_tag =~ $re_tag ]] || die "git tag '$git_tag' is not db-image-v<MAJOR>.<MINOR>.<PATCH>[-prerelease] (no '+' build metadata: it is not valid in an image tag)"
	local release=${BASH_REMATCH[1]} pre=${BASH_REMATCH[2]}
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

check_absent() {
	[[ $# -ge 1 ]] || die "check-absent needs at least one REF"
	local ref out rc inspect rc_all=0
	inspect=${DB_IMAGE_INSPECT:-docker buildx imagetools inspect}
	for ref in "$@"; do
		# shellcheck disable=SC2086
		out=$($inspect "$ref" 2>&1)
		rc=$?
		if [[ $rc -eq 0 ]]; then
			echo "db-image-tags: REFUSED: $ref already exists (immutable tags are never overwritten); cut a new release version instead" >&2
			rc_all=1
		elif grep -qiE 'not found|manifest unknown|name unknown|MANIFEST_UNKNOWN|NAME_UNKNOWN|404' <<<"$out"; then
			echo "db-image-tags: ok: $ref does not exist yet"
		else
			echo "db-image-tags: ERROR: could not tell whether $ref exists (not treating that as absent): $out" >&2
			[[ $rc_all -ne 0 ]] || rc_all=2
		fi
	done
	return $rc_all
}

cmd=${1-}
[[ $# -gt 0 ]] && shift
case "$cmd" in
compute) compute "$@" ;;
check-absent) check_absent "$@" ;;
*) die "usage: db-image-tags.sh compute ... | check-absent REF..." ;;
esac
