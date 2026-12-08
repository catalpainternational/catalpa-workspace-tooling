# 1. Record architecture decisions

Date: 2026-12-04
Status: Proposed 2026-12-04 (adr session, vk-2534, asked for by Josh on 4 Dec)
Relates to: containerwharf `docs/adr/`

## Context

Decisions about how dk builds and shares a server are made on Vikunja cards and in chat,
and the code then lands weeks later on a long-running branch (catalpa-workspace-tooling#292).
Between the two, nothing in this repo says what was decided, by whom, or why. containerwharf,
which shares several of these decisions with dk, keeps architecture decision records in
`docs/adr/`.

## Decision

1. **Architecture decisions are kept in `docs/adr/NNNN-<title>.md`,** numbered from 0001,
   one decision per file, in the same format as containerwharf's: title, Date, Status (who
   decided, when, and the card), Relates to, then Context, Decision and Consequences.
2. **A title says what was decided,** as a sentence a reader can act on ("A front in each
   non-prod account routes its copies"), not the topic.
3. **One record per fact.** A decision that binds both dk and containerwharf is written in
   one repo's ADR, and the other repo links to it at a commit. The ADR says which repo holds
   it and why.
4. **An ADR is changed by a new one, not rewritten.** A later decision that replaces an
   earlier one says so in its Status line, and the earlier one's Status gains "Replaced by
   ADR-NNNN". Fixing a wrong fact or a typo is an ordinary edit.
5. **An ADR may come before its code.** Its Status line then says where the code is (the
   branch, as of a date, since unmerged branches are rebased), which parts are decided but not
   built, and that it is not merged yet. The shared-server code reaches main through the
   dev-2.0 branch (catalpa-workspace-tooling#292).
6. **ADRs land on main after review,** on a `docs/adr-<topic>` branch, checked by a fresh
   reviewer and by the session that owns the code it describes.

## Consequences

- Each decision has one place to point to from a card, a PR or a code comment.
- The shared-server decisions made since 3 Dec are written up first (vk-2534); older
  decisions stay where they are (code comments, `docs/`) until someone needs them as ADRs.
- Keeping an ADR true after its code changes is the job of whoever changes the code.
