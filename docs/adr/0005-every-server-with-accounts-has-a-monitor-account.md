# 5. Every server with accounts has a monitor account for the host-wide agent

Date: 2026-12-04
Status: Accepted 2026-12-03 (Josh, vk-2511, question 4: "yes", in both coord's and cwt's
windows). Not on dev-2.0 or main yet: the account, its slot and its firewall rule on Forgejo
feat/provision-once (vk-2516), as of 4 Dec; running the agent there (decision 2) and
installing agents by logging in from outside (decision 5) are decided but not built in dk;
containerwharf's matching account on containerwharf Forgejo feat/accounts-monitor-and-edge
Relates to: containerwharf ADR-0032 (decisions 3 and 5), ADR-0033

## Context

A server needs one Zabbix agent that reads the whole server: CPU, disks and systemd. On a
server shared by accounts (containerwharf ADR-0032), where that agent runs decides what it
can reach. In containerwharf the edge runs as `core`, and the firewall lets `core` reach
every account's ports, so an agent there would reach them too. In dk the edge is its own
account (`edge`, uid 1031) and `core` is not exempt from the firewall, but the agent still
needs a home that is neither `core` nor an app account.

## Decision

1. **Every server built with accounts gets an account named `monitor`,** made at first boot
   like every other account (containerwharf ADR-0032, decision 2). The name is reserved.
2. **It runs the server-wide Zabbix agent.** Each app account also runs its own agent for
   its own containers.
3. **It is firewalled like any account:** it is in no project's group, so it reaches no
   account's ports, and only it and the edge may connect to its own.
4. **It takes slot 32,** outside the app slots, as the edge takes 31: uid 1032, subordinate
   IDs from 2,621,440, ports 20320-20329.
5. **Agents are installed by logging in to each account from outside,** with that account's
   certificate (containerwharf ADR-0033), not from another account on the server.

## Consequences

- Every server spends one slot on monitoring, whether or not it runs Zabbix.
- The host-wide agent cannot read an app's database or web ports; per-app checks come from
  that app's own agent, inside its account.
- containerwharf builds the same account at the same slot, so a server reads the same under
  either tool. Recorded here because the slot and firewall rule are dk's formulas, which
  containerwharf copies; containerwharf is to link to this ADR at a commit.
- A single-env dk server, built without a list of accounts, has no `monitor` account.
