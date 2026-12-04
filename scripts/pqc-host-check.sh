#!/usr/bin/env bash
# Read-only post-quantum / crypto posture check for deploy hosts. See docs/POST_QUANTUM.md.
#
# Usage: scripts/pqc-host-check.sh [--tls] [-h] [user@]host [[user@]host ...]
#
# Run from your workstation (OpenSSH >= 9.0 client). Per host it reports whatever is present,
# so it works for dk (Docker) hosts and for native hosts (nginx, systemd services, no Docker):
#   - SSH key exchange the client and server actually negotiate
#   - OS release and server OpenSSH version
#   - Docker hosts: Caddy version in every running container with "caddy" in its name or image
#   - Native hosts: nginx's OpenSSL version and ssl_ecdh_curve setting
#   - Zabbix agent TLS mode and PSK length, containerized or native (the key is never printed)
#   - pgBackRest repo encryption setting (conf volume or /etc/pgbackrest)
#   - Native PostgreSQL: version, ssl and listen_addresses
#   --tls  also probe https://<host>:443 from this machine and report whether a hybrid
#          post-quantum group (X25519MLKEM768) is negotiated. Needs an OpenSSL >= 3.5 here
#          (set OPENSSL=/path/to/openssl; Homebrew's openssl@3 is tried automatically).
#
#   --accept-new  trust unknown host keys on first connect (ssh StrictHostKeyChecking=accept-new,
#          which writes to ~/.ssh/known_hosts). A CHANGED host key is still refused.
#
# Needs a remote user that can read the configs above and run docker/nginx/psql if present
# (normally root). Nothing is changed on the host. Exit status is 1 if any host has a WARN.
set -uo pipefail

MIN_CADDY_MINOR=10   # Caddy 2.10 (Go 1.24) enables hybrid X25519MLKEM768 by default
MIN_OPENSSL_MINOR=5  # OpenSSL 3.5 adds ML-KEM and enables X25519MLKEM768 by default
MIN_PSK_HEX=64       # 64 hex chars = 256-bit PSK

usage() {
  sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'
}

# Turn ssh's stderr into a one-line reason. Host-key problems are the common failure when
# BatchMode refuses to prompt, so say what to do about each.
ssh_failure_hint() {
  local err="$1" host="${2#*@}"
  if grep -q 'REMOTE HOST IDENTIFICATION HAS CHANGED' <<<"$err"; then
    echo "host key CHANGED (rebuilt droplet, or possibly an attacker): verify it, then 'ssh-keygen -R $host' and retry"
  elif grep -q 'Host key verification failed' <<<"$err"; then
    echo "host key not in known_hosts: ssh to it once to verify the fingerprint, or re-run with --accept-new"
  elif grep -q 'Permission denied' <<<"$err"; then
    echo "login refused (wrong user, or no usable key/agent identity)"
  elif grep -qiE 'timed out|refused|No route|Could not resolve|unreachable' <<<"$err"; then
    echo "unreachable: $(grep -iE 'timed out|refused|No route|Could not resolve|unreachable' <<<"$err" | head -1)"
  else
    echo "ssh failed: $(grep -vE '^(debug[0-9]:|OpenSSH_|Warning:)' <<<"$err" | grep -v '^[[:space:]]*$' | head -1)"
  fi
}

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
do_tls=0
targets=()
for arg in "$@"; do
  case "$arg" in
    -h|--help)    usage; exit 0 ;;
    --accept-new) SSH_OPTS+=(-o StrictHostKeyChecking=accept-new) ;;
    --tls)     do_tls=1 ;;
    -*)        echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    *)         targets+=("$arg") ;;
  esac
