---
layout: default
lang: en
title: "Chart performance evidence"
---
# Chart performance evidence

`tools/benchmark_charts.py` records real Python exports and native Canvas
initialization, PNG export and data-view actions for 1,000, 10,000 and 100,000
input candles. It is a diagnostic command, without speed or memory thresholds.
The checked-in report is an observation, not a universal performance guarantee.

## Current 1,000-candle verification

[The modern schema-v2 report](chart-performance-2026-10-16-modern.json) records
one actual 1,000-candle run against commit `1a01113`, including unchanged source
and recipe hashes. SVG row counts, decoded Python PNG/JPEG dimensions, and real
Canvas row counts passed. This is a functional diagnostic observation, with no
speed threshold or claim about other sizes. Reproduce the recorded small run:

```bash
python tools/benchmark_charts.py --sizes 1000 --timeout 60 --output chart-performance.json
```

## Archived pre-v2 observation

[The final JSON report](chart-performance-2026-10-15-final.json) records one
observation per size on 2026-10-15 UTC, using measured integration commit
`e61bb9f4d1c42db99510302d0210e77616b1cc1c`. Source and benchmark recipe hashes
were unchanged before and after the run. The invocation is retained in the JSON;
the Canvas module was resolved from another checkout's identical locked
installation. This revision includes the timestamp reuse optimization and final
interactive visual fixes. The report identifies the exact implementation measured.

The environment was Linux x86-64, an AMD EPYC 9V74 host exposing 9 CPUs,
Python 3.11.17, pandas 2.2.3, NumPy 2.2.6, Bokeh 3.6.3, Node 24.19.0,
ECharts 6.1.0 and native Canvas 0.1.100. Each case used fresh Python and Node
processes, without warmup or repeated-run aggregation.

| Input candles | Initial visible candles | Canvas Mount, ms | PNG export, ms | Full-range drawing, ms | Node peak RSS, MiB |
| ------------: | ----------------------: | ---------------: | -------------: | ---------------------: | -----------------: |
| 1,000         | 1,000                   | 166.1            | 257.8          | 43.1                   | 256.7              |
| 10,000        | 1,000                   | 259.9            | 215.7          | 320.3                  | 382.7              |
| 100,000       | 1,000                   | 798.1            | 267.0          | 1,824.6                | 1,133.5            |

Node RSS covers its complete workflow, including PNG decoding, array copies and
full-range rendering; it is not the memory cost of the initial 1,000-candle view.
The report also records zoom, pan, reset and update timings with verified counts.

| Input candles | New HTML pipeline, s | Bokeh HTML pipeline, s | New HTML, bytes | Bokeh INLINE HTML, bytes | SVG, bytes |
| ------------: | -------------------: | ---------------------: | --------------: | -----------------------: | ---------: |
| 1,000         | 0.029                | 0.181                  | 907,629         | 1,298,884                | 488,899    |
| 10,000        | 0.216                | 0.450                  | 2,086,964       | 2,939,907                | 4,167,292  |
| 100,000       | 2.190                | 3.093                  | 13,879,248      | 19,529,930               | 41,125,531 |

New HTML pipeline means adapter + HTML renderer + write; Bokeh means model +
INLINE serialization + write. Separate diagnostic snapshot serialization is
excluded from these sums because the new HTML renderer serializes its own
snapshot. At 100,000 rows, new HTML gzip size was 1,126,434 bytes versus
2,897,229 bytes for Bokeh. These are observed costs of this fixture, not a speed
guarantee. Full-range drawing and large exact-data SVGs remain concrete
optimization targets.

## Profile-guided adapter change

[The original report](chart-performance-2026-10-15.json) is preserved unchanged
from integration `10a4c18391f15c8e0297f1efdac926279da2c814`. On that run,
the 100,000-row adapter took 2.955 seconds and the new HTML pipeline took
3.731 seconds, versus Bokeh's 3.504 seconds. Profiling the same fixture showed
300,000 timestamp normalizations and 300,006 repeated pandas import lookups.
Under cProfile, timestamp normalization accounted for 2.432 cumulative seconds,
pandas lookup for 0.800, and DataFrame copying for only 0.006; profiler overhead
means these figures are diagnostic, not wall-time replacements.

The adapter now binds pandas once per batch and reuses the validated candle
alignment only for matching typed datetime columns. Sparse, reordered,
differently typed and object columns retain scalar validation. Snapshot copying
and numeric validation remain intact.

| Input candles | Adapter before, s | Adapter after, s |
| ------------: | ----------------: | ---------------: |
| 1,000         | 0.032             | 0.017            |
| 10,000        | 0.228             | 0.118            |
| 100,000       | 2.955             | 1.337            |

