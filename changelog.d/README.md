# Changelog fragments

Each change that users of `dk` would notice adds **one file here**, so two PRs never edit the same
lines of `CHANGELOG.md`. At release, `scripts/finalize-changelog.sh <version> --write` joins the
fragments into a new `## <version>` section of `CHANGELOG.md` (under `## Unreleased`) and deletes them.
This file is never assembled.

## File name

`<issue>-<slug>.md`, lower case: `331-start-resets-failed-oneshots.md`. No issue? Leave the number off
(`docs-release-notes.md`). Prefix `breaking-` for a breaking change: `breaking-210-rename-backups-key.md`.

## Content

A markdown bullet, curated prose, as it should read in the release notes. It must start with `- `.
Continuation lines are indented two spaces. Cite the issue at the end, like `(#331)`. Several bullets in one
file are fine.

```markdown
- `dk <env> start` on a quadlet env clears failed one-shots that are `PartOf=` the units it starts,
  so one that failed at boot runs again with `django` (#331).
```

## Order in the release section

1. `breaking-*` fragments, by issue number.
2. Numbered fragments, by issue number (numeric, so `99` comes before `100`).
3. Unnumbered fragments, by name.

A breaking change gets its fragment, and the release's summary paragraph (as in 2.0.0) can still be
written by hand into `CHANGELOG.md` after assembly.

## When there is no fragment

A PR with no user-visible change (docs, CI, tests, refactors) adds none. CI does not require one. If a
release has no fragments at all, the script writes "No user-facing changes." instead of failing.

## Mistakes the script refuses

A `.md` file with a name that doesn't fit the pattern, or content not starting with `- `, stops the
release with the file's name, and nothing is written. Files that are not `.md` are ignored with a note.
Bullets written straight under `## Unreleased` in `CHANGELOG.md` also stop it: move them here.
