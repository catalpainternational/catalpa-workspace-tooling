# Post-quantum cryptography

Context: the 2 Dec 2026 joint statement from Amazon, Anthropic, Apple, Cloudflare, Google, Microsoft, OpenAI and Oracle backs CISA / NIST guidance to move to the NIST post-quantum (PQC) standards as soon as possible. It gives no dates or algorithm list. This page records where the tooling stands and what to check on hosts.

## Summary

- **Symmetric crypto and hashes are fine.** AES-256, SHA-256 and TLS PSKs are not broken by quantum computers at current key sizes.
- **Public-key crypto is the exposure.** RSA, ECDH, ECDSA and Ed25519 are. Key exchange matters most (harvest-now-decrypt-later: traffic recorded today, decrypted later). Signatures and certificates matter less, since forging one only helps once a quantum computer exists.
- **Tooling mostly inherits this from the software it runs** (Caddy, OpenSSH, Docker, Python TLS stack), so the response is keeping versions current, not new features.

## Component by component

| Component | Crypto | Status | Action |
|---|---|---|---|
| Caddy (app stacks) | TLS 1.3 key exchange, classical certs | Hybrid `X25519MLKEM768` key exchange is on by default from Caddy 2.10 (Go 1.24). Certs stay classical; PQC certs are not yet practical. | Run Caddy ≥ 2.10 (see below). |
| Zabbix agent PSK | Symmetric (`zbx_tlspsk`) | Not affected. | Use a 256-bit PSK; keep `ZBX_TLSCONNECT=psk`. |
| pgBackRest | S3 over TLS; no repo encryption configured | No `repo1-cipher-type` is set by tooling, so backups rely on the S3 provider's encryption. TLS transport follows the Caddy/Go point. | Separate decision: enable pgBackRest `aes-256-cbc` repo encryption if provider-independent encryption is wanted. Not a quantum issue. |
| restic | AES-256 + password | Not affected. | Use a long random `restic_*_password`. |
| Garage DC-backup TLS | RSA 2048/4096 self-signed ([dc_backup/tls.py](../src/catalpa_tooling/dc_backup/tls.py)) | Classical cert; acceptable now. | None now; revisit when PQC certs are supported by Caddy/Go. |
| SSH to hosts | Key exchange + host/user keys | Verified 2026-12-04 from a client with OpenSSH 10.5: Ubuntu 24.04 (OpenSSH 9.6p1) and Ubuntu 22.04.2 (OpenSSH 8.9p1) hosts both negotiate hybrid `sntrup761x25519-sha512@openssh.com`. A server on OpenSSH 10+ would pick `mlkem768x25519-sha256`. Ed25519 keys are classical but only authenticate. | Check the negotiated algorithm (below); don't rely on a version number. |
| SOPS / age (`credentials.yaml`) | age X25519 recipients | **The one at-rest exposure.** A copied ciphertext could be decrypted once X25519 breaks. | Keep ciphertext out of public places; track age post-quantum recipients and SOPS support; rotate secrets when migrating. |

## Version pins to review

| Where | Pin | Note |
|---|---|---|
| `dc_backup/paths.py` `DEFAULT_CADDY_IMAGE` | `caddy:2.9-alpine` | Below 2.10: no default hybrid key exchange. Bump to `caddy:2.10-alpine` or later. |
| `local_proxy.py` `CADDY_IMAGE` | `caddy:2-alpine` | Floats to latest 2.x; fine, local dev only. |
| Consumer projects' Caddy images (`Caddy_IMAGE`) | project-owned | Check each project's Caddy base image is ≥ 2.10. |

## Host checklist

Run the read-only helper from your workstation (OpenSSH ≥ 9.0 client). It needs a remote user that can run `docker` and read `/etc/zabbix` and `/var/lib/docker/volumes` (normally `root`):

```bash
scripts/pqc-host-check.sh root@host1 root@host2
scripts/pqc-host-check.sh --tls root@host1   # also probe HTTPS from this machine
```

It reports `PASS`/`WARN`/`INFO` per host and exits 1 if any host has a `WARN`. It checks whatever is present, so it works on dk (Docker) hosts and on native hosts (nginx, systemd services, no Docker):