Both runs use identical benchmark recipes and ChartSpec fingerprints for all
three sizes; their SVG bytes and digests also match. Final interactive visual
fixes change HTML and PNG bytes, so those digests deliberately differ. Each
report is a single observation; concurrent load and runtime noise still apply.

## Current modern-only reproduction

The historical tables and JSON above retain their original implementation and
environment identity. Current code no longer imports or measures Bokeh; reproduce
those old comparisons from their recorded historical revisions only. The current
command measures native SVG, PNG, JPEG and offline HTML plus real Canvas actions.
Install the export extra and locked developer-only Canvas harness; chart users
do not need Node.js or that native package:

```bash
python -m pip install -e ".[export]" -c requirements/modern.txt
npm ci --prefix tools/chart_runtime --ignore-scripts --no-audit --no-fund
python tools/benchmark_charts.py --sizes 1000 10000 100000 --timeout 60 --output chart-performance.json
```

`--source-root` selects another local checkout for integration checks, while
the report fingerprints that checkout and both benchmark scripts separately.
Changes to those sources during a run invalidate its overall success status.
`--canvas-module` accepts an explicit installed Canvas module directory when the
locked package is installed elsewhere. `--node` selects the Node executable.
No browser launches, network requests or package installations occur during a
benchmark run. The default worker timeout is 60 seconds. The parent owns
temporary exports and cleans them even when a worker fails. On POSIX, timeout
cleanup terminates the worker's process group, including its native Canvas child.

Exit code 0 means all requested cases completed and their row counts and actual
PNG outputs passed the command's checks. Exit code 1 preserves failed stages or
worker failures in JSON. Exit code 2 indicates invalid arguments. If writing the
report fails, the report and output error are returned on stdout. A missing
runtime or unsupported fixture is never replaced with simulated performance.

## Current workload and timing contract

The deterministic `arithmetic-ohlcv-v1` fixture starts at
`2020-01-01T00:00:00Z`, has a one-minute interval, alternating rising/falling
candles, varying volume, one custom overlay with 19 leading gaps and one
above-candle annotation. Fixture construction uses a canonical DataFrame; no
legacy model, legacy indicators or stochastic generation participates.

`PrepareChart(analysis=False)`, strict snapshot serialization, each real renderer,
and file writing are separate measured stages. Static SVG contains all source
rows. PNG renders that complete SVG through `resvg-py`; JPEG adds Pillow RGB
encoding at quality90. The PNG/JPEG rendering stages include their native SVG
serialization, not just binary encoding. A real Pillow decoder verifies each
raster's format and complete SVG dimensions outside the measured render/write
stages. Interactive HTML embeds the real ECharts runtime and official assets.

Fixture construction, imports, compression, hashes and decoder verification are
excluded from stage timings. Python uses `perf_counter_ns`; Canvas uses Node's
`performance.now`. Each artifact records its encoded size, reproducible gzip
size and SHA-256. Binary gzip sizes are diagnostic values, without a claim that
already-compressed PNG/JPEG benefit from further compression. The schema-v2
report contains no current-engine speed comparison against archived engines.

## Native Canvas scope

The Node worker reuses `tools/chart_runtime/canvas_environment.cjs`, the actual
vendored ECharts engine and the locked `@napi-rs/canvas` raster implementation.
The shared harness uses SSR mode and suppresses animation timers. The benchmark
requires every series to disable progressive rendering and animation, then
explicitly flushes Canvas after each action. DOM control/lifecycle objects are
small shims; they do not emulate browser layout or input delivery.

Measured observations include:

- parsing the embedded snapshot/theme/branding JSON;
- `Mount`, including image decoding/tinting, ECharts initialization, initial
  drawing, control binding and raster flush;
- immediate real PNG export at pixel ratio 2, with decoded dimensions verified;
- zoom to 250 candles (or half the input for smaller requested cases), pan one
  window backward, and reset to the renderer's initial view;
- replacement of the full candle data array after increasing the final high by
  0.01, while retaining the current viewport; preparation of that array is excluded;
- full-range dispatch and drawing of every input candle;
- price and volume counts after every action and the native process's peak RSS.

For inputs above 5,000 candles, the current renderer initially displays the last
1,000 and retains every original row. Counts in the report distinguish total
input from visible data. Full-range timing exposes the cost of requesting all
rows. Static SVG currently renders the entire snapshot, so a 100,000-row SVG is
a large exact-data artifact rather than a sampled overview.

These are **headless Canvas measurements**, not browser startup, pointer latency,
screen refresh rates or FPS. Font selection, browser layout, GPU compositing,
hardware and concurrent load can change real user experience. The scopes differ
between Python HTML generation and Canvas drawing; the report does not turn
them into a single speed ratio or claim that every workload is faster.

