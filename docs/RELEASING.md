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

1. Merge the change to `main`. The `DB image` workflow must be green on that commit.
2. Pick the version: a patch for a fix inside the contract (entrypoint, library, a new base digest), a minor for a
   backwards-compatible addition, a major (and a new contract number, `io.catalpa.db.contract`) for a break.
   Use `-rc1`-style pre-releases to try the pipeline; they get immutable tags but never move `18-plain-c1`.
3. Tag the commit on `main` and push the tag (this is what publishes):

   ```bash
   git tag -a db-image-v1.0.0 -m "db image 1.0.0"
   git push origin db-image-v1.0.0
   ```

4. Watch **DB image publish**. It tests (`db-image.yml`: both test scripts, PG17/18, amd64/arm64, the leak
   check), builds each architecture natively (no QEMU), tests the image it built (`TEST_IMAGE`), and only then pushes.
   A tag that is not on `main` fails before anything is built.

### What gets pushed

To `ghcr.io/catalpainternational/catalpa-postgres`, per Postgres major (the minor comes from the built image, never
from a hand-written string):

| Tag | Moves? |
|---|---|
| `18.7-plain-c1-1.0.0` | **never** (Postgres version, flavour, contract, db-image release) |
| `18.7-plain-c1-1.0.0-amd64`, `…-arm64` | never (the per-architecture images the list is built from) |
| `18-plain-c1` | yes: the latest stable release of that major and contract (not set by `-rc` releases) |

An immutable tag is never overwritten. If one already exists, the job compares digests: the same digest as the
tested archive is skipped (that is what lets a half-failed release finish), a different digest fails the job, and a
registry error (auth, network, a 5xx) is a failure too, never read as "the tag does not exist". A rebuild under the
same contract therefore needs a new release version.

`18-plain-c1` only moves forwards: the job lists the repository's tags and moves it only if this release is the highest
stable release of that major and contract (compared as numbers, so 1.10.0 is above 1.9.0). A patch on an old line
(1.0.1 after 1.1.0) publishes its immutable tags and leaves `18-plain-c1` where it is; the log says "NOT moving".

### If a publish fails partway

PG17 and PG18 are separate jobs, so one can succeed while the other fails (a network blip, a registry error).

1. Open the failed run and use **Re-run failed jobs** (not "Re-run all jobs"). The build jobs are not repeated; the
   publish job reuses the archives that were tested, finds the tags already pushed with the same digest, skips them
   and finishes the rest. Artifacts are kept for 3 days.
2. Do not use "Re-run all jobs", and do not re-push the tag: that rebuilds, the digests differ from what is already
   in the registry, and the job fails on purpose.
3. If the artifacts have expired or a re-run keeps failing: the release is incomplete, not wrong. Cut the next patch
   (`db-image-v1.0.1`) and publish it; do not delete tags to retry. If a half-published release must disappear
   (say PG17's tags exist and the PG18 build is broken), delete its versions in the GitHub package page as described
   below and use a new version number.
4. Two releases tagged within minutes of each other can race on the moving tag; if `18-plain-c1` ends up on the
   lower one, re-run the publish job of the higher release.


How the pushed image is shown to be the tested one: each leg builds an OCI archive, loads it, checks that the loaded
image ID equals the archive's config digest, and runs `test-image.sh` and `test-init-lib.sh` against that image.
The push job copies *that archive* with `skopeo copy --all --preserve-digests`, then checks that the index digest in
the registry equals the archive's, and that the platform images inside the final manifest list are exactly the
tested ones. The tag computation and guard live in `images/db/release/db-image-tags.sh`, with tests in
`images/db/tests/test-release-tags.sh`; on pull requests the same `publish-image.sh` runs against a throwaway local
registry (the *rehearse* jobs) and also proves that a second run of the same release is refused.

### One-time setup (first release only)

The first push creates the package, private. In GitHub: *Packages* → `catalpa-postgres` → *Package settings*:
set the visibility you want (public lets projects and hosts pull without a login; private needs a read token or
`docker login` on every host), and check that it is linked to this repository (the `org.opencontainers.image.source`
label links it; otherwise *Connect repository*). Under *Manage Actions access* the workflow's repository needs
write access, which the first push through `GITHUB_TOKEN` normally sets up.

### Verifying a release

```bash
docker buildx imagetools inspect ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0
# the top "Digest:" is what a project pins: ghcr.io/catalpainternational/catalpa-postgres@sha256:<digest>
docker pull ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0
docker image inspect --format '{{json .Config.Labels}}' ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0
# labels: io.catalpa.db.contract, flavour, pg-major, init-lib; org.opencontainers.image.version (the release),
#         .revision (the git commit), .source
```

SBOM and provenance are attached to each architecture's image as OCI attestations:

```bash
docker buildx imagetools inspect ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0 --format '{{json .SBOM}}'
docker buildx imagetools inspect ghcr.io/catalpainternational/catalpa-postgres:18.7-plain-c1-1.0.0 --format '{{json .Provenance}}'
```

Projects pin the **digest** of the immutable tag, never the moving one.

### Withdrawing a bad release

Registry tags are never overwritten, so a bad release is withdrawn by superseding it:

1. Fix on `main`, cut the next patch (`db-image-v1.0.1`). `18-plain-c1` moves to it.
2. Tell project owners to repin the digest.
3. If the bad image is dangerous (a leak, data loss), also delete its versions in GitHub: *Packages* →
   `catalpa-postgres` → *Package versions*, delete the affected versions (the immutable tag, its `-amd64` and
   `-arm64` tags). Deleting a tag frees its name; do not reuse the release number, cut a new one. Say so in the
   changelog or the issue.

### After the first release (docs to update)

These pages say the image is "not published yet"; change them when Peter has published the first release:
`images/db/README.md` (the **Not published yet** sentence), `docs/DB_IMAGE_CONTRACT.md` (the source paragraph and
the "built and tested, not published" notes). Give them the image name above and a link to this section.

## App repo cutovers (`dk cut-release` / `dk next-branch`)

For consumer / platform repos that cut `dev-X.Y[.Z]` → `v*` releases (and staging `v*.beta.W` tags), see [CUT_RELEASE.md](CUT_RELEASE.md). That flow is unrelated to this package’s hatch-vcs versioning.
