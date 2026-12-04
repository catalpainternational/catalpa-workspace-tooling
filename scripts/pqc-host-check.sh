#!/usr/bin/env bash
# Read-only post-quantum / crypto posture check for deploy hosts. See docs/POST_QUANTUM.md.
#
# Usage: scripts/pqc-host-check.sh [-h] [user@]host [[user@]host ...]
#
# Run from your workstation (OpenSSH >= 9.0 client). Per host it reports:
#   - SSH key exchange the client and server actually negotiate
#   - OS release and server OpenSSH version
#   - Caddy version in every running container with "caddy" in its name or image
#   - Zabbix agent TLS mode and PSK length (the key itself is never printed)
#   - pgBackRest repo encryption setting in the materialized conf volume
#
# Needs a remote user that can run docker and read /etc/zabbix and /var/lib/docker/volumes
# (normally root). Nothing is changed on the host. Exit status is 1 if any host has a WARN.
set -uo pipefail

MIN_CADDY_MINOR=10   # Caddy 2.10 (Go 1.24) enables hybrid X25519MLKEM768 by default
MIN_PSK_HEX=64       # 64 hex chars = 256-bit PSK

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

if [[ $# -eq 0 || "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  [[ $# -eq 0 ]] && exit 2 || exit 0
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

envfile=/etc/zabbix/zabbix-agent2.docker.env
if [ -r "$envfile" ]; then
  tc=$(grep -E '^ZBX_TLSCONNECT=' "$envfile" | tail -1 | cut -d= -f2-)
  psk=$(grep -E '^ZBX_TLSPSK=' "$envfile" | tail -1 | cut -d= -f2- | tr -d '\r\n ')
  echo "zbx=present|${tc:-unset}|${#psk}"
elif [ -e "$envfile" ]; then
  echo "zbx=unreadable"
else
  echo "zbx=absent"
fi

found=0
for f in /var/lib/docker/volumes/*pgbackrest_conf/_data/conf.d/*.conf /var/lib/docker/volumes/*pgbackrest_conf/_data/*.conf; do
  [ -r "$f" ] || continue
  found=1
  c=$(grep -E '^[[:space:]]*repo[0-9]*-cipher-type[[:space:]]*=' "$f" | tail -1 | cut -d= -f2- | tr -d ' ')
  echo "pgbr=$f|${c:-none}"
done
[ "$found" -eq 0 ] && echo "pgbr=absent"
exit 0
REMOTE

warn_total=0

for target in "$@"; do
  host_warn=0
  printf '\n== %s ==\n' "$target"

  # 1. Key exchange the client negotiates with this server.
  kex=$(ssh -vv -o BatchMode=yes -o ConnectTimeout=10 "$target" true 2>&1 | sed -n 's/.*kex: algorithm: //p' | head -1)
  case "$kex" in
    sntrup761x25519*|mlkem768x25519*) echo "PASS  ssh kex: $kex (hybrid post-quantum)" ;;
    "")                               echo "WARN  ssh kex: could not determine (connection failed?)"; host_warn=1 ;;
    *)                                echo "WARN  ssh kex: $kex (classical only)"; host_warn=1 ;;
  esac

  # 2. Everything else, from one SSH session.
  if ! probe=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$target" 'bash -s' <<<"$REMOTE_PROBE" 2>/dev/null); then
    echo "WARN  remote probe failed (ssh/bash not available as this user)"
    warn_total=$((warn_total + 1))
    continue
  fi

  os=$(sed -n 's/^os=//p' <<<"$probe" | head -1)
  sshver=$(sed -n 's/^sshver=//p' <<<"$probe" | head -1)
  echo "INFO  os: ${os:-unknown}"
  echo "INFO  server ssh: ${sshver:-unknown}"

  if grep -q '^docker=missing' <<<"$probe"; then
    echo "INFO  docker not installed; skipping container checks"
  fi

  caddies=$(sed -n 's/^caddy=//p' <<<"$probe")
  if [[ -z "$caddies" ]]; then
    echo "INFO  caddy: no running container with caddy in its name/image"
  else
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
  fi

  zbx=$(sed -n 's/^zbx=//p' <<<"$probe" | head -1)
  case "$zbx" in
    absent)     echo "INFO  zabbix: no /etc/zabbix/zabbix-agent2.docker.env" ;;
    unreadable) echo "WARN  zabbix: env file exists but is not readable by this user"; host_warn=1 ;;
    present\|*)
      IFS='|' read -r _ tlsconnect psklen <<<"$zbx"
      if [[ "$tlsconnect" != "psk" ]]; then
        echo "WARN  zabbix: ZBX_TLSCONNECT=$tlsconnect (want psk)"; host_warn=1
      else
        echo "PASS  zabbix: ZBX_TLSCONNECT=psk"
      fi
      if [[ "${psklen:-0}" -eq 0 ]]; then
        echo "WARN  zabbix: ZBX_TLSPSK not set in env file"; host_warn=1
      elif (( psklen >= MIN_PSK_HEX )); then
        echo "PASS  zabbix: PSK length $psklen hex chars (>= $MIN_PSK_HEX)"
      else
        echo "WARN  zabbix: PSK length $psklen hex chars (< $MIN_PSK_HEX, i.e. under 256-bit)"; host_warn=1
      fi
      ;;
  esac

  pgbr=$(sed -n 's/^pgbr=//p' <<<"$probe")
  if [[ "$pgbr" == "absent" || -z "$pgbr" ]]; then
    echo "INFO  pgbackrest: no readable conf volume"
  else
    while IFS='|' read -r pfile pcipher; do
      if [[ "$pcipher" == "none" ]]; then
        echo "INFO  pgbackrest: no repo cipher in $pfile (relies on S3 provider encryption)"
      else
        echo "PASS  pgbackrest: repo cipher $pcipher in $pfile"
      fi
    done <<<"$pgbr"
  fi

  (( host_warn )) && warn_total=$((warn_total + 1))
done

printf '\n'
if (( warn_total )); then
  echo "$warn_total host(s) with WARN."
  exit 1
fi
echo "No WARN."
