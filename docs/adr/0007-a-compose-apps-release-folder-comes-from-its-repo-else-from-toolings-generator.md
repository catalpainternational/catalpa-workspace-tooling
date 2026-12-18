# 7. A compose app's release folder comes from its repo, else from tooling's generator

Date: 2026-12-04
Status: Accepted 2026-12-04 (Josh, vk-2511, four decisions that day: compose apps reach
production through a generated release folder, deployed by the existing blue/green path, one
colour first; the folder is generated at release time by a generator in tooling, both tools
call it; "in repo if present, else in tooling"; dk keeps committing its render to the app
repo). Folder format agreed by cw and cwt (vk-2543, vk-2544). Not on dev-2.0 or main yet, and
mostly not built, as of 4 Dec. Built: dk's one-colour deploy and the colour's port forwards, on
Forgejo feat/one-colour-release at 29a77ed (stacked on feat/backups-in-accounts, which carries
the commits of catalpa-workspace-tooling#292, rebased, where dk's blue/green itself is),
tested, not reviewed or run on a VM (from cwt). Not built: the generator (cw, vk-2543), dk
calling it and reading `deploy/units/` (cwt, vk-2544), the `AddHost` lines, the install label's
new fields, the difference shown before a switch, the second-colour refusal, and all of
containerwharf's side
Relates to: ADR-0003; containerwharf ADR-0032, ADR-0034, ADR-0036, and ADR-0037, which
records containerwharf's half

## Context

Production on an accounts server is a blue/green set in three accounts, `site`, `blue` and
`green` (containerwharf ADR-0032), deployed by dk's blue/green or containerwharf's
(containerwharf ADR-0034). Both read one release folder: `app.toml`, `units/` and `bin/`.
Nine of the eleven apps planned for the Max VM (vk-2530) are compose apps: birth_registration,
bero, catalpa-site, jid, marktwain, NCD, pas_indmo, swlt_ws2 and tvi. They have only a compose
file. The other two are partisipa-import and gis-microplanning.

Two premises fell on the way to this decision:

- **The Max VM plan assumed every app was ready for blue/green** (vk-2525, vk-2530). No live
  app has a folder in this format yet (measured, cwt: the only one is dk's test fixture); the
  compose apps need one made for them, and Partisipa moves to it later.
- **The release folder was first said to be the one Partisipa has** (cwt). It is not:
  Partisipa's folder has the same files, but in the format containerwharf uses for test
  copies, which dk's blue/green rejects (measured, cwt). The format is dk's own blue/green one.

Three things a compose file gives for free stop working across accounts:

- **The database address.** A colour runs in another account than the site's database, so
  the name a compose file uses for it, such as `db:5432`, does not reach it.
- **Uploads.** Nine of the eleven Max VM apps keep uploads on local disk (from cwt, vk-2543,
  read from the apps' settings). birth_registration can put its attachments in object
  storage, and partisipa-import uses it when its bucket is set. Two colours in two accounts
  do not share a local disk.
- **Hooks.** A blue/green deploy needs freeze, switch and rollback hooks, which compose has no
  word for.

## Decision

1. **A generator in tooling, beside the unit renderer (ADR-0003), makes each compose app's
   release folder** from its compose file and a `release:` block per project. dk calls it
   in-process, and containerwharf calls it at its tooling pin. The block is read, by the same
   rule as decision 2, from the app repo's `tooling.yaml` if that file has a `release:` key
   at the release's commit, else from `src/catalpa_tooling/release_projects/<project>.yaml`
   in catalpa-workspace-tooling, at the tool's pin; never from containerwharf's own
   `tooling/<project>/` (coord, applying Josh's rule). No app's `tooling.yaml` has the key
   today (measured, cwt), so every block starts in tooling. Both tools can read the app's
   `tooling.yaml` at that commit (containerwharf from cw, read from its code, not run for a
   release). The install label records which source the block came from.

   ```yaml
   release:
     site: {db: 5432, redis: 6379, metabase: 3000}  # site services and their ports
     databases: [bero_db]           # what a colour's deploy freezes, thaws and dumps
     db_user: postgres              # the database superuser the hooks use
     health: /healthz               # optional
   ```

   The set is the project's name and the proxy is `tooling.yaml`'s own proxy service, so
   neither is in the block. dk's loader accepts the block (measured, cwt). Shape agreed by cw
   and cwt.
2. **In the repo if present, else generated.** If the app's repo has `deploy/units/` (a fixed
   path, in the format below) at the release's commit, that folder is used, after it is
   validated; an invalid one refuses the deploy, with no fallback to the generator. If it is
   absent, the generator makes the folder at release time (for dk, when the env is rendered),
   and no source folder, kept by hand or generated, is committed to the app's repo. dk's
   `bluegreen.units` key in info.yaml, which names any folder, stays only for dk's test fixture
   (also its VM test app) and is never read as a compose app's folder (cw and cwt); dk's loader
   still needs that change. dk still commits its render of each env to the app repo, as it does
   today, as the record of what runs; that render may hold the generator's units (Josh, 4 Dec).
3. **A release records what it was made from:** the install label holds the app's commit and
   the folder's source, either the repo or the generator (with the commit of the `release:`
   block's source and the generator's version), and the deploy's output says which. A deploy
   shows the difference from the live tree before it switches. Today dk records the ref as
   written in info.yaml and a units version, and shows no difference (measured, cwt);
   containerwharf records the tree's checksum and an operator-given label, but not the app's
   commit or the folder's source, and shows no difference (measured, cw: read from its code).
4. **The format is the one dk's blue/green already reads, unchanged:** `app.toml`, a flat
   `units/`, and `bin/` for the hooks' scripts (`fcos/bluegreen.py`, and its test fixture
   `tests/fixtures/fcos/bluegreen-app/v1`). The site's and a colour's units are told apart by
   `app.toml`'s `[site]` and `[colour]` lists, not by subfolders (cw and cwt).
5. **Each role runs as one pod, and a colour reaches the site's services by their compose
   names and ports.** The generator emits one pod per role, as the fixture does
   (`notes-site@.pod`, `notes@.pod`), and `app.toml`'s `[ports]` name the pods. The generator
   writes `AddHost=<service>:127.0.0.1` into each pod for its own services, which reach each
   other on localhost, and `AddHost=<site service>:127.0.0.1` into a colour's pod. Each tool's
   drop-in for the colour adds only a pasta port forward for each site port except the
   front's (`[ports]` `edge`, whose port 80 would clash with the app's own proxy in the pod):
   `-T,<container port>:<site's loopback port>`. So `db:5432` reaches the site's database
   unchanged, and the app's settings and `app.toml` do not change. Two refusals, from the
   folder check and dk's render, comparing only forwarded ports: a colour port whose
   container port equals a forwarded site port's, and two forwarded site ports with the same
   container port. Measured by cw on promax, rootless Podman 6.2.1 with pasta 0^20261002, one
   user: a second container in such a pod, with no network options of its own, reached
   `db:5432` on a listener at the host's 127.0.0.1 (sessions repo
   `cw-evidence/vk-2543/2026-12-04-pasta-port-map.md`). This replaces the first plan, to
   rewrite the database host and port, which cannot work for bero: its compose file sets
   `DJANGO_DB_HOST=db` with no port setting, and Redis's address is not in its compose
   environment at all (from cw, catalpa_bero bc64ab9).
