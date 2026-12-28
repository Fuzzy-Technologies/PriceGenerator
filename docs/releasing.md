# Release verification and PyPI publication

The [2.0.0 GitHub pre-release](https://github.com/Fuzzy-Technologies/PriceGenerator/releases/tag/v2.0.0)
records the October verification baseline. Its exact tag remains available for
historical reproduction. For the GitHub-only 2.1.0 pre-release, verify the
exact tagged commit with the quality and Canvas gates and test clean
installations from both distributions in the release ZIP. [Task #109](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/109) records the first modern PyPI upload.
The maintainer removed 2.2.0 from PyPI. The replacement was 2.2.1. Its archived API reference stays available. The release workflow rejects
PyPI publication of both GitHub pre-releases.


## Branches and build numbers

The **PR quality gate** (`ci.yml`) sets `N = github.run_number + 100` before
building the package. All jobs in that run use the same number. Only a
manual dispatch of `release.yml` can upload to PyPI. A push, PR or tag alone
never uploads anything.

| Source               | Example quality run | Package version | Required release input              |
| -------------------- | ------------------- | --------------- | ----------------------------------- |
| `develop` push       | 198                 | `2.3.dev298`    | `dev/2.3.dev298/<full develop SHA>` |
| `master` push        | 199                 | `2.3.299`       | `v2.3.299` at master HEAD           |
| PR or feature branch | 200                 | `2.3.dev300`    | CI artifacts only                   |

Use the actual successful **push** run for the current branch tip. A rerun
keeps its number. The separate release and chart workflows use their own
counters, which never enter the package version. The offset keeps new
numbers above the historical `1.4.dev91` and `1.4.93`. Gaps are expected.

Keep `X.Y.0.dev0` in `pricegenerator/_version.py` for local work. Update
only the series when starting a new minor version. CI replaces the literal
in its temporary checkout. The installed package, wheel metadata and sdist
retain the resulting version even when rebuilt outside Actions. To reproduce
a numbered checkout locally, run this once in a **disposable clean copy**,
substituting the original quality run number and branch before building.

```bash
python tools/release_verify.py --build-number 198 --build-ref refs/heads/develop
```

## Configure the existing PyPI project

A project owner signs in to [pricegenerator publishing settings](https://pypi.org/manage/project/pricegenerator/settings/publishing/).
Add a **GitHub Actions** Trusted Publisher to this existing project with these
exact fields:

| PyPI field        | Value                |
| ----------------- | -------------------- |
| Owner             | `Fuzzy-Technologies` |
| Repository name   | `PriceGenerator`     |
| Workflow filename | `release.yml`        |
| Environment name  | `pypi`               |

The workflow field takes the filename alone, not `.github/workflows/release.yml`.
Use the existing project, rather than registering a pending publisher for a new
project. No API token, GitHub secret, username, or password is needed. PyPI
validates the workflow identity and issues short-lived credentials. The
publisher belongs to PyPI account configuration and cannot be installed by
committing this repository.

In [GitHub environment settings](https://github.com/Fuzzy-Technologies/PriceGenerator/settings/environments),
configure `pypi` with the repository owner (`Tim55667757`) as the required
reviewer and disable administrator bypass. Select exactly the two protected
branches `develop` and `master`. Keep both rules in place between releases.
The owner can approve their own dispatch when they are the sole maintainer.
Read back the reviewer and branch restrictions after each change.

Only the owner's first dispatch attempt on a protected release branch may
publish. Start a fresh dispatch after investigating a failed attempt.
Verification-only runs need no deployment permission. Both modes require
successful quality and Canvas push runs for the exact branch and commit.

Keep old PyPI releases and project history. Disable the old Travis integration
so its historical configuration cannot run on old release branches. After the
new publisher has successfully published and its provenance has been verified,
revoke obsolete upload tokens in their account/service settings and remove an
old Trusted Publisher only if one exists and is no longer used. Deleting the
project or past releases is unnecessary.

## Verify a development build before promotion

1. Merge the reviewed PR into `develop` and wait for both push gates.
   Read the package version from the quality run and confirm it follows
   the numbering rule above.
2. Select `develop` in [the release workflow](https://github.com/Fuzzy-Technologies/PriceGenerator/actions/workflows/release.yml).
   Enter `dev/2.3.dev298/<full develop SHA>` in **tag**, substituting the
   actual version and all 40 lowercase hex digits. No Git tag is created.
   Leave **publish** off to test the distribution pair without uploading.
3. For an authorized PyPI upload, dispatch again on the same commit with
   the same input. The workflow rejects an already published version.
4. With **publish** on, review the exact run's checksums and installed tests
   on all supported Python versions before approving the deployment.
   The job rechecks the branch tip and checksum manifest after approval.
5. Match both published file hashes and install the exact development version
   with `python -m pip install "pricegenerator[terminal-png,fuzzy]==2.3.dev298"`
   in a fresh environment outside the checkout. Adjust the pin for each build.
   Record independent acceptance before promotion. Keep the stable tag,
   GitHub Release, Pages and stable API aliases unchanged.

## Review stable candidates before enabling publication

1. Merge the reviewed implementation through `develop` into `master`, including
   the reviewed version series and release notes. Confirm the next push number
   against the documentation pins immediately before merging. Check the actual
   push version again before creating a tag. Stop if the versions differ. Require green Python
   quality jobs and the chart runtime gate for that commit.
   For documentation and Pages, run the [documentation checks](development.md#maintain-the-published-python-api-reference)
   from a clean checkout. Verify English as the original and default and Russian
   as its adaptation. Check the guides, examples, language switch and API links
   in both locales. The site build must contain only supported locale routes.
2. Create the tag `vX.Y.N` for that master push build at **exactly the current master
   HEAD**, after reviewing the commit. Publication requires the latest quality
   and chart runtime workflow runs for that exact SHA to be completed successfully;
   missing, pending, skipped, failed or wrong-commit evidence blocks publication.
   The workflows run on master pushes, so reuse their recorded green results.
   Tags that point merely to an ancestor of
   master fail the check. Only a stable version can pass this branch gate.
3. Open [the release workflow](https://github.com/Fuzzy-Technologies/PriceGenerator/actions/workflows/release.yml),
   choose **Run workflow**, select `master`, enter the existing exact version
   tag, and leave **publish** unchecked.
4. Inspect the successful run's `release-distributions` artifact, `SHA256SUMS`,
   build/metadata logs, and the verification job for each supported Python version. Each job installs
   the wheel and the sdist into separate temporary environments outside the
   checkout. It exercises modern generation, canonical CSV, manifest replay,
   CLI, SVG, offline HTML, asset hashes/notices, and actual PNG/JPEG rendering.
   The core installation checks for obsolete backends and optional raster,
   notebook, terminal and fuzzy dependencies, which must be absent. A separate
   environment for each archive installs `terminal-png` and `fuzzy` together.
   It rasterizes an offscreen PNG preview and drives the workbench with Textual's
   headless keyboard driver. It checks byte-identical PCG64 replay of the F3
   CSV and verifies the F4 HTML's Market Stress and Bulls/Bears data against the
   same candles. All smoke commands import from the installed archive.
5. When publication is authorized, run the workflow on the same master/tag with
   **publish** checked. This run builds its own reviewed candidate **once**,
   uploads its wheel and sdist as one immutable Actions artifact, and verifies
   those exact downloaded bytes across CPython 3.13–3.15. Review **this run's**
   hashes and verification evidence before approving the pending `pypi` job.
   The earlier verification run's artifacts are not silently reused.
6. A configured required reviewer approves the pending environment deployment.
   The publish job downloads the same artifact, checks its recorded hashes,
   copies only the wheel and sdist into the upload directory, then uses PyPI
   Trusted Publishing with digital attestations. It has `id-token: write` only;
   build and verification jobs have no publication identity. It never rebuilds
   or uses `skip-existing` to conceal a duplicate upload.
7. Read back the published [project files](https://pypi.org/project/pricegenerator/2.3.308/#files),
   version, SHA-256 hashes and provenance. Install that exact public version in a
   fresh environment and repeat the modern smoke before declaring release done.
   Record the workflow URL and final artifact hashes in the release evidence.

A failed or partially completed upload needs inspection of PyPI's actual state
before another run. PyPI file identities cannot be overwritten. Resolve the
cause, and use a new reviewed version where necessary; do not remove historical
files to make a failed rerun appear successful.

## Local verification

From a locked development environment, without any PyPI credentials:

```bash
python -m pytest -q tests/test_packaging.py tests/test_release_contract.py tests/test_build_number.py tests/test_development_release.py
python -m build
python -m twine check --strict dist/*
python tools/release_verify.py --artifacts dist
python tools/release_install.py dist
python tools/release_install.py dist --workbench
```

`python -m build` builds the wheel from its freshly created sdist, exposing
source-distribution omissions. The tag check rejects tracked changes and
nonignored untracked files; distributions/caches are already ignored. Retired
runtime modules/templates are forbidden in both archives. `release_install.py` additionally installs both
archives separately. The workflow action SHAs were resolved through the official
GitHub repositories on 2026-10-16; changes to those pins require review.

Official references:

- [Add a Trusted Publisher to an existing PyPI project](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)
- [Publish with a Trusted Publisher](https://docs.pypi.org/trusted-publishers/using-a-publisher/)
- [PyPA publication action](https://github.com/pypa/gh-action-pypi-publish)
- [Manage GitHub deployment environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