## Reading the report

The versioned JSON contains source/recipe hashes, Python and dependency versions,
and one case per requested input size. Each successful Canvas case records its
Node, ECharts and native Canvas versions, operating system/CPU information,
timing scopes and visible counts. Failures retain the requested size and a
serializable error instead of invented timing values. `performance_gate` is
false; compare repeated observations in a controlled environment before setting
regression budgets.

## Chart specification serialization in 2.1

Profiling a 10,000-candle snapshot showed that recursively copying its
dataclasses accounted for 0.132 s of 0.165 s of profiled JSON serialization.
The encoder now writes each immutable candle directly from its normalized
fields. The detached `ToDict()` result, versioned JSON field order, escaping
and rendering formats are preserved.

The table compares the source at `7b47806208c68c61d6d17059445eab7bbe008835`
with the optimized encoder. Both used CPython 3.12.14, NumPy 2.2.6 and pandas
2.2.3 on Linux x86-64 (Intel Xeon Platinum 8573C, one logical CPU selected with
`taskset`). Five paired runs alternated checkout order. Each used the same
`regime_v2` seed 0 and measured wall time without tracing before a separate
call for peak traced Python allocations. The prebuilt chart, native backend
allocations and process RSS are outside the traced peak.

| Rows   | Stage     | Before median s (min–max) | After median s (min–max) | Before median peak bytes | After median peak bytes |
| -----: | --------- | ------------------------- | ------------------------ | -----------------------: | ----------------------: |
| 1,000  | Spec JSON | 0.0104 (0.0046–0.0266)    | 0.0050 (0.0035–0.0080)   | 559,054                  | 196,141                 |
| 1,000  | SVG       | 0.0332 (0.0209–0.0846)    | 0.0209 (0.0178–0.0325)   | 1,413,629                | 1,408,453               |
| 1,000  | HTML      | 0.0112 (0.0099–0.0270)    | 0.0135 (0.0079–0.0237)   | 2,158,057                | 2,152,817               |
| 10,000 | Spec JSON | 0.0669 (0.0585–0.1313)    | 0.0386 (0.0356–0.0463)   | 4,784,575                | 1,812,830               |
| 10,000 | SVG       | 0.2832 (0.1632–0.7571)    | 0.1992 (0.1482–0.4013)   | 12,636,171               | 12,630,995              |
| 10,000 | HTML      | 0.0988 (0.0809–0.2737)    | 0.0584 (0.0542–0.0979)   | 6,720,493                | 6,715,253               |

At 10,000 rows, median spec serialization time fell by 42% and traced peak
by 62%. End-to-end SVG and HTML timing ranges overlap. Their traced peaks
remain dominated by later rendering and assembly.

Run the stage recipe from the optimized checkout with the locked environment,
alternating command order across five pairs:

```text
git worktree add --detach ../pricegenerator-before-charts 7b47806208c68c61d6d17059445eab7bbe008835
python tools/benchmark_stages.py --source-root ../pricegenerator-before-charts --sizes 1000 10000 --seed 0
python tools/benchmark_stages.py --sizes 1000 10000 --seed 0
```

The seeded CSV byte counts and SHA-256 digests matched in all pairs, and
reads recovered the exact frame. For independent rendering parity, install
the locked Canvas harness in both worktrees as shown above and run:

```text
python tools/benchmark_charts.py --source-root ../pricegenerator-before-charts --sizes 1000 10000 --timeout 90 --output charts-before.json
python tools/benchmark_charts.py --sizes 1000 10000 --timeout 90 --output charts-after.json
```

For the arithmetic fixture at both sizes, SHA-256 matched for the chart spec,
SVG, PNG, JPEG, HTML and the Canvas PNG. Visible price and volume counts
matched after every Canvas action. The comparison used resvg-py 0.5.0,
Pillow 12.0.0, Node 24.22.1, ECharts 6.1.0 and native Canvas 0.1.100.

## Offline browser study

The browser cost study uses prefixes of the #291 synthetic minute history and
its source-aligned SMA20. It compares ordinary HTML at 25,000 candles with
multiscale HTML at 25,000, 250,000 and 1,000,000 candles. Each case opens in
three fresh offline profiles. The final profile measures 12 zooms, pans,
resizes, resets and PNG downloads. Native Windows results require a separate
run.

The predefined budgets are 90 MiB per HTML file, 90 seconds to prepare and
write HTML, 6 seconds from local navigation to a usable paint and 350 MiB of
live JavaScript heap plus backing storage. The p95 targets are 120 ms for
zoom and pan, 250 ms for resize and reset, and 1,000 ms for a completed PNG
download. The timings include browser and automation scheduling. Raw JSON
keeps the load stages, all samples, browser/OS/hardware identity and budget
misses. Optional fuzzy overlays are outside this comparison.

