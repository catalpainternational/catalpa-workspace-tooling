# Releasing catalpa-workspace-tooling

Version numbers come from **git tags** (`v0.9.1` → package version `0.9.1`). Do not edit a static `version` field in `pyproject.toml`; [hatch-vcs](https://github.com/ofek/hatch-vcs) derives it at build time.

Consumer repos pin tooling with a git tag in `[tool.uv.sources]`:

```toml
catalpa-workspace-tooling = { git = "https://github.com/catalpainternational/catalpa-workspace-tooling", tag = "v0.9.1" }
```

## Release checklist

1. **Finalize `CHANGELOG.md`** — assemble the fragments in `changelog.d/` (one file per change, see its
   [README](../changelog.d/README.md)) into a new `## X.Y.Z` section and delete them:

   ```bash
   scripts/finalize-changelog.sh 0.9.1 --write
   ```

   Dry-run first with `scripts/finalize-changelog.sh 0.9.1` (no `--write`). The order is `breaking-*`,
   then by issue number, then unnumbered by name. With no fragments the section reads "No user-facing
   changes."; a badly named or malformed fragment stops the script. Add any summary paragraph by hand.
2. **Commit** `CHANGELOG.md` and the deleted fragments (`git add -A CHANGELOG.md changelog.d`), merge to `main`, and push.
3. **Tag from `main`** (on the machine that pushed):

   ```bash
   scripts/release.sh 0.9.1
   ```

   The script checks a clean tree, that `main` is pushed, and that the changelog section exists. It creates an annotated tag and pushes it.

4. **CI** (`.github/workflows/release.yml`) runs tests, builds the wheel, verifies the version matches the tag, and creates the [GitHub release](https://github.com/catalpainternational/catalpa-workspace-tooling/releases) with notes from `CHANGELOG.md`.

5. **Bump consumers** when ready (one command per repo):

   ```bash
   uv add --group tooling \
     "catalpa-workspace-tooling @ git+https://github.com/catalpainternational/catalpa-workspace-tooling@v0.9.1"
   uv sync
   ```

   Commit the updated `pyproject.toml` and `uv.lock`. Run `uv run tests smoke` on local dev stacks after breaking changes.

## Preview branches and pre-releases

For parallel consumer tracks (e.g. local-proxy work), tag from the branch line consumers should follow:

```bash
git tag v0.9-lp
git push origin v0.9-lp
```

**Pre-releases** of a release line (a beta of 2.1 while it's still on `dev-2.1`) are tagged on
that branch, with the PEP 440 spelling: `v2.1.0a1`, `v2.1.0b1`, `v2.1.0rc1`. hatch-vcs turns
`v2.1.0-rc.1` into `2.1.0rc1`, and the release workflow refuses a wheel whose version differs from
the tag, so `scripts/release.sh` refuses that spelling.

```bash
git switch dev-2.1            # pushed, clean
scripts/finalize-changelog.sh 2.1.0b1 --write   # fragments → ## 2.1.0b1; commit, push
scripts/release.sh 2.1.0b1    # on the pre-release's branch; a release is tagged on main
```

CI publishes it as a GitHub pre-release (not "Latest"). Consumers pin the tag
(`tag = "v2.1.0b1"`), so later work on the branch doesn't reach them until they move the pin.

## Local development without a release tag

Editable install from a sibling checkout (see consumer `docs/DEVELOPMENT.md`):

```bash
uv add --group tooling --editable ../../catalpa-workspace-tooling
```

Off-tag commits get a dev version suffix from hatch-vcs (e.g. `0.9.0.dev5+gabc1234`).

## Manual fallback

If you cannot run `scripts/release.sh`:

```bash
git tag -a v0.9.1 -m "Release v0.9.1"
git push origin v0.9.1
```

CI still creates the GitHub release if `CHANGELOG.md` contains `## 0.9.1`.

## App repo cutovers (`dk cut-release` / `dk next-branch`)

For consumer / platform repos that cut `dev-X.Y[.Z]` → `v*` releases (and staging `v*.beta.W` tags), see [CUT_RELEASE.md](CUT_RELEASE.md). That flow is unrelated to this package’s hatch-vcs versioning.
