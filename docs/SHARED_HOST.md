# A server shared by several envs: how to

Why it works this way: [MULTI_ENV_HOST.md](MULTI_ENV_HOST.md). A complete example is in
[examples/shared-host/](examples/shared-host/): the server `shared-1` and an env on it
(`nextgen`).

This is how dk works today: one account per env. The model decided next (one account per
project and trust level, non-prod copies sharing one account, a login per account) changes
host.yaml and the steps below once it is built; see
[MULTI_ENV_HOST.md](MULTI_ENV_HOST.md#decided-not-built-yet).

## 1. Describe the server

A folder with a `host.yaml`. Put it in the project (`docker/hosts/<host>/`) when one project
uses the server, or in a hosts repo checked out beside the projects when several do.

```yaml
hostname: shared-1
timezone: Asia/Dili
admin_keys: [ssh-ed25519 AAAA… admin]          # core: admins, root through sudo
ssh_authorized_keys: [ssh-ed25519 AAAA… dk]    # every account: dk and CI, no sudo (to become a login per account)
update_window: {days: [Sun], start: "02:00", minutes: 60}
edge: {tls: acme, email: ops@example.org}       # tls: internal for a test server
retired_slots: []                               # slots of accounts gone with an old server
accounts:
  - {name: deploy, slot: 1, project: nextgen, env: staging, names: [nextgen.example.org]}
  - {name: training, slot: 2, project: nextgen, env: training, names: [training.example.org]}
  - {name: partisipa, slot: 3, project: partisipa, env: staging,
     names: [partisipa.example.org, metabase.partisipa.example.org]}
```

- An env has one account. `project` is the project's tooling.yaml name; `env` its env's name.
  An account can also say `role: env`, the default; dk refuses any other role.
- `name` can't be `root`, `core`, `edge`, or a user or group Fedora CoreOS already has
  (`sshd`, `nobody`, `chrony`, `wheel` and the rest).
- `names` are what the edge serves from this account. Each is a full domain name:
  no wildcards, since the edge's certificates come by an HTTP challenge.
- `edge.image` replaces the edge's Caddy image. It must run as root in its container, as
  Caddy's own image does, or the loopback firewall refuses its connections.
- A key line may start `cert-authority` (an SSH CA for that login).
- `swap_gib: 8` gives the server swap: half its memory compressed, then a file of that many
  GiB. Like the accounts it comes from the first boot, so decide it before building the server.
- `insecure_registries: [host:port]` only for a test registry (the VM's); dk asks no login to pull from it.

Then:

```console
$ dk host docker/hosts/shared-1 render     # writes docker/hosts/shared-1/generated/: commit it
$ dk host docker/hosts/shared-1 check      # fails if generated/ differs from a fresh render
$ dk host docker/hosts/shared-1 ignition -o shared-1.ign
```

Boot a new Fedora CoreOS server with that Ignition (DigitalOcean user data, or QEMU's
`-fw_cfg name=opt/com.coreos/config,file=shared-1.ign`). It comes up with every account, its
pinned ID range, linger, a `0750` quadlet folder, the edge on 80/443 and the loopback
firewall. **Every account comes from this first boot.** To add or remove an env, change
host.yaml, render, and build a new server; dk refuses to put an env on a server that lacks its
account.

Each account's numbers come from its slot: uid `1000 + slot`, subordinate IDs from
`589824 + (slot − 1) × 65536`, loopback ports `20000 + 10 × slot` to `+ 9`. The edge is slot 31.

## 2. Put an env on it

info.yaml gives `host:` (the folder, relative to the project) instead of the server settings
host.yaml owns (`fcos.user`, `uid`, `hostname`, `timezone`, `admin_keys`,
`ssh_authorized_keys`, `update_window`, `storage.data_volume`):

```yaml
runtime: quadlet
host: ../catalpa-hosts/shared-1
docker_host: ssh://deploy@shared-1.example.org/run/user/1001/podman/podman.sock
site_origin: [https://nextgen.example.org]
image_registry: ghcr.io/catalpainternational
image_tag: v1.2.3
```

Everything else is as for an env with a server of its own (docs/FCOS.md): `dk <env> render`,
commit, `dk <env> secrets push`, then a bare `dk <env>`. The env's proxy listens on its
account's first loopback port in plain HTTP; the edge does TLS. Its data is in
`/var/mnt/data/<account>/`, its settings in `/etc/<project>/<env>/`. `dk <env> host
ignition|provision` refuse: the server is `dk host`'s.