| Check | PASS when |
|---|---|
| SSH key exchange | negotiated algorithm is `sntrup761x25519…` or `mlkem768x25519…` |
| Caddy (Docker hosts: every running container with `caddy` in its name or image) | version ≥ 2.10 |
| nginx (native hosts) | built with OpenSSL ≥ 3.5; `ssl_ecdh_curve` is listed for context |
| Zabbix agent (`/etc/zabbix/zabbix-agent2.docker.env`, or `zabbix_agent2.conf` / `zabbix_agentd.conf`) | `TLSConnect=psk` and PSK ≥ 64 hex chars; the key is never printed |
| pgBackRest (conf volume or `/etc/pgbackrest`) | `PASS` if any config file sets a `repoN-cipher-type`; otherwise one `INFO` line saying none is set across N files (never `WARN`) |
| Native PostgreSQL | `INFO`; `WARN` only if it listens beyond localhost with `ssl` off |
| `--tls`: HTTPS from this machine | `openssl s_client -groups X25519MLKEM768` negotiates a hybrid group (needs a local OpenSSL ≥ 3.5; set `OPENSSL=` or use Homebrew's `openssl@3`) |

OS release and server OpenSSH version are listed for context.

**Login failures.** The script uses `BatchMode`, so it never prompts. When `ssh` cannot log in, the host gets a single `WARN ssh:` line with the reason, and the remote checks are skipped (the `--tls` probe still runs):

| Message | Meaning and what to do |
|---|---|
| `host key not in known_hosts` | Never connected from this machine. SSH to it once and check the fingerprint, or re-run with `--accept-new`. |
| `host key CHANGED` | The fingerprint differs from `known_hosts`: usually a rebuilt droplet, but possibly an attacker. Verify it out of band, then `ssh-keygen -R <host>` and retry. The script never accepts a changed key, even with `--accept-new`. |
| `login refused` | Wrong user, or no usable key or agent identity. |
| `unreachable` | Timeout, connection refused, or the name doesn't resolve. |

`--accept-new` sets `StrictHostKeyChecking=accept-new`: unknown hosts are trusted on first connect and written to `~/.ssh/known_hosts`. That is trust on first use, so only use it for hosts you expect to be yours, such as a list from `doctl`.

**Requirements and safety.** The remote user must be able to read the configs above and run `docker`, `nginx -T` and `psql` where present (normally `root`). The script only reads: it never changes a host and never prints the Zabbix PSK, only its length. Everything except the SSH key exchange and the optional `--tls` probe comes from one SSH session per host. The script has no automated tests. It was run against a native Ubuntu 22.04 host; the Docker/Caddy and `--tls` paths were checked only with canned output, so if a result looks wrong, read the probe at the top of [scripts/pqc-host-check.sh](../scripts/pqc-host-check.sh).

Example output for a native Ubuntu 22.04 host:

```text
== root@host ==
PASS  ssh kex: sntrup761x25519-sha512@openssh.com (hybrid post-quantum)
INFO  os: Ubuntu 22.04.2 LTS
INFO  server ssh: OpenSSH_8.9p1 Ubuntu-3ubuntu0.18, OpenSSL 3.0.2 15 Mar 2022
INFO  docker: not installed (native host)
WARN  nginx: built with OpenSSL 3.0.2 (< 3.5, no ML-KEM; HTTPS key exchange is classical)
INFO  nginx: ssl_ecdh_curve=default (if set without X25519MLKEM768 it disables the hybrid)
PASS  zabbix (native:/etc/zabbix/zabbix_agent2.conf): TLSConnect=psk
PASS  zabbix (native:/etc/zabbix/zabbix_agent2.conf): PSK length 64 hex chars (>= 64)
INFO  pgbackrest: no repo cipher in 3 config file(s) (relies on S3 provider encryption)
INFO  postgres: 14.24 (Ubuntu 14.24-0ubuntu0.22.04.1) ssl=on listen_addresses=localhost

1 host(s) with WARN.
```

A fleet check is a loop over your hosts: `scripts/pqc-host-check.sh $(cat hosts.txt)`, where `hosts.txt` holds `user@host` entries. The exit status is 1 if any host has a `WARN`, so it can also gate a CI step if you ever want that.

### Native nginx hosts

Unlike Caddy (which brings its own Go TLS stack), nginx uses the system OpenSSL. Ubuntu 22.04 and 24.04 ship OpenSSL 3.0.x, which has no ML-KEM, so HTTPS key exchange on those hosts is classical and the script will `WARN`. Patching won't fix it; the options are a TLS front end that supports hybrid groups (for example Caddy or a CDN), nginx built against OpenSSL ≥ 3.5, or a distribution release that ships it. This is harvest-now-decrypt-later exposure for web traffic only. Decide per host whether it is worth acting on before the guidance dates are known.

The same checks by hand:

- [ ] Caddy image ≥ 2.10.
- [ ] `ssh -vv <host> 2>&1 | grep -i "kex: algorithm"` shows a hybrid (`sntrup761x25519…` or `mlkem768x25519…`), not `curve25519-sha256`. The client needs OpenSSH ≥ 9.0 for this to be meaningful.
- [ ] Zabbix PSK is 256-bit and `ZBX_TLSCONNECT=psk`.
- [ ] Verify key exchange from a client: `curl -v --curves X25519MLKEM768 https://<host>` (needs a curl/OpenSSL build with ML-KEM), or check a browser's TLS details.

## Revisit when

- age / SOPS ship post-quantum recipients.
- Caddy or Go support PQC certificates or signatures.
- CISA / NIST publish dates that apply to our stack.
