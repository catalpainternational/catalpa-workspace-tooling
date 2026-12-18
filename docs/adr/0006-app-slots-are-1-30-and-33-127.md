# 6. App slots are 1-30 and 33-127

Date: 2026-12-04
Status: Accepted 2026-12-04 (Josh, vk-2525, decision 2: "app slots 33-127, yes"). Not on
dev-2.0 or main yet: Forgejo feat/app-slots-127 (vk-2529, stacked on feat/provision-once),
as of 4 Dec
Relates to: ADR-0005; containerwharf ADR-0032

## Context

A slot fixes everything about an account's numbers, so nobody picks them by hand: uid
`1000 + slot`, 65,536 subordinate IDs from `589824 + (slot - 1) * 65536`, and ten loopback
ports from `20000 + slot * 10`. App accounts took slots 1-30, the edge 31 and the monitor
account 32 (ADR-0005).

The Max VM (vk-2525) runs every live Catalpa app on one server, each with four accounts
(`site`, `blue`, `green` and a non-prod account for its copies): up to 23 apps, so up to 92
accounts (from the Max VM plan, vk-2525, counted before five apps were dropped). Thirty slots
is not enough either way.

## Decision

1. **App slots are 1-30 and 33-127.** Slots 31 (the edge) and 32 (`monitor`) stay reserved,
   and a host list that gives either to an app is refused, naming both.
2. **The formulas do not change,** so every existing account keeps its numbers.

## Consequences

- One server can hold up to 125 app accounts.
- Slot 127 has uid 1127, ports 21270-21279 and subordinate IDs up to 8,912,895. The ports
  stay below Linux's default range for outgoing connections (from 32768), so an account's
  ports are never taken by chance.
- containerwharf takes the same slots in its own change (vk-2537).
- Recorded here because slots are dk's formula, which containerwharf copies; containerwharf
  is to link to this ADR at a commit.
