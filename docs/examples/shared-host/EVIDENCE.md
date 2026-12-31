# Evidence: two projects on one server (VM, 28 Nov 2026)

These are stand-ins, with made-up data and public or test-registry images:

- **`nextgen/`**: a compose stack (Postgres, whoami, a Caddy front), in account `deploy`;
- **a second project**, a Partisipa-shaped test app with its own database and front.

**The second project had three accounts in this run, not one**: `site`, `blue` and `green`,
for a way of releasing that this version of dk doesn't have. So the account names below
aren't the ones in `shared-1/host.yaml`, and the firewall let those three reach each other.
Its releases are left out. What is kept is what the run shows about accounts, which are still
made the same way. The firewall and the data folders have been tightened since: the rules now
cover every loopback address, and an account's data folder is closed to the others. The server
in `shared-1/` as it stands has not been booted.

**Where it ran:** a local QEMU VM, Fedora CoreOS 45.20260913.1.1, Podman 6.1.1, 2.5 GB. New
servers boot stable 45.20261030.3.1 with Podman 6.1.3; that hasn't been tried. The VM was
booted from `dk host shared-1 ignition` and reached as `shared-vm`. Images came from a
registry on the laptop. A probe asked both sites through the shared edge every 0.2 s.

Output is trimmed to the lines that matter. Everything is "(measured)".

## The server, from its first boot

```console
$ dk host shared-1 render && dk host shared-1 ignition -o shared-1.ign
shared-1.ign: 15885 bytes (DigitalOcean user data: 64 KiB at most)
```

```console
$ cat /etc/subuid
core:524288:65536
deploy:589824:65536
site:655360:65536
blue:720896:65536
green:786432:65536
edge:2555904:65536
$ ls -ln /etc/containers/systemd/users/
drwxr-x---. 2 0 1001 … 1001          (1002, 1003, 1004 and 1031 the same)
$ sudo nft list table inet dk_loopback | grep -c reject
4
AllowUsers core deploy site blue green
```

## An env arrives with dk

```console
$ (nextgen) dk staging secrets push && dk staging
dk staging: up to date.          caddy.service active, db.service active, web.service active
nextgen: 200
```

## The same unit names at different versions, in two accounts

```console
1003/notes-web@.container      3a784ad205de UNITS_VERSION=1      (blue)
1004/notes-web@.container      d5d180ebba2e UNITS_VERSION=2      (green)
1003/notes-migrate@.container  2b4b3e5300d6 UNITS_VERSION=1
1004/notes-migrate@.container  eb27d89bb19c UNITS_VERSION=2
```

## Working on Nextgen touches nothing of Partisipa

```console
$ (nextgen) dk staging db restore --file nextgen.dump --yes
db restore: done.
probe: partisipa 200 throughout (nextgen 502 while it restored)
partisipa: unchanged (every container's start time, in its three accounts)

$ (nextgen) dk staging stop      →  nextgen: 502, partisipa: 200, partisipa unchanged
$ (nextgen) dk staging start     →  nextgen: 200
```

## Accounts exist only from the first boot

`host.yaml` was given an account `training` (slot 5), and Nextgen an env `training`, without
building a new server:

```console
$ dk host shared-1 check
shared-1/generated differs from a fresh render (run `dk host shared-1 render` and commit):
$ (nextgen) dk training secrets push
dk training secrets push: shared-vm has no account training: accounts are made only at a server's
first boot (host.yaml of shared-1), never added to a running one. Build a new server with it
$ (nextgen) dk training
dk training: shared-vm has no account training: …
$ getent passwd training
no account training on the server
```

## The firewall between projects

```console
green → 169.254.1.3:20021 (the database of its own project): connected
deploy (nextgen) → the same port: refused
```

The first server also had the edge's Caddy admin API listening on `127.0.0.1:2019`, reachable
from any account given the host's loopback. The edge now runs with its admin API off. The
final server of this run, built from its final Ignition:

```console
== loopback listeners
127.0.0.1:20010 127.0.0.1:20020 127.0.0.1:20021 127.0.0.1:20040
```

## A reboot

```console
$ sudo systemctl reboot
deploy: db web caddy
partisipa: 200   nextgen: 200
```

## Memory, all processes per account

```console
deploy 59 MB   site 98 MB   blue 26 MB   green 81 MB   edge 69 MB
```

## Not tested here

- An env of the second project with one account, as `shared-1/host.yaml` now has it.
- Backups and Zabbix on a shared server.
- `dk host` creating a DigitalOcean droplet.
- Partisipa's real units and images.
