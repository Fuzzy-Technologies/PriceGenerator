# Development and validation

Start at [AGENTS.md](../AGENTS.md), then read the
[development protocol](../DEVELOPMENT_PROTOCOL.md),
[Python style contract](../PYTHON_CODE_STYLE.md) and [accepted ADRs](adr/README.md).
Use an isolated branch from `develop` and a PR back to `develop`; preserve native
GitHub Task links, milestone, priority/effort and review evidence. Publication is
a separate release operation.

The [branch and build rules](releasing.md#branches-and-build-numbers) use the
quality run number plus 100. Keep `X.Y.0.dev0` in the checkout. The release
workflow reuses the exact push version from `develop` or `master`.

## Locked modern environment

CPython 3.13–3.15 is the supported package window. Create one environment per
runtime when verifying support; installing on one version does not certify the
others. From the repository:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
python -m compileall -q pricegenerator tools tests
```

`requirements.txt` installs the editable modern package with development/export/terminal
extras under `requirements/modern.txt` constraints. Modern generation, analysis,
indicators, SVG and offline HTML use no Bokeh, Jinja or TA backend. PNG/JPEG tests
need the real `[export]` dependencies. Historical dependency locks and fixtures
are evidence under [the baseline archive](baseline/README.md), outside the active
runtime and modern test contract.

## Focused checks and shared gate

Run tests relevant to each change during development. For example:

```bash
python tools/validate.py tests/test_generation_v2.py tests/test_scenario_v2.py tests/test_cli_v2.py
python tools/validate.py tests/test_packaging.py tests/test_release_contract.py
```

The repository's naming/docstring/vertical-spacing rules apply to maintained
code and tests. `ruff format` is not the canonical formatter. Do not rewrite
unrelated files or replace real dependency evidence with stubs.

Before integration, run the complete gate:

```bash
python tools/validate.py --reports ci-reports
python -m build
python -m twine check --strict dist/*
python tools/release_verify.py --artifacts dist
python tools/release_install.py dist
```

Build produces an sdist and builds its wheel from that sdist. Artifact verification
installs each archive into a separate clean environment, runs public APIs and CLI
from outside the checkout, checks core dependency absence, then checks actual
PNG/JPEG exports. Preserve commands/results and artifact hashes in the Task/PR.
Local results do not establish that hosted CI passed.

The shared source gate compiles and lints the maintained Python tree, exercises
Task-lifecycle failure paths, and runs the full suite with branch measurement.
It also checks source alignment for tables in all tracked Markdown files.
Run `python tools/markdown_tables.py` to check alignment on its own, or
`python tools/markdown_tables.py --write` to apply the same formatter locally.

English is the original documentation and the default Pages language. Russian
is the adaptation. The shared gate checks that every guide has English and
Russian pages, that each page links to its counterpart and that relative
Markdown link and image targets exist in the checkout. Run
`python -m tools.documentation_links` on its own. External URLs and heading
fragments are outside this source check.

The source gate enforces coverage floors of 95% for the lifecycle parser and
90% for the package, calculated from statements and branches. The PR workflow runs it on
Linux for every supported Python and adds an isolated wheel/sdist smoke on
Windows with Python 3.14 and 3.15. After that Linux matrix passes, the protected
checks for 3.10–3.12 verify the checksums of the artifacts built on 3.13 and
require pip to reject the wheel for its Python version requirement on each
retired interpreter. Require the relevant hosted quality checks and
chart runtime check in branch protection/rulesets; committing a workflow does
not configure those repository settings.

## Maintain the published Python API reference

The [2.3.308 Python API reference](https://fuzzy-technologies.com/PriceGenerator/api/2.3.308/en/)
documents both the package-level imports and module-qualified APIs. The versioned URLs identify
the release. The corresponding `/api/latest/` URLs follow the current edition.
The [2.2.1 edition](https://fuzzy-technologies.com/PriceGenerator/api/2.2.1/en/) remains available for earlier installations.

Shared English and Russian descriptions live in `_data/api_copy/`. The current
edition adds its versioned entries from `_data/api_2_3_308_copy.json`.
The catalog and routes are generated from the Python files at Git tag `v2.3.308`.
Before tagging, check the candidate with `python tools/api_reference.py --check --package pricegenerator`.
After tagging, run these checks from the repository root with both release tags available.

```bash
python tools/api_reference.py --check
jekyll build
python tools/check_api_site.py _site
```

Run `python tools/api_reference.py` to regenerate the inventory and routes. The source quality gate checks translations and routes even in a shallow checkout.
The last command checks the rendered pages, language metadata and link targets.
For a local view of the root
exports in a development checkout, install `.[docs]`, run `python PDocBuilder.py` and
open `build/docs-api/pricegenerator.html`.

For a development API draft, stage a copy of the site outside the checkout.
The preview uses the canonical development version and links to the checkout's
commit, so the `pricegenerator/` sources must match `HEAD`.

```bash
preview=$(mktemp -d)
mkdir "$preview/source"
git ls-files -z | tar --null -T - -cf - | tar -xf - -C "$preview/source"
python tools/api_reference.py --preview "$preview/source"
jekyll build --source "$preview/source" --destination "$preview/site"
python tools/check_api_site.py "$preview/site" --preview "$preview/source"
```

Open the draft under `/api/preview/<edition>/en/` or switch to Russian from
any reference page. The preview has its own routes. The approved release tag
and release review determine when to update `/api/latest/`.

## Chart runtime gate

Node is developer tooling for rebuilding/testing the vendored ECharts bundle;
it is unnecessary when users generate HTML or SVG. Reproduce the JS gate with:

```bash
npm ci --ignore-scripts --no-audit --no-fund --prefix tools/chart_runtime
npm run build --prefix tools/chart_runtime
git diff --exit-code -- pricegenerator/rendering/assets/echarts
node --test tests/javascript/test_interactive_charts.cjs tests/javascript/test_interactive_canvas.cjs
```

The gate checks actual ECharts/Canvas behavior, offline assets, export and
branding. A parseable HTML file is insufficient evidence of interaction.
[Chart performance](chart-performance.md) records workload and measurement
boundaries; a Canvas timing is not a browser FPS claim.

## Task lifecycle and release

Use explicit closing instructions such as `Closes #123` on their own PR-body
line. The linked-Task workflow only completes native Tasks after a successful
merge and verifies state before branch cleanup; plain mentions do not authorize
completion. Fork PRs retain their documented manual completion path. Read back
Task and branch state after merge.

See [release instructions](releasing.md) for exact tagged-master verification,
reviewed artifacts, PyPI Trusted Publishing and the protected `pypi` environment.
Ordinary CI and tag pushes never publish a package. Do not invoke old release
branch/Travis commands.