done
if [[ ${#targets[@]} -eq 0 ]]; then
  usage >&2
  exit 2
fi

# Remote probe: prints KEY=VALUE lines only. Must never print secrets.
read -r -d '' REMOTE_PROBE <<'REMOTE' || true
echo "os=$( . /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"
echo "sshver=$(ssh -V 2>&1 | head -1)"

if command -v docker >/dev/null 2>&1; then
  docker ps --format '{{.Names}} {{.Image}}' 2>/dev/null | grep -i caddy | while read -r name image; do
    ver=$(docker exec "$name" caddy version 2>/dev/null | head -1 | awk '{print $1}')
    echo "caddy=$name|$image|${ver:-unknown}"
  done
else
  echo "docker=missing"
fi

if command -v nginx >/dev/null 2>&1; then
  nv=$(nginx -V 2>&1 | sed -n 's/.*built with OpenSSL \([0-9][0-9.]*[a-z]*\).*/\1/p' | head -1)
  nc=$(nginx -T 2>/dev/null | grep -E '^[[:space:]]*ssl_ecdh_curve' | sed 's/;.*//' | awk '{print $2}' | sort -u | paste -sd, -)
  echo "nginx=${nv:-unknown}|${nc:-default}"
fi

envfile=/etc/zabbix/zabbix-agent2.docker.env
if [ -r "$envfile" ]; then
  tc=$(grep -E '^ZBX_TLSCONNECT=' "$envfile" | tail -1 | cut -d= -f2-)
  psk=$(grep -E '^ZBX_TLSPSK=' "$envfile" | tail -1 | cut -d= -f2- | tr -d '\r\n ')
  echo "zbx=docker|${tc:-unset}|${#psk}"
elif [ -e "$envfile" ]; then
  echo "zbx=unreadable"
fi
for conf in /etc/zabbix/zabbix_agent2.conf /etc/zabbix/zabbix_agentd.conf; do
  [ -r "$conf" ] || continue
  tc=$(grep -E '^TLSConnect=' "$conf" | tail -1 | cut -d= -f2-)
  pf=$(grep -E '^TLSPSKFile=' "$conf" | tail -1 | cut -d= -f2-)
  len=0
  if [ -n "$pf" ] && [ -r "$pf" ]; then
    len=$(tr -d ' \r\n' < "$pf" | wc -c | tr -d ' ')
  fi
  echo "zbx=native:$conf|${tc:-unset}|$len"
done

found=0
for f in /var/lib/docker/volumes/*pgbackrest_conf/_data/conf.d/*.conf \
         /var/lib/docker/volumes/*pgbackrest_conf/_data/*.conf \
         /etc/pgbackrest.conf /etc/pgbackrest/pgbackrest.conf /etc/pgbackrest/conf.d/*.conf; do
  [ -r "$f" ] || continue
  found=1
  c=$(grep -E '^[[:space:]]*repo[0-9]*-cipher-type[[:space:]]*=' "$f" | tail -1 | cut -d= -f2- | tr -d ' ')
  echo "pgbr=$f|${c:-none}"
done
[ "$found" -eq 0 ] && echo "pgbr=absent"

if command -v psql >/dev/null 2>&1 && id postgres >/dev/null 2>&1; then
  pg=$(cd /tmp && runuser -u postgres -- psql -Atqc "select current_setting('server_version')||'|'||current_setting('ssl')||'|'||current_setting('listen_addresses')" 2>/dev/null)
  echo "pgnative=${pg:-unreadable}"
fi
exit 0
REMOTE

find_openssl() {
  local c
  for c in "${OPENSSL:-}" /opt/homebrew/opt/openssl@3/bin/openssl /usr/local/opt/openssl@3/bin/openssl openssl; do
    [[ -n "$c" ]] || continue
    command -v "$c" >/dev/null 2>&1 || continue
    local minor
    minor=$("$c" version 2>/dev/null | sed -n 's/^OpenSSL 3\.\([0-9][0-9]*\)\..*/\1/p')
    if [[ -n "$minor" ]] && (( minor >= MIN_OPENSSL_MINOR )); then
      echo "$c"
      return 0
    fi
  done
  return 1
}

# zbx_report <label> <tlsconnect> <psk-length>; sets host_warn.
zbx_report() {
  local label="$1" tlsconnect="$2" psklen="${3:-0}"
  if [[ "$tlsconnect" != "psk" ]]; then
    echo "WARN  zabbix ($label): TLSConnect=$tlsconnect (want psk)"; host_warn=1
  else
    echo "PASS  zabbix ($label): TLSConnect=psk"
  fi
  if [[ "$psklen" -eq 0 ]]; then
    echo "WARN  zabbix ($label): PSK missing, empty or unreadable"; host_warn=1
  elif (( psklen >= MIN_PSK_HEX )); then
    echo "PASS  zabbix ($label): PSK length $psklen hex chars (>= $MIN_PSK_HEX)"
  else
    echo "WARN  zabbix ($label): PSK length $psklen hex chars (< $MIN_PSK_HEX, i.e. under 256-bit)"; host_warn=1
  fi
}

openssl_bin=""
if (( do_tls )); then
  openssl_bin=$(find_openssl) || openssl_bin=""
fi

warn_total=0
probe_err=$(mktemp)
trap 'rm -f "$probe_err"' EXIT

for target in "${targets[@]}"; do
  host_warn=0
  hostname="${target#*@}"
  printf '\n== %s ==\n' "$target"

  # 1. Key exchange the client negotiates with this server.
  # The kex line appears before host-key verification, so it can print even when the login
  # then fails; the exit status is what tells us whether we actually got in.
  kexout=$(ssh -vv "${SSH_OPTS[@]}" "$target" true 2>&1); ssh_rc=$?
  kexout=${kexout//$'\r'/}   # ssh -vv debug lines can end in CR, which garbles the report line
  kex=$(sed -n 's/.*kex: algorithm: //p' <<<"$kexout" | head -1)
  ssh_ok=1
  if (( ssh_rc != 0 )); then
    ssh_ok=0
    echo "WARN  ssh: $(ssh_failure_hint "$kexout" "$target")"
    host_warn=1
  else
    case "$kex" in
      sntrup761x25519*|mlkem768x25519*) echo "PASS  ssh kex: $kex (hybrid post-quantum)" ;;
      "")                               echo "WARN  ssh kex: could not determine"; host_warn=1 ;;
      *)                                echo "WARN  ssh kex: $kex (classical only)"; host_warn=1 ;;
    esac
  fi

  # 2. Optional: HTTPS key exchange as seen by a client.
  if (( do_tls )); then
    if [[ -z "$openssl_bin" ]]; then
      echo "INFO  tls: skipped, no OpenSSL >= 3.$MIN_OPENSSL_MINOR found locally (set OPENSSL=...)"
    else
      group=$("$openssl_bin" s_client -connect "$hostname:443" -servername "$hostname" \
        -groups X25519MLKEM768 -brief </dev/null 2>&1 | sed -n 's/^Negotiated TLS1.3 group: //p' | head -1)
      group=${group//$'\r'/}
      if [[ "$group" == *MLKEM* ]]; then
        echo "PASS  tls: $hostname:443 negotiated $group"
      else
        echo "WARN  tls: $hostname:443 did not negotiate X25519MLKEM768 (server lacks hybrid support, or unreachable)"
        host_warn=1
      fi
    fi
  fi

  # 3. Everything else, from one SSH session.
  if (( ! ssh_ok )); then
    echo "INFO  remote checks skipped (no ssh login)"
    warn_total=$((warn_total + 1))
    continue
  fi
  if ! probe=$(ssh "${SSH_OPTS[@]}" "$target" 'bash -s' <<<"$REMOTE_PROBE" 2>"$probe_err"); then
    echo "WARN  remote probe failed: $(ssh_failure_hint "$(cat "$probe_err")" "$target")"
    warn_total=$((warn_total + 1))
    continue
  fi

  probe=${probe//$'\r'/}
  os=$(sed -n 's/^os=//p' <<<"$probe" | head -1)
  sshver=$(sed -n 's/^sshver=//p' <<<"$probe" | head -1)
  echo "INFO  os: ${os:-unknown}"
  echo "INFO  server ssh: ${sshver:-unknown}"

  caddies=$(sed -n 's/^caddy=//p' <<<"$probe")
  if [[ -n "$caddies" ]]; then
    while IFS='|' read -r cname cimage cver; do
      minor=$(sed -n 's/^v\{0,1\}2\.\([0-9][0-9]*\)\..*/\1/p' <<<"$cver")
      if [[ -z "$minor" ]]; then
        echo "WARN  caddy $cname ($cimage): version unknown ($cver)"; host_warn=1
      elif (( minor >= MIN_CADDY_MINOR )); then
        echo "PASS  caddy $cname: $cver"
      else
        echo "WARN  caddy $cname: $cver (< 2.$MIN_CADDY_MINOR, no default hybrid key exchange)"; host_warn=1
      fi
    done <<<"$caddies"
  elif grep -q '^docker=missing' <<<"$probe"; then
    echo "INFO  docker: not installed (native host)"
  else
    echo "INFO  caddy: no running container with caddy in its name/image"
  fi

  nginx=$(sed -n 's/^nginx=//p' <<<"$probe" | head -1)
  if [[ -n "$nginx" ]]; then
    IFS='|' read -r nver ncurve <<<"$nginx"
    # nver looks like 3.0.13, 1.1.1 or 1.0.2n: compare major.minor against 3.$MIN_OPENSSL_MINOR.
    nmajor=${nver%%.*}
    nrest=${nver#*.}
    nminor=${nrest%%.*}
    if ! [[ "$nmajor" =~ ^[0-9]+$ && "$nminor" =~ ^[0-9]+$ ]]; then
      echo "WARN  nginx: built-with OpenSSL version unknown ($nver)"; host_warn=1
    elif (( nmajor > 3 || (nmajor == 3 && nminor >= MIN_OPENSSL_MINOR) )); then
      echo "PASS  nginx: built with OpenSSL $nver (hybrid key exchange available)"
    elif (( nmajor < 3 )); then
      echo "WARN  nginx: built with OpenSSL $nver (< 3.$MIN_OPENSSL_MINOR, no ML-KEM; this OpenSSL series is also end-of-life)"
      host_warn=1
    else
      echo "WARN  nginx: built with OpenSSL $nver (< 3.$MIN_OPENSSL_MINOR, no ML-KEM; HTTPS key exchange is classical)"
      host_warn=1
    fi
    echo "INFO  nginx: ssl_ecdh_curve=$ncurve (if set without X25519MLKEM768 it disables the hybrid)"
  fi

  zbx_lines=$(sed -n 's/^zbx=//p' <<<"$probe")
  if [[ -z "$zbx_lines" ]]; then
    echo "INFO  zabbix: no agent config found"
  else
    while IFS='|' read -r zwhere ztc zlen; do
      if [[ "$zwhere" == "unreadable" ]]; then
        echo "WARN  zabbix: env file exists but is not readable by this user"; host_warn=1
      else
        zbx_report "$zwhere" "$ztc" "$zlen"
      fi
    done <<<"$zbx_lines"
  fi

  pgbr=$(sed -n 's/^pgbr=//p' <<<"$probe")
  if [[ "$pgbr" == "absent" || -z "$pgbr" ]]; then
    echo "INFO  pgbackrest: no readable config"
  else
    # One line per host: a cipher in any config file counts, whatever the file count.
    pg_files=0
    pg_ciphers=""
    while IFS='|' read -r pfile pcipher; do
      pg_files=$((pg_files + 1))
      if [[ "$pcipher" != "none" ]]; then
        pg_ciphers="${pg_ciphers:+$pg_ciphers, }$pcipher ($pfile)"
      fi
    done <<<"$pgbr"
    if [[ -n "$pg_ciphers" ]]; then
      echo "PASS  pgbackrest: repo cipher $pg_ciphers"
    else
      echo "INFO  pgbackrest: no repo cipher in $pg_files config file(s) (relies on S3 provider encryption)"
    fi
  fi

  pgnative=$(sed -n 's/^pgnative=//p' <<<"$probe" | head -1)
  if [[ -n "$pgnative" ]]; then
    if [[ "$pgnative" == "unreadable" ]]; then
      echo "INFO  postgres: could not query (psql as postgres failed)"
    else
      IFS='|' read -r pgver pgssl pglisten <<<"$pgnative"
      echo "INFO  postgres: $pgver ssl=$pgssl listen_addresses=$pglisten"
      if [[ "$pgssl" != "on" && ! "$pglisten" =~ ^(localhost|127\.0\.0\.1|::1|)$ ]]; then
        echo "WARN  postgres: listens beyond localhost with ssl off"; host_warn=1
      fi
    fi
  fi

  (( host_warn )) && warn_total=$((warn_total + 1))
done

printf '\n'
if (( warn_total )); then
  echo "$warn_total host(s) with WARN."
  exit 1
fi
echo "No WARN."