### Linux measurements

The host ran Linux 6.18.64, Headless Chromium 158.0.8127.0 and Node 24.24.0 on
an AMD EPYC 9V74 with nine visible logical CPUs. These are local file runs at
1,320 × 1,000, alternating with 960 × 900 in the resize test. The browser
memory column is the highest live sample at first usable paint across
three profiles. With 12 interactions per action, the nearest-rank p95 is
the slowest sample.

| Renderer / rows        | Source MiB | HTML MiB | Create s | Usable s  | Live MiB | Zoom ms | Pan ms | Resize ms | Reset ms | PNG ms |
| ---------------------- | ---------: | -------: | -------: | --------- | -------: | ------: | -----: | --------: | -------: | -----: |
| Ordinary / 25,000      | 1.34       | 4.96     | 1.28     | 4.54–6.46 | 50.39    | 696     | 183    | 610       | 1,139    | 7,241  |
| Multiscale / 25,000    | 1.34       | 2.56     | 1.24     | 0.72–1.00 | 18.47    | 220     | 227    | 463       | 753      | 6,607  |
| Multiscale / 250,000   | 13.35      | 18.58    | 9.37     | 2.51–4.66 | 46.45    | 1,154   | 265    | 536       | 565      | 5,670  |
| Multiscale / 1,000,000 | 53.41      | 71.98    | 40.44    | 3.71–5.15 | 68.70    | 209     | 370    | 607       | 2,007    | 3,960  |

At one million rows the file response ended at 1.75–2.31 s. Native base64
decoding took 0.13–0.23 s within 0.21–1.07 s of packed-source preparation.
ECharts mount took 0.36–1.10 s. Python peaked at 844 MiB RSS while creating
that HTML, measured separately from browser memory. Every case met the
file size, creation time and live browser memory budgets. One ordinary
25,000-row load exceeded the usable-paint budget. Every case missed all
five action budgets. The ordinary export and bounded opt-in view both
passed the offline data and PNG checks.

This study times browser navigation, decoding, first usable Canvas paint and
interaction separately. The #291 native Node benchmark measured bounded
reduction, option replacement and raster flush. Its peak RSS describes the
Node process, while the browser study samples live renderer JS memory via
CDP. Read each with its own measurement boundary. Scenario generation,
streamed CSV and bounded terminal preview costs are measured separately in
[#289](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/289).

The Workbench keeps the 25,000-candle HTML export limit. The opt-in
multiscale renderer has its own one-million-row and 64 MiB packed-source
limits. **Reduce groups** is available for slower browsing and oversized
inputs produce the announced exact tail. Timing results from one browser
host leave those limits unchanged.

### Windows reproduction

Use a development checkout with its locked Python dependencies, Node 24 and
an installed Chromium browser. In PowerShell, set `$browser` to the Edge or
Chrome executable. This command creates artifacts in a new local directory
and runs each case under disposable browser profiles.

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$browser = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
$out = Join-Path $env:TEMP ('pricegenerator-browser-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $out | Out-Null
npm install --ignore-scripts --no-audit --no-fund --prefix "$out\node" puppeteer-core@26.3.0
if ($LASTEXITCODE) { throw 'Browser harness installation failed' }
& $python -m tools.browser_costs $out --rows 1000000
if ($LASTEXITCODE) { throw 'Million-row fixture creation failed' }
$source = Join-Path $out 'source.bin'
& $python -m tools.browser_costs $out --rows 25000 --mode ordinary --source $source
if ($LASTEXITCODE) { throw 'Ordinary fixture creation failed' }
foreach ($count in 25000,250000) {
    & $python -m tools.browser_costs $out --rows $count --source $source
    if ($LASTEXITCODE) { throw 'Multiscale fixture creation failed' }
}
& $python -m tools.browser_costs $out --check-workbench
if ($LASTEXITCODE) { throw 'Workbench publication verification failed' }
foreach ($case in 'ordinary-25000','multiscale-25000','multiscale-250000','multiscale-1000000') {
    node tools/browser_costs.cjs "$out\$case.json" --deps "$out\node" --browser $browser
    if ($LASTEXITCODE) { throw "Browser functional check failed: $case" }
}
```

Keep the `*-browser.json` and `workbench-failures.json` files with the
screenshots and PNG output. `budgetMisses` lists performance misses separately
from functional failures. The harness checks the initial view and then the
original 250 prices, volumes and SMA readings after zoom and pan. Cancellation
and a concurrent writer are exercised through the ordinary Workbench export
path. The browser also denies a new download and checks the earlier PNG
digest.
