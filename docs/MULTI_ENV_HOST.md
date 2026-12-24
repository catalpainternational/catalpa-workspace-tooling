# Several envs on one server

Several envs, of one project or of several, can share one Fedora CoreOS server. Each env runs
in a Linux account of its own, and one shared edge ends TLS for every name on the server.

This page describes what dk does today. How accounts are to be divided from here on is
decided but not built; that is [below](#decided-not-built-yet).

How to use it: [SHARED_HOST.md](SHARED_HOST.md). Proof on a VM: [examples/shared-host/EVIDENCE.md](examples/shared-host/EVIDENCE.md).

## The design

- **One account per env.** An account has its own uid, range of subordinate IDs, quadlet
  folder, systemd, Podman secrets, images and data folder. Two accounts can install units with
  the same file names at different versions and never see each other's. One account with two
  app folders isn't safe: Quadlet silently runs one of two same-named templates (measured, and
  documented upstream).
- **A server is described by its own folder,** `host.yaml` in a folder of its own: a project's
  `docker/hosts/<host>/`, or a hosts repo several projects check out beside them. An env says
  which server it is on with `host: <path to that folder>` in its info.yaml. `dk host <folder>
  render|check|ignition` needs no project.
- **Every account exists from the server's first boot, and only then.** No dk command adds an
  account to a running server, and none is planned. A new env, or one taken away, means a new
  server. This is Fedora CoreOS's own model: Ignition runs once. Under the decided model a new
  non-prod copy needs no new account (below).
- **Slots, not numbers.** host.yaml gives each account a slot (1-30), never reused. The slot
  fixes the uid (1000 + slot), the subordinate IDs, and ten loopback ports (20000 + 10 × slot
  on).
- **The shared edge** (account `edge`) takes 80 and 443 by socket activation and sends each
  name to its account's first loopback port. An env's own proxy listens there in plain HTTP and
  trusts the edge's `X-Forwarded-For`; the visitor's address survives both hops.
- **Accounts can't reach each other's slot ports.** A container given the host's loopback
  (pasta's `--map-host-loopback`) could otherwise reach every account's. A firewall rule lets
  an account's ten ports take connections only from the account itself and the edge, on every
  loopback address (127.0.0.0/8 and ::1). It doesn't cover any other port, nor the server's
  outside address: dk's own listeners use a slot port on 127.0.0.1, but a project's unit that
  binds something else is reachable. The rule tells accounts apart by the uid that owns the
  connecting socket, which is the account's own for pasta and for an edge image that runs as
  root in its container. An `edge.image` that runs as another user connects as one of the
  account's subordinate IDs, and the firewall refuses it.
- **Images come from a registry.** That is all dk does today; building on the server is decided
  but not built (below).

Names: `core` is the admin account and runs no app; host.yaml names the others,
`deploy` by habit when there is one.

## Decided, not built yet

Until these land, the design above is what dk does.

- **One account per project and trust level,** not one per env. A project's production keeps
  its own. All of a project's non-prod copies (staging, a release candidate, a developer's
  copy) share one non-prod account as named copies, the way containerwharf runs Partisipa
  staging today. Inside that account copies share a uid, so the firewall can't keep one copy
  from another's database: separation is between accounts only.
- **Every account is made once, at provisioning.** Whatever Ignition can set up stays there:
  accounts, firewall, edge routes, per-account settings. There is no add-account command.
- **A wildcard name per non-prod account,** so a new copy needs no new route. The edge gets its
  certificates on demand, after a check that the copy exists. To keep Let's Encrypt from
  issuing the same certificates again and again, the edge's certificates move to the data disk
  so a rebuilt server can reuse them (inferred, not yet tried), and test servers use internal
  TLS. A central certificate store is for later.
- **Backups per account:** each database is backed up by the account that owns it.
- **Images are built on the server or pulled from GHCR,** chosen per env.

## An app that ships its own units

An app such as Partisipa brings its service files and the script that installs them. Its env
takes one account on the server (role `env`) and says which copy to run:

```yaml
# docker/envs/staging/info.yaml
runtime: quadlet
host: docker/hosts/shared-1
docker_host: ssh://pstaging@shared-1.example.org
app_copy:
  units: infra/quadlets        # holds bin/install-units and app.toml
  ref: origin/develop
  set: partisipa
  copy: staging
  flags: [staging, hardened, restore-from-production]
  follow_images:               # optional: move to new images under these tags without a deploy
    backend: ghcr.io/example/app/backend:staging
    frontend: ghcr.io/example/app/frontend:staging
```

The secrets are `app_copy:` in credentials.yaml, a value per role in the app's `app.toml`. With
`follow_images`, credentials.yaml also needs `registry_user` and `registry_token`; the login stays
on the server, so use a token that can only read packages.

- `dk <env> deploy` sends the commit, installs the units, sends the secrets, then starts or
  restarts the copy and waits for its health page. A running copy keeps serving while its new
  images are built. If anything stops the deploy before the restart, nothing is restarted and the
  earlier source and settings are put back, but not the app's units or an image already built:
  deploy again. A failed unit fails the deploy, unless `may_fail` lists it.
- A unit of the app that publishes a port of its own must use one of the account's other nine,
  as `PublishPort=127.0.0.1:20011:5432` (for slot 1), or `deploy` refuses it: the firewall keeps
  only those to the account. dk reads the `PublishPort=` lines of the app's Quadlet files and
  drop-ins, so a unit with `Network=host`, a port in `PodmanArgs=`, a systemd socket, a unit
  that is a symbolic link or that `install-units` writes, or a container a script starts is not checked, and other accounts may reach it.
- Taking a flag out of `flags` doesn't take it off the server: remove its file from
  `~/.config/<set>/copies/<copy>/` in the account, then deploy.
- `dk <env> refresh-data` runs the app's own `bin/refresh-data`, which stops the copy and takes a
  fresh copy of its source's data, then starts it and waits for its health page.
- `dk <env> ps` shows the commit, the units and the containers; `dk <env> logs [-f] [backend …]`
  shows their logs.
- A first deploy, and one that changes the port, also needs a login as `core`: two files that
  decide where the copy is published are root's.
- dk reads `ref` from your checkout and doesn't fetch: run `git fetch` first when it names a branch.
- A deploy holds the copy at `ref` until the followed tag next moves. A copy that has never
  followed moves to the tag's images within minutes of its first start.

Not built: rollback to an earlier commit's data, pinning the images by digest, and removing a copy.

## Not built yet

- `dk host <folder> create|destroy` on DigitalOcean: the server is made from the Ignition `dk
  host <folder> ignition` writes, by hand or by a later change.
- Backups and monitoring on a shared server: backups per account are decided; one Zabbix agent
  needs a way into each account.
- Several names per account work (host.yaml `names:` is a list), so a `metabase.<name>` or
  `www.<name>` goes to the same account as the site's own name.
- An env with several accounts, for a site that keeps two versions side by side and switches
  between them. host.yaml keeps the `role` key for it.
- Dropping key logins altogether. An account takes host.yaml's `ssh_authorized_keys` plus its
  own, from a root-owned file, so an operator key listed on one env can't log in to another's
  and no account can add a key. It can also take a certificate authority's certificates
  (`ssh_user_ca`) for the names in its `ssh_ca_principals`, so a person is added by signing a
  certificate, not by rebuilding the server.
