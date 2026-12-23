#!/usr/bin/env bash
# Proves the leak test (case 9 of test-image.sh) still bites: runs the suite against the known-leaky PG 18.4 base
# (bases.env LEAKY_DIGEST_18) and passes only if EXACTLY ONE check fails and it is case 9's
# "password in no process environment". A plain "expect non-zero" would also pass on a build failure or a
# network error, so the failure is asserted by name. From the repo root:
#   bash images/db/tests/leak-check.sh
# LEAK_CHECK_DIGEST overrides the digest (used to prove this script goes red on a non-leaky base).
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck disable=SC1091
. "$here/../bases.env"
digest=${LEAK_CHECK_DIGEST:-$LEAKY_DIGEST_18}
log=$(mktemp)
trap 'rm -f "$log"' EXIT

PG_MAJOR=18 BASE_DIGEST=$digest bash "$here/test-image.sh" 2>&1 | tee "$log"
status=${PIPESTATUS[0]}

fails=$(grep -c '^  FAIL ' "$log" || true)
leak=$(grep -c '^  FAIL password in no process environment' "$log" || true)
echo
if [[ $status -ne 0 && $status -ne 1 ]]; then
	echo "leak-check: RED: test-image.sh exited $status (build or setup failure, not a test failure)"; exit 1
fi
if [[ $fails -eq 1 && $leak -eq 1 && $status -eq 1 ]]; then
	echo "leak-check: ok: the leaky base fails case 9 and nothing else"; exit 0
fi
echo "leak-check: RED: expected exactly one failure, 'password in no process environment' (got $fails failure(s), $leak of them the leak check, exit $status)"
exit 1
