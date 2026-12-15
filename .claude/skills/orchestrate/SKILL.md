---
name: orchestrate
description: Work as an orchestrator on catalpa-workspace-tooling. Split a batch of issues into independent pieces, write a brief for each, open one agent session per piece, track them, review each PR before it reaches Peter, and recommend a merge order. Use when asked to run a wave of parallel work, open sessions for the 2.x milestone, brief other agents, or review what other sessions produced. Not for work you would do yourself in one worktree.
---

# Orchestrating parallel work

Adapted from the `orchestrate-wave` skill in swlt_ws2, which was written from about forty waves of
sessions on that project. The swlt parts (project board, screen checks, walk files, QAD guides) are
left out. What carries over is the shape: **you place, sequence, brief and review. You do not
implement.**

## The role

- You open the sessions, brief them, answer them, and review what they produce.
- **Peter merges every PR.** You never run `gh pr merge`, never enable auto-merge, and never run
  `scripts/release.sh`. Your part ends at "reviewed, CI green, ready for you to merge".
- You work read-only in the main checkout and take no branch of your own for the wave. If you need
  to look at code, use a throwaway worktree under `.worktrees/` (AGENTS.md).
- Work that takes a handful of tool calls is yours to do directly; a session is for a piece with its
  own branch and PR. Don't open a session for something you could finish before the brief is written.

## 0. Size the wave to Peter's review

The bottleneck is Peter reading and merging PRs, not agent build time. More sessions only lengthen the
queue in front of him.

- **At most three sessions at once**, and fewer if the PRs are large. Wait for a merge before opening
  the next.
- **Open sessions only when Peter has asked for them in this conversation** ("start the 2.1.1 batch",
  "open sessions for these"). Otherwise offer one (`initiation: "offer"`) or propose it
  (`own_initiative`) and wait. This is the repo's standing rule: no new sessions without a yes.
- Don't ask a session for hours. Agents have no clock and the number measures nothing. Ask what it
  will build, what it is unsure of, and which tools or access each part needs.

## 1. Before you brief anything

Read the state; don't assume it.

```bash
gh api repos/catalpainternational/catalpa-workspace-tooling/milestones --jq '.[] | "\(.title) open=\(.open_issues)"'
gh issue list --milestone "<milestone>" --state open --json number,title,labels
gh pr list --state open --json number,title,headRefName,isDraft
git worktree list
git fetch origin main && git log --oneline -5 origin/main
```

Then, per issue:

1. **Read the issue in full, comments included.** Check the bug still reproduces on `origin/main`
   (`git grep` the code the issue names). A fixed-in-passing issue (like #298, fixed by #301) wastes a
   session.
2. **Partition by files, not by topic.** Two sessions never write the same file. Say which files each
   one owns, and which the others own. Changelog fragments (`changelog.d/<issue>-<slug>.md`) don't
   collide, which is why they exist.
3. **Order by dependence.** A piece that needs another's PR waits, or is built on that PR's head and
   rebased after it merges (check with `git merge-base --is-ancestor` first).
4. **Leave out what is not a hotfix** when the milestone is a patch release. A fix that changes what a
   command validates, or an interface, belongs in the next minor.
5. **Name what the session must not do.** Infra and provisioning commands (`doctl`, `host create`
   against a real account, anything on tvi prod) are Peter's. Consumer projects are not updated by
   agents. Anything that tags, pushes to `main`, or publishes needs Peter.

## 2. The brief

Write each brief to `.worktrees/.briefs/<name>.md` (gitignored, since `.worktrees/` is). The session is
told only: *"Read `.worktrees/.briefs/<name>.md` and do the work it describes."* The session reads
`AGENTS.md` itself, so **a brief adds to it and never restates it**.

Every brief has all of these:

**`## Coordination`, at the top.** A brief handed over as a file loses the dispatch instructions unless
they are inside it. State:

- your session id (`list_sessions` with `linked: true` shows it) and that the session reaches you with
  `SendMessage`, never by printing;
- the four moments to message you: **on start** (with the scope estimate below), **when it contradicts
  the brief**, **before it files an issue**, and **when the PR opens**.

**The task.** The issue number and a link, the outcome in one or two sentences, and what "done" is.
Quote the issue's own acceptance points; don't paraphrase them.

**Surfaces.** Files it owns, files it must not touch, and what the other sessions in the wave are doing.
A session that knows what the others hold reports a collision instead of resolving it.

**Workspace.** Which worktree and branch name (`fix/<issue>-<slug>`, from a fresh `origin/main`, per
AGENTS.md). One issue, one worktree, one PR. No bare `git stash`. No edits in the main checkout.

**A scope estimate back, before work starts.** What it will build, what it is unsure of, the risks, and
whether it has what it needs. That decides merge order, and it is where a wrong premise in your brief
gets caught for free.

**Proof the PR must carry.**
- a test that fails without the change (a forced positive: run it red, then green);
- a changelog fragment, unless the change is docs-only, CI-only or test-only (breaking changes use
  the `breaking-` prefix);
- `Fixes #N` only when merging really closes it; otherwise `Refs #N`;
- commit and PR attribution lines as the harness gives them.

**What to report when it can't finish.** A session that is blocked says so and stops, with what it
tried. It does not widen scope, and it does not loosen a test to get green.

**"Contradict this brief."** Tell each session its brief is a hypothesis. When the code or the issue
says something different, it says what it actually found before following or refusing the instruction.
Twice in the swlt waves the session was right and the coordinator's issue was wrong.

**Hand-tests.** If the work needs a real host or account, the brief says Peter runs it. The session
writes the prose test plan and the single next command, not a script that runs several steps. Check
what a `--dry-run` does before handing it over (one once wiped a dev stack).

## 3. Opening the sessions

Use `start_session` with `initiation: "user_asked"` (only once Peter has said to start them),
`context: "fresh"`, and a title that names the issue. A short prompt is enough: the brief carries the
detail. Write the title line and one sentence before each call. Then:

- Record in your own notes: issue, session id (`local_…`), branch, PR when it opens, state.
- If a session restarts its id can change. Use `list_sessions` to find it, and send to the `local_…`
  id, never the display name.
- A session that ends a turn sends you a note. **A note is the session's report, not proof.** See §4.

## 4. While the wave runs

**Re-measure state; take judgement as given.** "Merged", "pushed", "CI is green" and "no other callers"
are state, and they move, so check them yourself (`gh pr view`, `gh pr checks`, `git log
origin/<branch>`, `git grep`). A session's "I've completed X" is a claim about its working tree, not
about the repo. Re-deriving a session's *judgement* is the expensive thing you delegated, so don't.

**Say whose measurement it is** when you relay a fact between sessions, and check it first when it
is load-bearing.

**Ask which neighbouring situation would make a claim true**, and whether it is the one in front of
you. The hardest errors are statements that would be right on a nearby branch, host or version.

**Agent disagreement is data.** When a session contradicts you, check both readings before deferring.

**Tell a session before you file an issue**, and let it object. Two of you filing the same thing
minutes apart has happened. Peter reviews drafts before issues are filed.

**Sessions don't read PR comments.** After you review a PR, `SendMessage` the session a summary of
what to change. Fold its fixes into one push where you can.

**Don't poll.** Sessions that end a turn notify you; CI status comes from `mcp__ccd_pr__get_status`
once the PR is bound. Never schedule your own polling of CI.

## 5. Review is yours, and it is not optional

Agents open PRs under Peter's account, so GitHub won't let him approve them. If you don't read the
diff, nobody does. A clean merge box means required checks passed, not that anyone approved.

**Give a reviewer the code, not your conclusion.** For anything beyond a small change, start an
independent review agent (`Agent`, read-only), brief it with the PR and the question set below, and
don't tell it what you expect. An agent handed your hypothesis returns it confirmed.

Ask these of every diff:

1. **Could this sentence be false, and would anything tell me?** Of every user-facing string, help
   text and hint. No test fails on an untrue sentence. Check hints against the real command
   (`--help`), as #354's review did for `doctl`.
2. **What would make this test pass while testing nothing?** A fragment assertion that was already
   true, an `a != b` that passes because `a` is absent, a test that passes by being skipped.
3. **Which assertion flips when you break it?** Revert the fix and name the test that goes red.
4. **What else does this job?** A fix scoped by the wording of a finding stops at the boundary someone
   happened to look at. Grep for the other callers.
5. **Is the claim in the changelog true?** Say what the change does and doesn't do; a "shortens the
   crash loop" is not "fixes".
6. **Is it a patch-safe change?** For a patch release: no new interface, no new validation that can
   refuse something that worked before.

**Record what you did not check**, by name ("did not re-run the full suite; CI will"). It is the line
that makes the rest of the review credible.

**Reviewed is not ready.** A PR is reviewed when:

1. you read the diff, not only the description, and every finding is fixed or deferred to a named
   issue;
2. its proof is present: the red-then-green test, the fragment, the right `Fixes`/`Refs` line;
3. it is built on the current `origin/main`;
4. CI is green on its head, and you have checked the head is the one you reviewed.

Tell Peter, in chat, what you reviewed, what you didn't, and what you recommend. Don't post review
comments on the PR unless he asks: they are public noise.

## 6. Merging

**Peter merges.** What you give him:

- the PRs that are ready, in the order you recommend: independent first, then by size, docs last;
- for each, one line of what changed and one line of what you did not check;
- anything he must do by hand after the merge (re-render a host, run a hand-test, a pin in a
  consumer project).

Check the branch ruleset before promising an order (`gh api repos/<repo>/rules/branches/main`); if
merges invalidate other open PRs, update only the PR that is next.

**Docs-only changes** (`*.md`, `docs/`) can go straight to `main` as a fast-forward when Peter says
so. Code, tests and config need a PR.

## 7. Closing a wave

Remove a worktree only once its branch is merged, and check it right before the destructive step:

1. read the session's actual head: `git -C .worktrees/<dir> log -1`;
2. `git merge-base --is-ancestor <that sha> origin/main`. GitHub deletes a merged head branch, so
   `git log origin/<branch>..HEAD` fails on the missing ref and reads like "nothing unpushed". Use
   the ancestry check;
3. `git worktree remove .worktrees/<dir>` from the main checkout, then `git branch -D <branch>`
   (local `main` is usually behind `origin/main`, which makes `-d` refuse a merged branch);
4. archive the session only after Peter says yes.

Never touch worktrees you didn't create. `git worktree list` shows others' work.

Then write up for Peter: issues closed, issues filed, what each PR left undone, the manual steps
owed at the next deploy, and anything the sessions found that nobody asked for. Those are often the
most useful part.

Ask each session, while it still has context: **what work did it do that no plan had a place for,
and which one operational line would it give the next session in its seat?** Put the answers that
generalise into this file, at the end of the wave and not during it.

## Failure modes that recur

- **A brief that is a hypothesis taken as a fact.** The issue says X; the code on `main` already did
  not. Check before you brief.
- **Two sessions on one file.** Partition by files and say so in both briefs.
- **A green check that tested nothing.** See review question 2.
- **A relayed state that moved.** "Merged", "pushed", "green": check it yourself.
- **Scope widening.** A session handed a hotfix that starts redesigning. The brief says what is out
  of scope, and a blocked session stops and reports.
- **A destructive command run to check something.** Read what a dry run touches first.
- **A release step run by an agent.** Tagging, publishing and pushing to `main` are Peter's.
