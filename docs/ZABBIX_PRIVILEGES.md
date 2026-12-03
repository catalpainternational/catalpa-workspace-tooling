# What the Zabbix agent can do on a compose host

On a compose env with `render: true` and `monitoring: zabbix`, `dk <env> render` writes the agent so
that it does **not** run as root, has no Docker socket and runs a fixed image version. This page
lists each privilege it keeps, why, and what stops working without it, so you can judge a change
(code: `src/catalpa_tooling/compose_render/monitoring.py`). The same shape runs on Fedora CoreOS
([FCOS.md](FCOS.md)). Background: issue #144.

Envs without `render: true` still get the old agent from `dk <env> zabbix install`: `--privileged`, root,
the Docker socket, and `chroot /host/root docker …` in its userparameters. That one can't be made
unprivileged without the units below, which only `render` installs. Move such an env to `render: true`
([UPGRADING_2.md](UPGRADING_2.md), section 6).

## The pieces

| Unit | Runs as | What it is |
|---|---|---|
| `<prefix>zabbix-agent2.service` | zabbix, uid 1997 | The agent. Reads host metrics and status files. Starts after the proxy. |
| `<prefix>zabbix-agent2-docker-ro.service` | uid 99, group 1995 + `docker` | HAProxy in front of `/var/run/docker.sock`, GET only, for the agent's Docker items. |
| `<prefix>zabbix-agent2-backup-status.timer` (+ `.service`) | root, on the host | Hourly (and 30 s after enabling): writes `pgbackrest info` and `restic snapshots` as JSON into `/var/lib/<project>-monitor/`. |

## The agent container

| Setting | Why | Without it |
|---|---|---|
| `--user 1997:1995` (the image's zabbix user, not root) | Nothing the agent does needs root. | n/a: this is the point |
| `--cap-drop=ALL`, `--security-opt=no-new-privileges` | No check needs a capability (the old unit needed `CAP_SYS_CHROOT` for `chroot`). Port 10050 is above 1024. | n/a |
| `--network=host` | Network items (`net.if.*`, `net.tcp.*`) and the passive port 10050 must be the host's. | Network items show the container's interface |
| `--pid=host` | Process items (`proc.*`, `proc.num`) see the host's processes. Needs no capability to read `/proc` entries the zabbix user may read. | Process items see only the agent |
| `-v /:/host/root:ro,rslave` | Disk items (`vfs.fs.*`) need to `statfs` the host's filesystems, e.g. the data volume. Read-only; as a non-root user the agent reads only what is world-readable (not `/root`, `/etc/shadow`, the Docker data directory, `*.secret.env`). `rslave` so a volume mounted after the agent started shows up. | Disk items for anything but the container's own filesystem |
| `-v <run dir>:/run/docker-ro:ro` and `docker.conf` | The Docker plugin (`docker.*` items) talks to the proxy's socket instead of `docker.sock`. | The Docker template's container items |
| `-v /var/lib/<project>-monitor:…:ro` and the userparameters file | `pgbackrest.info`, `restic.snapshots` and the `backup.status.*.mtime` items `cat` / stat the status files. | The backup items |

Gone from the old unit: `--privileged`, `--user 0:0`, `--group-add <docker gid>`, `docker.sock`,
`-v /proc:/host/proc`, `-v /sys:/host/sys`, `chroot`, and `docker pull` on every start. The
PSK identity (`zabbix-agent2.secret.env`, 0600, root) is read by `docker run`; the PSK itself is a file (`zabbix-agent2.psk`, root, group 1995, 0640) bind-mounted read-only at `/run/secrets/zbx_tlspsk` and named by `ZBX_TLSPSKFILE`, so it is not in the container's environment.

## The Docker proxy

It holds the Docker socket, so it is the one piece that stays powerful: whoever can run code as it
has the daemon. What contains it: no network (`--network=none`), read-only root filesystem, no
capabilities, a uid that is not the agent's (the agent shares the host PID namespace and must not be
able to ptrace it), and a root-owned config mounted read-only. HAProxy answers only `GET`/`HEAD` for
`_ping`, `version`, `info`, `system/df`, `images/json`, `containers/json` and
`containers/<id>/json|stats`; everything else (start, exec, create, logs, archive, secrets) gets 403.

Two things remain. **Container inspect** (`containers/<id>/json`, which the plugin needs for container
state) includes each container's environment, so an agent compromised as the zabbix user can read the
environment of every container on the host. Anything passed as a plain environment variable is
exposed that way ([COMPOSE_SECRETS.md](COMPOSE_SECRETS.md) and #149 are about moving those into
files). Second, the **docker group id** is still needed, now for the proxy (`--group-add <gid>`), and a render
can't look it up. On a host `dk <env> host create` built it is **900** on every one: the bundled cloud-config
creates the `docker` group with that ID before it installs Docker, whose package keeps a group that already
exists. `host create` records it as `docker_group_gid: 900` in `info.yaml` and the render uses it, so there
is nothing to set. On any other host (an older droplet, one `host create` reused, one built by hand) set
`zabbix_docker_group_gid: "<gid>"` under `env:` (`getent group docker` on the host). An explicit
`zabbix_docker_group_gid` always wins over the recorded one. A wrong ID fails quietly (the proxy can't read the
socket and the Docker items go unsupported), so `dk <env> diff` and `apply` ask the host for its group and
print a warning when it differs from the one in the render; they still exit as before.

## The backup status timer

`pgbackrest.info` and `restic.snapshots` used to be `chroot /host/root docker exec|run …`, which is why
the agent was root with the socket. Now a root timer on the host runs the same commands and the agent
reads the output. The item keys are unchanged. What changes: the values are **up to an hour old**, and
a failed run keeps the previous file (it logs `zabbix-backup-status: … failed` to the journal), so a stuck job shows as an old file,
not as an item error. The `backup.status.pgbackrest.mtime` and `backup.status.restic.mtime` items
carry the file's age; `docs/zabbix/catalpa-backup-status-fcos.yaml` alerts on them (import it for these
hosts too). The status files are mode 0640, group 1995, in a directory only that group can enter.

## The image

`zabbix/zabbix-agent2:alpine-7.0.32` and `haproxy:3.0.32-alpine`, set in `zabbix_systemd.py`
(`RENDERED_AGENT_IMAGE`, `RENDERED_PROXY_IMAGE`). A restart or reboot runs the same image; `docker run`
fetches it only when the host doesn't have it. Updating is a dk change you review. Override the agent
with `zabbix_image:` under `env:` in info.yaml; use a version tag (or a digest), not `latest`. The
version tracks the Zabbix 7.0 server.

## Not changed

- **Passive checks and port 10050** stay as they were (`ZBX_ACTIVE_ALLOW` defaults to true; the agent
  listens for the server too). Set `zbx_passive_allow: false` under `env:` for active checks only, once
  the host's items are active ones ([FIREWALL.md](FIREWALL.md)).
- **TLS PSK stays optional**, as before (`zbx_tlspsk` in credentials.yaml).
- **`--read-only` for the agent** is not set: the image's entrypoint writes the agent's configuration
  under `/etc/zabbix` at start.
