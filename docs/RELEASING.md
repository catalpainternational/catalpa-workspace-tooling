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

## DB image releases (`db-image-v*`)

The catalpa Postgres/pgBackRest image ([`images/db/`](../images/db/README.md), contract in
[DB_IMAGE_CONTRACT.md](DB_IMAGE_CONTRACT.md)) has its own release, separate from the package's `v*` releases. Tags
are `db-image-v<MAJOR>.<MINOR>.<PATCH>[-prerelease]`, for example `db-image-v1.0.0`. The two workflows do not
trigger each other: `release.yml` listens for `v*` (and `db-image-v1.0.0` does not start with `v`), and
`db-image-publish.yml` for `db-image-v*`. `pyproject.toml` makes hatch-vcs read only `v[0-9]*` tags, so a
`db-image-v*` tag never changes the package's version. Never cut a `v*` tag for the image or the reverse.

### Cutting a release

1. Merge the change to `main`. No separate green run is needed first: the `DB image` workflow is path-filtered (most
   `main` commits have no run), and the publish run itself starts with the same tests and pushes nothing unless they
   pass. To check beforehand anyway: *Actions* → *DB image* → *Run workflow* on `main`.
2. Pick the version: a patch for a fix inside the contract (entrypoint, library, a new base digest), a minor for a
   backwards-compatible addition, a major (and a new contract number, `io.catalpa.db.contract`) for a break.
   Use `-rc1`-style pre-releases to try the pipeline; they get immutable tags but never move `18-plain-c1`.
   A release number is used once: a second image under the same number (say, a new Postgres minor from a bumped
   base digest) is refused; cut the next patch.
3. Tag the tip of `origin/main` (not whatever your checkout has) and push the tag; this is what publishes:

   ```bash
   git fetch origin
   git tag -a db-image-v1.0.0 -m "db image 1.0.0" origin/main
   git push origin db-image-v1.0.0
   ```

4. Watch **DB image publish**: *guard* (tag name valid, commit on `main`; first, so a bad tag fails before anything is
   built) → *tests* (`db-image.yml`: both test scripts, PG17/18, amd64/arm64, the leak check) → *build* (each
   architecture natively, no QEMU; the image it built is tested again with `TEST_IMAGE`) → *publish* (one job per
   Postgres major, after the environment's approval if you set one up below).

### Who can publish

The checks in the workflow (tag on `main`, tag-name pattern, tests first) stop **mistakes**. They are not security
controls: a workflow runs from the tagged commit's own copy of the file, so anyone who can push a tag or a branch
can tag a commit that removes the checks. What decides who can publish is the repository settings. Nothing in this
repository changes them. Check the current state rather than trusting this page:

```bash
gh api repos/catalpainternational/catalpa-workspace-tooling/rulesets          # list
gh api repos/catalpainternational/catalpa-workspace-tooling/rulesets/<id>      # rules, ref patterns, bypass actors
gh api repos/catalpainternational/catalpa-workspace-tooling/environments      # is there a db-image-publish one?
```

When this was written (2026-12-22) the active rulesets were: *main: PR and tests* (pull request and the `test`
check required on `main`; repository admins can bypass it), *main: no rewrite* (no deletion or force-push of
`main`; no bypass) and *release tags: immutable* (`v*` and `db-image-v*` tags cannot be updated or deleted; no bypass).
What that does and does not give:

- It stops: a published release's tag being moved or deleted, and `main` being rewritten.
- It does **not** stop: anyone with write access *creating* a new `db-image-v*` tag (that is what publishes), on any
  commit, including one whose workflow file is edited; and an admin pushing to `main` without a pull request or
  green tests. Review of what lands on `main` is only as strong as who is allowed to bypass.
- A tag can be created once and never fixed: a wrongly pushed `db-image-v*` tag stays (deletion is blocked unless the
  ruleset is changed first), so double-check the name before pushing.
- The publish job names the environment `db-image-publish`. Until that environment exists with protection rules it
  adds no gate (GitHub creates it empty on first use).

Steps that would close the gaps (each a settings change, for the maintainer to make or decline):

- *Settings → Environments → `db-image-publish`*: add **Required reviewers**, and under *Deployment branches and
  tags* allow only the tag pattern `db-image-v*`. Then a publish waits for an approval click even if someone creates
  the tag.
- *Settings → Rules → Rulesets*: a tag ruleset on `db-image-v*` with the **Restrict creations** rule (and the bypass
  list you want), so only chosen people can create the tag.
- Review whether the *main: PR and tests* ruleset should keep a bypass for admins, and whether it should also require
  the `DB image` checks (it is path-filtered, so requiring it would block unrelated pull requests; leave it out).

The actions the publishing job uses (`checkout`, `download-artifact`, `setup-buildx-action`, `login-action`) are
pinned to commit SHAs, so a moved tag upstream cannot change what runs with `packages: write`.

### What gets pushed

To `ghcr.io/catalpainternational/catalpa-postgres`, per Postgres major (the minor comes from the built image, never
from a hand-written string):

| Tag | Moves? |
|---|---|
| `18.7-plain-c1-1.0.0` | **never** (Postgres version, flavour, contract, db-image release) |
| `18.7-plain-c1-1.0.0-amd64`, `…-arm64` | never (the per-architecture images the list is built from) |
| `18-plain-c1` | yes: the latest stable release of that major and contract (not set by `-rc` releases) |

GHCR itself does not enforce that tags are immutable: anyone with write access to the package can re-tag. Only
`publish-image.sh` guards it, and only for pushes by this workflow. For each immutable tag that already exists the job
compares digests: the tested archive's digest is skipped (that is what lets a half-failed release finish), a different
digest fails the job, and a registry error (auth, network, a 5xx) is a failure too, never read as "the tag does not
exist". Before pushing anything it also refuses a release number that is already published for another Postgres
minor. A rebuild under the same contract therefore needs a new release version.

`18-plain-c1` only moves forwards, and last: the job first verifies the immutable list (the platform images are exactly the
tested ones, each with an SBOM and a provenance attestation), then lists the repository's tags and moves
`18-plain-c1` only if this release is the highest stable release of that major and contract (compared as numbers, so
1.10.0 is above 1.9.0). A patch on an old line (1.0.1 after 1.1.0) publishes its immutable tags and leaves
`18-plain-c1` where it is; the log says "NOT moving". Publishes run one at a time (one concurrency group); GitHub
keeps only one waiting run per group, so if three tags are pushed together an older waiting run may be cancelled:
re-run it.

How the pushed image is shown to be the tested one: each build leg makes an OCI archive, copies it into a throwaway
local registry with digests preserved, pulls the platform image back **by its manifest digest** and runs
`test-image.sh` and `test-init-lib.sh` against it. The publish job copies *that archive* with
`skopeo copy --all --preserve-digests`, checks the index digest in the registry equals the archive's, and checks the
platform images inside the final manifest list are exactly the tested ones. The tag computation and guards live in
`images/db/release/db-image-tags.sh` (tests: `images/db/tests/test-release-tags.sh`); on pull requests
`images/db/release/rehearse.sh` runs the same `publish-image.sh` against a local registry through a partial failure, a
re-run, an older release, a tampered image and a registry error.

### If a publish fails partway

PG17 and PG18 are separate jobs, so one can succeed while the other fails (a network blip, a registry error).

1. Open the failed run and use **Re-run failed jobs** (not "Re-run all jobs"). The build jobs are not repeated; the
   publish job reuses the archives that were tested, finds the tags already pushed with the same digest, skips them
   and finishes the rest. The archives are kept 14 days. Verification comes before the moving tag moves, so a partly
   pushed release never moves `18-plain-c1`.
2. Do not use "Re-run all jobs", and do not re-push the tag: that rebuilds, the digests differ from what is already
   in the registry, and the job fails on purpose.
3. If the archives have expired or a re-run keeps failing, the release is incomplete, not wrong. Cut the next patch
   (`db-image-v1.0.1`); the half-published number is not reused. Project owners must not pin the digest of an
   incomplete release (one major only).

### One-time setup (first release only)

The first push creates the package, private. In GitHub: *Packages* → `catalpa-postgres` → *Package settings*:
set the visibility you want (public lets projects and hosts pull without a login; private needs a read token or
`docker login` on every host), and check that it is linked to this repository (the `org.opencontainers.image.source`
label links it; otherwise *Connect repository*). Under *Manage Actions access* the workflow's repository needs
write access, which the first push through `GITHUB_TOKEN` normally sets up. Also see "Who can publish" above.

### Verifying a release

```bash
docker buildx imagetools inspect ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0
# the top "Digest:" is what a project pins: ghcr.io/catalpainternational/catalpa-postgres@sha256:<digest>
docker pull ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0
docker image inspect --format '{{json .Config.Labels}}' ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0
# labels: io.catalpa.db.contract, flavour, pg-major, init-lib; org.opencontainers.image.version (the release),
#         .revision (the git commit), .source
```

SBOM and provenance are attached to each architecture's image as OCI attestations (the job checks that both an SPDX
SBOM and a SLSA provenance attestation exist for each platform image):

