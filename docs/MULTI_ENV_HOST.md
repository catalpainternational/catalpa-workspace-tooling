# Several envs on one server

Several envs, of one project or of several, can share one Fedora CoreOS server. Each env runs
in a Linux account of its own, and a blue/green site runs in three: one for what both colours
share, and one per colour. One shared edge ends TLS for every name on the server.

This page describes what dk does today. How accounts are to be divided from here on is
decided but not built; that is [below](#decided-not-built-yet).

How to use it: [SHARED_HOST.md](SHARED_HOST.md). Proof on a VM: [examples/shared-host/EVIDENCE.md](examples/shared-host/EVIDENCE.md).

## The design

- **One account per env, or per site and colour.** An account has its own uid, range of
  subordinate IDs, quadlet folder, systemd, Podman secrets, images and data folder. Two
  accounts can install units with the same file names at different versions and never see
  each other's. One account with two app folders isn't safe: Quadlet silently runs one of
  two same-named templates (measured, and documented upstream).
- **A server is described by its own folder,** `host.yaml` in a folder of its own: a
  project's `docker/hosts/<host>/`, or a hosts repo several projects check out beside them.
  An env says which server it is on with `host: <path to that folder>` in its info.yaml.
  `dk host <folder> render|check|ignition` needs no project.
- **Every account exists from the server's first boot, and only then.** No dk command adds an
  account to a running server, and none is planned. A new env, or one taken away, means a new server. This is Fedora CoreOS's own
  model: Ignition runs once. Under the decided model a new non-prod copy needs no new account
  (below).
- **Slots, not numbers.** host.yaml gives each account a slot (1-30), never reused. The slot
  fixes the uid (1000 + slot), the subordinate IDs, and ten loopback ports
  (20000 + 10 × slot on).
- **The shared edge** (account `edge`) takes 80 and 443 by socket activation and sends each
  name to its account's first loopback port. A plain env's own proxy listens there in plain
  HTTP and trusts the edge's `X-Forwarded-For`; the visitor's address survives both hops.
- **Accounts reach each other only through the loopback ports their slot gives them**
  (pasta's `--map-host-loopback`; Podman's `host.containers.internal` reaches only the
  server's outside address, by design). A firewall rule lets an account's ports take
  connections only from its own env's accounts and the edge, on every loopback address
  (127.0.0.0/8 and ::1). dk's own listeners bind 127.0.0.1 only; a project's unit that binds
  every address is also reachable on the server's outside address, which the rule doesn't cover. It tells them apart by the uid that owns the connecting socket, which
  is the account's own for pasta and for an edge image that runs as root in its container. An
  `edge.image` that runs as another user connects as one of the account's subordinate IDs,
  and the firewall refuses it.
- **A blue/green site runs the units the project ships.** Each account installs one version:
  `site` (the database, the front, the hooks' scripts), and `blue` and `green` each at their
  own version, from a git ref or a folder. dk adds one drop-in per unit that publishes a
  port. The site's own scripts freeze, thaw and switch, as Partisipa's do. dk drives each
  step over SSH as each account, in the order of Partisipa's own `deploy-site`.
- **Settings travel as secrets per account,** from the env's credentials.yaml under
  `site:`, `blue:` and `green:`, as containerwharf does. dk creates them; the app's units
  mount them.
- **Images come from a registry.** That is all dk does today; building on the server is
  decided but not built (below).

Names: `core` is the admin account and runs no app; `deploy` is a plain env's
account unless host.yaml says otherwise; a blue/green site's accounts are `site`, `blue` and
`green`, prefixed with the site when a server holds several (`s37-site`).

## Decided, not built yet

Until these land, the design above is what dk does.

- **One account per project and trust level,** not one per env. A project's production keeps
  its own accounts: a blue/green production site stays three (`site`, `blue`, `green`),
  because dk's units have plain names and two colours in one account collide (measured). All of a project's non-prod copies (staging, a release
  candidate, a developer's copy) share one non-prod account as named copies, the way
  containerwharf runs Partisipa staging today. Inside that account copies share a uid, so the
  firewall can't keep one copy from another's database: separation is between accounts only.
- **Every account is made once, at provisioning.** Whatever Ignition can set up stays there:
  accounts, firewall, edge routes, per-account settings. There is no add-account command.
- **A wildcard name per non-prod account,** so a new copy needs no new route. The edge gets
  its certificates on demand, after a check that the copy exists. To keep Let's Encrypt from
  issuing the same certificates again and again, the edge's certificates move to the data
  disk so a rebuilt server can reuse them (inferred, not yet tried), and test servers use
  internal TLS.
  A central certificate store is for later.
- **One SSH certificate login per account,** in place of today's one key list for every
  account, so staging's deploy login can't log in as production. `core` keeps an emergency
  key.
- **Backups per account:** each database is backed up by the account that owns it.
- **Staging and production switch differently.** Staging may flip the route between two
  running colours, after the new colour's database is reset from production. Production must
  stop the live colour, freeze the database, start the new colour and then switch, so
  migrations run against a frozen database that a rollback can return to. dk's `deploy`
  (above) is the production kind.
- **Images are built on the server or pulled from GHCR,** chosen per env.

## What Partisipa's units need to run this way

Read from partisipa-import's `infra/quadlets` on 28 Nov 2026, unless marked otherwise. This change
touches no Partisipa code; this is the list for whoever moves Partisipa onto it. The test app `tests/fixtures/fcos/bluegreen-app` has the
same shape in miniature.

- **The split already exists.** The site set (`partisipa-site@`, `partisipa-db@`: the
  router, postgres, memcached, Metabase) goes to the `site` account, and the copy set
  (`partisipa@<copy>`: web, backend, migrate, post-migration tasks, collectstatic) to
  `blue` and `green`.
- **The pods keep `Network=edge-net.network`.** dk's drop-in clears it and puts in the
  host-loopback network (measured: an empty `Network=` in a drop-in resets the list).
- **The site's internal network becomes loopback ports.** app.toml lists them under
  `[ports]`: `edge` (the router), `colour` (a copy's front), and `db`, `memcached` and
  `metabase` (the site's). The router reaches Metabase that way too: the router's pod and
  the database pod are two pods of the site account, joined today by install-units' internal
  network, which dk's drop-in replaces.
- **install-units isn't run on a server.** dk installs the units itself, so install-units'
  server jobs aren't done: the shared-db network and its drop-ins
  (`partisipa-db@<site>.pod.d/shared-db.conf`, `partisipa@<copy>.pod.d/shared-db.conf`) and
  the edge route. Running install-units in an account as well would give a pod two
  `Network=` sources.
- **Each copy's settings name those ports.** `DATABASE_URL`, `MB_DB_CONNECTION_URI`,
  `METABASE_INTERNAL_URL` and `MEMCACHED_LOCATION` name `partisipa-<site>-db` today and
  would name `169.254.1.3:<port>`.
- **The secrets are already named per instance** (`partisipa-<copy>-dotenv`,
  `partisipa-<site>-db-postgres-password`…); dk creates them in the right account.
- **The hooks map to existing scripts:**

  | dk hook | Partisipa script | Change needed |
  |---|---|---|
  | frozen | `snapshot-db <site> frozen` | none |
  | freeze | `snapshot-db <site> freeze` | none: SQL in the site's postgres |
  | thaw | `snapshot-db <site> thaw` | none |
  | done | `snapshot-db <site> take-frozen` | none: it prints the dump's path |
  | switch | `switch-site <site> <colour>` | its health check (`podman exec` into the copy) and its upstream (`partisipa-<copy>:80`) must use the copy's loopback port, passed as an argument; its Metabase upstream (`partisipa-<site>-db:3000`) likewise |
  | rollback | `snapshot-db <site> restore <snapshot>` | none: rollback-site's own steps (refuse first when there's no snapshot, nothing set aside and no mark; stop both copies, thaw when there's no snapshot, start, switch; unlike rollback-site, dk runs no `thaw` when nothing is set aside) are what dk does |
  | keep | `snapshot-db <site> keep` | none: a dump of what a rollback throws away, kept in `snapshots/kept/` |

- **Images from GHCR:** today the site's postgres image is built with a copy and re-tagged
  for the site; the site account would pull its own.

## Not built yet

- `dk host <folder> create|destroy` on DigitalOcean: the server is made from the Ignition
  `dk host <folder> ignition` writes, by hand or by a later change.
- Backups and monitoring on a shared server: backups per account are decided; one
  Zabbix agent needs a way into each account.
- Several names per account work (host.yaml `names:` is a list), so Partisipa's
  `metabase.<name>` and `www.<name>` go to the site account with its own name.
- `logs`, `ps` and `exec` for a blue/green site's accounts: use `ssh <account>@<server>`.
- A deploy trigger from a tag, and a trial run of the next release's migrations before the
  outage.
- A lock left by a dk that was killed (`~/.local/state/dk/<env>/lock` in the site account)
  isn't detected: remove it by hand.
- Every account takes the same `ssh_authorized_keys`, so whoever holds dk's key can log in
  to any env's account. The loopback firewall separates containers, not people. A
  certificate login per account is decided.
- app.toml is trusted: dk installs its units as root (their names can't leave the account's
  folder) and runs its hooks as the site account.
- Keeping a dump per deploy: as in Partisipa today, a deploy that fails and puts itself
  back clears the rollback record, so `rollback` then has nothing to go back to.
