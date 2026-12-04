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
```

It reports `PASS`/`WARN`/`INFO` per host and exits 1 if any host has a `WARN`:

| Check | PASS when |
|---|---|
| SSH key exchange | negotiated algorithm is `sntrup761x25519…` or `mlkem768x25519…` |
| Caddy (every running container with `caddy` in its name or image) | version ≥ 2.10 |
| Zabbix agent (`/etc/zabbix/zabbix-agent2.docker.env`) | `ZBX_TLSCONNECT=psk` and `ZBX_TLSPSK` ≥ 64 hex chars; the key is never printed |
| pgBackRest | `INFO` only: reports the repo cipher, or that none is set |

OS release and server OpenSSH version are listed for context. The same checks by hand:

- [ ] Caddy image ≥ 2.10.
- [ ] `ssh -vv <host> 2>&1 | grep -i "kex: algorithm"` shows a hybrid (`sntrup761x25519…` or `mlkem768x25519…`), not `curve25519-sha256`. The client needs OpenSSH ≥ 9.0 for this to be meaningful.
- [ ] Zabbix PSK is 256-bit and `ZBX_TLSCONNECT=psk`.
- [ ] Verify key exchange from a client: `curl -v --curves X25519MLKEM768 https://<host>` (needs a curl/OpenSSL build with ML-KEM), or check a browser's TLS details.

## Revisit when

- age / SOPS ship post-quantum recipients.
- Caddy or Go support PQC certificates or signatures.
- CISA / NIST publish dates that apply to our stack.