```bash
docker buildx imagetools inspect ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0 --format '{{json .SBOM}}'
docker buildx imagetools inspect ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0 --format '{{json .Provenance}}'
```

Projects pin the **digest** of the immutable tag, never the moving one.

### Withdrawing a bad release

Nothing here has been tried against GHCR yet; check each step the first time you need it.

1. Fix on `main`, cut the next patch (`db-image-v1.0.1`). `18-plain-c1` of each major moves to it (if it is the
   highest stable release). A release covers **both** majors (17 and 18): withdraw both even if only one is bad,
   or say clearly which one is.
2. Tell project owners to repin the digest.
3. If the bad image is dangerous (a leak, data loss) it must also stop being pullable. On GHCR a multi-arch image is
   several package versions: the tagged ones (`18.7-plain-c1-1.0.0`, its `-amd64`, `-arm64`) **and untagged ones**
   for each platform manifest and each attestation manifest. Deleting only the tagged versions may leave the
   untagged ones pullable by digest. In *Packages* → `catalpa-postgres` → *Package versions* delete the tagged versions
   of the release, for 17 and 18, then the untagged versions that belong to them (compare digests with
   `docker buildx imagetools inspect <tag> --raw`, taken **before** deleting). Then test:
   `docker pull ghcr.io/catalpainternational/catalpa-postgres@sha256:<digest>` for the list, each platform image and
   each attestation digest must fail. Do not reuse the release number; say so in the issue.

### After the first release (docs to update)

These pages say the image is "not published yet"; change them when Peter has published the first release:
`images/db/README.md` (the **Not published yet** sentence), `docs/DB_IMAGE_CONTRACT.md` (the source paragraph and
the "built and tested, not published" notes). Give them the image name above and a link to this section.

## App repo cutovers (`dk cut-release` / `dk next-branch`)

For consumer / platform repos that cut `dev-X.Y[.Z]` → `v*` releases (and staging `v*.beta.W` tags), see [CUT_RELEASE.md](CUT_RELEASE.md). That flow is unrelated to this package’s hatch-vcs versioning.
