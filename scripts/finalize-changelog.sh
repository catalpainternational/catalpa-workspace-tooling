#!/usr/bin/env bash
# Assemble the changelog.d/ fragments into a new versioned section of CHANGELOG.md.
#
# Usage:
#   scripts/finalize-changelog.sh 0.9.1
#   scripts/finalize-changelog.sh v0.9.1 --write
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
changelog="${CHANGELOG:-$root/CHANGELOG.md}"
fragdir="${CHANGELOG_D:-$root/changelog.d}"

usage() {
  cat <<'EOF2'
Usage: scripts/finalize-changelog.sh <version> [--write]

Concatenates the fragments in changelog.d/ into a new "## X.Y.Z" section of
CHANGELOG.md, placed directly under the "## Unreleased" pointer, and deletes the
fragments. See changelog.d/README.md for the fragment format and the order.

Without --write, prints the new section only (dry run).
With --write, updates CHANGELOG.md and deletes the fragments; commit both.
If there are no fragments the section says "No user-facing changes.".
EOF2
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ $# -lt 1 || $# -gt 2 ]]; then
  usage
  exit 1
fi

version="${1#v}"
write=false
if [[ "${2:-}" == "--write" ]]; then
  write=true
elif [[ -n "${2:-}" ]]; then
  echo "Unknown option: $2" >&2
  usage
  exit 1
fi

# PEP 440: 2.0.0, or a pre-release 2.0.0a1 / 2.0.0b1 / 2.0.0rc1. hatch-vcs normalises a tag like
# v2.0.0-rc.1 to 2.0.0rc1, and the release workflow then refuses it (the wheel's version must
# equal the tag's), so that spelling is refused here.
if [[ ! "$version" =~ ^[0-9]+(\.[0-9]+)*((a|b|rc)[0-9]+)?$ ]]; then
  echo "Invalid version: $1 (use PEP 440: 2.0.0, or 2.0.0b1 / 2.0.0rc1 for a pre-release)" >&2
  exit 1
fi

if [[ ! -f "$changelog" ]]; then
  echo "Missing $changelog" >&2
  exit 1
fi

if grep -q "^## ${version}$" "$changelog"; then
  echo "CHANGELOG.md already has section ## ${version}" >&2
  exit 1
fi

if ! grep -q "^## Unreleased$" "$changelog"; then
  echo "CHANGELOG.md has no '## Unreleased' heading to put the new section under." >&2
  exit 1
fi

# Entries written straight into CHANGELOG.md would be left behind under Unreleased.
if awk '/^## Unreleased$/ {u=1; next} u && /^## / {exit} u && /^[-*] / {found=1} END {exit !found}' "$changelog"; then
  echo "CHANGELOG.md has bullets under '## Unreleased'. Move each into changelog.d/ first." >&2
  exit 1
fi

# Collect fragments. Order: breaking-* first, then by issue number, then unnumbered by name.
keyed=""
shopt -s nullglob
for path in "$fragdir"/*; do
  [[ -f "$path" ]] || continue
  name="$(basename "$path")"
  [[ "$name" == "README.md" || "$name" == .* ]] && continue
  if [[ "$name" != *.md ]]; then
    echo "Ignoring $name (not a .md file)" >&2
    continue
  fi
  if [[ ! "$name" =~ ^(breaking-)?([0-9]+-)?[a-z0-9][a-z0-9-]*\.md$ ]]; then
    echo "Bad fragment name: $name (want [breaking-]<issue>-<slug>.md, lower-case)" >&2
    exit 1
  fi
  if [[ ! "$(head -c 2 "$path")" == "- " ]]; then
    echo "Bad fragment: $name must start with '- ' (a markdown bullet)" >&2
    exit 1
  fi
  rest="$name"
  group=1
  if [[ "$rest" == breaking-* ]]; then
    group=0
    rest="${rest#breaking-}"
  fi
  num=999999999
  if [[ "$rest" =~ ^([0-9]+)- ]]; then
    num=$((10#${BASH_REMATCH[1]}))
  elif [[ $group -eq 1 ]]; then
    group=2
  fi
  keyed+="$(printf '%d %09d %s' "$group" "$num" "$name")"$'\n'
done

section="$(mktemp)"
trap 'rm -f "$section"' EXIT
{
  echo "## ${version}"
  echo
} >"$section"

files=()
if [[ -n "$keyed" ]]; then
  while IFS= read -r line; do
    [[ -n "$line" ]] && files+=("${line#* * }")
  done < <(printf '%s' "$keyed" | LC_ALL=C sort)
fi

if [[ ${#files[@]} -eq 0 ]]; then
  echo "No fragments in $fragdir; the section will say so." >&2
  echo "No user-facing changes." >>"$section"
else
  for name in "${files[@]}"; do
    # Each fragment ends with exactly one newline, whatever the file had.
    printf '%s\n' "$(cat "$fragdir/$name")" >>"$section"
  done
fi
echo >>"$section"

if [[ "$write" == true ]]; then
  tmp="$(mktemp)"
  awk -v secfile="$section" '
    /^## Unreleased$/ { in_unreleased = 1; print; next }
    in_unreleased && /^## / {
      while ((getline l < secfile) > 0) print l
      in_unreleased = 0
    }
    { print }
    END {
      if (in_unreleased) {
        print ""
        while ((getline l < secfile) > 0) print l
      }
    }
  ' "$changelog" >"$tmp"
  cat "$tmp" >"$changelog"
  rm -f "$tmp"
  for name in ${files[@]+"${files[@]}"}; do
    rm -f "$fragdir/$name"
  done
  echo "Updated $changelog: ## ${version} from ${#files[@]} fragment(s); fragments deleted. Commit both."
else
  cat "$section"
  echo >&2
  echo "Dry run only (preview above). Re-run with --write to update $changelog." >&2
fi
