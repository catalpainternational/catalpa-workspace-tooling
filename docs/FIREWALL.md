# The droplet firewall

`dk <env> host create` puts every new droplet behind a DigitalOcean cloud firewall named
`dk-<droplet>` (code: `src/catalpa_tooling/doctl_firewall.py`). This page lists each rule, why it is
there and what stops working without it, so you can judge a change to it.

## Why there is one

In October 2026 a staging server whose Docker-published ports were open to the internet was used
for a cryptominer and a bandwidth-resale tunnel. DigitalOcean filters traffic **before** it reaches
the droplet, so the rules hold even where Docker's own iptables rules would get around `ufw`. The
defaults match containerwharf's hosts.

## Inbound

From anywhere (IPv4 and IPv6).

| Rule | Why | Without it |
|---|---|---|
| tcp 22 | SSH for `dk` (deploys, `apply`, `docker_host`). Open to the world because operators' IPs change; the droplet takes keys only (`PasswordAuthentication no`). | Every `dk` command that reaches the host |
| tcp 80 | HTTP, including Let's Encrypt's HTTP-01 challenge and the redirect to HTTPS | Certificates can't be issued or renewed |
| tcp 443 | HTTPS to the proxy (Caddy) | The site |
| udp 443 | HTTP/3 (QUIC) | Nothing breaks; browsers fall back to TCP |
| udp 68 | DHCP replies to the droplet. A DO firewall drops them otherwise, and the droplet comes back from its next reboot with no address. | The host loses its network at the next reboot |
| icmp | Ping, and the ICMP errors path-MTU discovery relies on | Ping-based monitoring; large transfers over some paths |

## Outbound

To anywhere. Anything not listed is blocked.

| Rule | Why |
|---|---|
| tcp 22 | Git over SSH |
| tcp + udp 53 | DNS (tcp for answers too large for udp) |
| tcp 80, 443 | `apt`, image pulls, ACME, and backups to S3-compatible storage |
| tcp 465, 587 | Mail submission (the application sending email) |
| tcp 10051 | The Zabbix agent reporting to the server, in active mode |
| udp 67 | DHCP requests (the other half of inbound 68) |
| udp 123 | NTP |
| icmp | Ping out |

## What is deliberately not open

- **Inbound anything else**, in particular database ports and every port a container publishes.
  This is the point of the firewall.
- **Outbound tcp 25.** The host can't send mail directly, only through a submission port, which
  limits it as a spam relay.
- **Most other outbound ports**: 5432 to an external database, 873 (rsync), 9418 (`git://`), custom
  API ports.

## What it does not do

It limits damage; it does not stop exfiltration. Outbound 80 and 443 go to any address, so a miner
or tunnel that speaks TLS on 443 still works. What is blocked is inbound abuse and the usual
mining-pool ports.

## Changing it

In `info.yaml`, per env:

```yaml
digitalocean:
  firewall:
    out_tcp: [5432]      # more outbound tcp ports, added to the defaults
    out_udp: [514]       # more outbound udp ports
    # out_open: true     # all outbound tcp and udp (inbound stays as above)
  # firewall: false      # no firewall at all
```

Rules are set when the firewall is made. An existing droplet isn't touched, so to change one,
edit the `dk-<droplet>` firewall in DigitalOcean (or delete it and run `host create` again, which
reuses the droplet and adds it to a new one).

### Cases that need a change

- **Passive Zabbix checks.** With `ZBX_ACTIVE_ALLOW=false` (or items of type "Zabbix agent"
  instead of "Zabbix agent (active)") the server connects to the agent on tcp 10050, which is not
  open inbound. Open it in DigitalOcean for the server's address, or switch the items to active.
  I haven't tested a passive-only host through this firewall.
- **A Zabbix server on another port** (`ZBX_SERVER_PORT`): add it to `out_tcp`.
- **An external database or other service** on its own port: add it to `out_tcp`.

## Permissions

`host create` needs `firewall:read`, `firewall:create` and `firewall:update` (to add a droplet to an
existing firewall); `host destroy` needs `firewall:read` and `firewall:delete`. See the token table
in the [README](../README.md).