6. **Generic Postgres hooks** (snapshot, switch) are written into `bin/`. containerwharf runs
   them with `/bin/bash`; dk installs them executable.
7. **An app's first release runs one colour,** blue alone (Josh): a deploy is a restart, and
   the site is down while it restarts (not yet measured). dk's and containerwharf's checks of
   a set's accounts both change to allow it.
8. **A second colour waits on uploads.** It is refused for an app until its uploads move to
   object storage or to a volume the site serves (cw and cwt). Local disk is fine with one
   colour.

## Consequences

- One generator serves both tools, so a format change is one change in tooling, picked up by
  containerwharf when it moves its pin.
- A compose app's repo gets no source folder. With dk, a change to the generator reaches an app
  when its envs are rendered again and the render committed, as with any dk upgrade. Its env's
  `info.yaml` (dk's per-env settings, in the app repo at `docker/envs/<env>/`) changes to name
  the server and blue/green, one file per env. An app may later move its `release:` block into
  its own `tooling.yaml`, or ship its own `deploy/units/`, and a release from a commit that has
  it does not use tooling's.
- Because the path is fixed, a `deploy/units/` added with a mistake refuses the deploy, with
  no fallback. No app repo has one today (measured, cwt: none in the eleven Max VM apps).
- What a server runs is traced from the install label, whichever source made it.
- Partisipa's `infra/quadlets/` (the copies format) is not read as `deploy/units/`. Partisipa
  and microplanning move to `deploy/units/` later, each as its own piece of work.
- The pods and the colour's port forwards are not yet tried on Fedora CoreOS across two
  accounts, nor is the accounts firewall letting them through; vk-2543's VM proof, with bero,
  checks them before anything relies on them.
- Until an app has two colours, its deploys are not zero-downtime; each app's second colour is
  its own piece of work once its uploads have an answer.
- Recorded here because the generator and the format are tooling's; containerwharf ADR-0037
  links to this ADR at a commit.
