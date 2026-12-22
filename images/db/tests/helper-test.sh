#!/bin/sh
# Tests for pgbackrest-secret-conf (docs/PGBACKREST_ENV.md, "One-off containers"), run against the helper
# installed in the real db image (images/db). tests/test-image.sh runs it; by hand, from the repo root:
#   docker run --rm --entrypoint sh -v "$PWD/images/db/tests":/t:ro <db image> /t/helper-test.sh
# Runs inside the container as root with dummy secrets; prints PASS/FAIL per case, exits 1 on a failure.
H=${H:-/usr/local/bin/pgbackrest-secret-conf}
pass=0; fail=0
ok()  { pass=$((pass+1)); echo "PASS  $1"; }
bad() { fail=$((fail+1)); echo "FAIL  $1  ($2)"; }
check() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "expected [$3] got [$2]"; fi; }

K='AKIA+/=weird#chars'; S='s3cr3t/with=eq+plus&amp'
mkdir -p /etc/pgbackrest/conf.d /run/secrets
chown postgres /etc/pgbackrest/conf.d
printf '%s\n' "$K" > /run/secrets/pgbackrest_s3_key
printf '%s' "$S" > /run/secrets/pgbackrest_s3_key_secret   # no trailing newline on purpose
chmod 0400 /run/secrets/*

# 1 happy path: root helper writes the conf, drops to postgres, runs the command
out=$($H --user postgres -- id -un); check "exec runs as the requested user" "$out" "postgres"
check "conf mode" "$(stat -c %a /etc/pgbackrest/conf.d/10-secret.conf)" "600"
check "conf owner" "$(stat -c %U /etc/pgbackrest/conf.d/10-secret.conf)" "postgres"
check "conf has [global]" "$(grep -c '^\[global\]$' /etc/pgbackrest/conf.d/10-secret.conf)" "1"
check "conf key line exact" "$(grep -c -F -x "repo1-s3-key=$K" /etc/pgbackrest/conf.d/10-secret.conf)" "1"
check "conf secret line exact (no trailing newline in source)" "$(grep -c -F -x "repo1-s3-key-secret=$S" /etc/pgbackrest/conf.d/10-secret.conf)" "1"
check "no temp file left behind" "$(ls -A /etc/pgbackrest/conf.d | grep -c '^\.10-secret')" "0"

# 2 the exec'd command does not inherit the secrets (environment) ...
n=$($H --user postgres -- sh -c 'env | grep -c -E "AKIA|s3cr3t"' || true); check "secrets not in the exec'd environment" "$n" "0"
# ... nor in its argv
n=$($H --user postgres -- sh -c 'cat /proc/$$/cmdline | tr "\0" " " | grep -c -E "A[K]IA|s3cr[3]t"' || true); check "secrets not in the exec'd argv" "$n" "0"

# 3 postgres can read the file it was given (what pgbackrest will do)
n=$(gosu postgres sh -c 'grep -c "^repo1-s3-key" /etc/pgbackrest/conf.d/10-secret.conf'); check "postgres can read the conf" "$n" "2"

# 4 rewrite on a second call (idempotent; new value wins)
printf 'NEWKEY\n' > /run/secrets/pgbackrest_s3_key
$H --user postgres -- true; check "second call replaces the value" "$(grep -c -F -x 'repo1-s3-key=NEWKEY' /etc/pgbackrest/conf.d/10-secret.conf)" "1"
printf '%s\n' "$K" > /run/secrets/pgbackrest_s3_key

# 5 failures: exit codes, no conf change, never a value on stderr
rm -f /etc/pgbackrest/conf.d/10-secret.conf
mv /run/secrets/pgbackrest_s3_key /run/secrets/.k
err=$($H -- true 2>&1); rc=$?; check "missing key file: exit 65" "$rc" "65"
check "missing key file: no conf written" "$(ls /etc/pgbackrest/conf.d | wc -l)" "0"
check "missing key file: message names the file, not a value" "$(echo "$err" | grep -c -E 'AKIA|s3cr3t')" "0"
mv /run/secrets/.k /run/secrets/pgbackrest_s3_key

: > /run/secrets/pgbackrest_s3_key_secret
$H -- true 2>/dev/null; check "empty secret file: exit 65" "$?" "65"
printf '%s' "$S" > /run/secrets/pgbackrest_s3_key_secret

printf 'line1\nline2\n' > /run/secrets/pgbackrest_s3_key
$H -- true 2>/dev/null; check "line break inside a value: exit 65" "$?" "65"
printf '%s\n' "$K" > /run/secrets/pgbackrest_s3_key

# 5b a file that has bytes but no value (only a newline, only spaces) is empty too: `-s` alone passes it and
# the conf would get an empty option, which pgBackRest rejects on every archive-push
rm -f /etc/pgbackrest/conf.d/10-secret.conf
printf '\n' > /run/secrets/pgbackrest_s3_key_secret
err=$($H -- true 2>&1); rc=$?; check "newline-only secret file: exit 65" "$rc" "65"
check "newline-only secret file: no conf written" "$(ls /etc/pgbackrest/conf.d | wc -l)" "0"
check "newline-only secret file: message names the file, not a value" "$(echo "$err" | grep -c -E 'pgbackrest_s3_key_secret holds no value')" "1"
printf '%s' "$S" > /run/secrets/pgbackrest_s3_key_secret
printf '   \n' > /run/secrets/pgbackrest_s3_key
$H -- true 2>/dev/null; check "spaces-only key file: exit 65" "$?" "65"
check "spaces-only key file: no conf written" "$(ls /etc/pgbackrest/conf.d | wc -l)" "0"
printf '%s\n' "$K" > /run/secrets/pgbackrest_s3_key

# 6 --optional: both absent is fine and writes nothing; only one present is still an error
mv /run/secrets/pgbackrest_s3_key /run/secrets/.k; mv /run/secrets/pgbackrest_s3_key_secret /run/secrets/.s
$H --optional -- true; check "optional, both absent: exit 0" "$?" "0"
check "optional, both absent: nothing written" "$(ls /etc/pgbackrest/conf.d | wc -l)" "0"
mv /run/secrets/.k /run/secrets/pgbackrest_s3_key
$H --optional -- true 2>/dev/null; check "optional, only one present: exit 65" "$?" "65"
mv /run/secrets/.s /run/secrets/pgbackrest_s3_key_secret

# 7 a non-root caller cannot read a root-only 0400 secret: clear error, exit 65, nothing written
chmod 0400 /run/secrets/*
err=$(gosu postgres $H -- true 2>&1); rc=$?; check "non-root caller, root-only secret: exit 65" "$rc" "65"
check "non-root caller: message says not readable" "$(echo "$err" | grep -c 'not readable')" "1"

# 8 unwritable conf dir
err=$(PGBR_CONF_DIR=/nonexistent $H -- true 2>&1); rc=$?; check "unwritable conf dir: exit 66" "$rc" "66"

# 9 custom paths, version, usage
cp /run/secrets/pgbackrest_s3_key /tmp/k2; cp /run/secrets/pgbackrest_s3_key_secret /tmp/s2; chmod 0400 /tmp/k2 /tmp/s2
rm -f /etc/pgbackrest/conf.d/10-secret.conf
$H --key-file /tmp/k2 --secret-file /tmp/s2 --user postgres; check "custom file paths, no command: exit 0" "$?" "0"
check "custom file paths: conf written" "$(grep -c -F -x "repo1-s3-key=$K" /etc/pgbackrest/conf.d/10-secret.conf)" "1"
check "--version prints the contract version" "$($H --version)" "1"
$H --bogus 2>/dev/null; check "unknown option: exit 64" "$?" "64"

# 10 the command's own exit status passes through exec
$H --user postgres -- sh -c 'exit 7'; check "exec passes the command's exit status" "$?" "7"

echo "----"; echo "passed=$pass failed=$fail"; [ "$fail" = 0 ]
